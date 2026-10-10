"""The seam between the asynchronous API and the network."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any, NamedTuple, Protocol

import aiohttp

from ..auth import API_KEY, BASE_URL, Auth
from ..exceptions import NotAuthorizedError, UnknownError
from ..request import Request

_DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=60)


def _stringify(params: dict[str, Any]) -> dict[str, str]:
    """Coerces query parameter values to the strings aiohttp requires.

    A ``None`` value is left out, as requests does, rather than sent as the
    string ``"None"``.
    """
    return {k: str(v) for k, v in params.items() if v is not None}


class _Response(NamedTuple):
    ok: bool
    status: int
    reason: str
    body: Any


class Transport(Protocol):
    """The seam between the API client and the network.

    Implement this to stub out HTTP entirely, in tests or to reach the service
    some other way.
    """

    async def send(self, request: Request) -> Any:
        """Issues a request and returns the decoded JSON response.

        :param request: The request to issue.
        :type request: pyschlage.request.Request
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: When the service answers with
            any other error.
        """
        ...  # pragma: no cover


class AiohttpTransport:
    """A :class:`Transport` backed by an aiohttp session."""

    def __init__(
        self,
        auth: Auth,
        session: aiohttp.ClientSession,
        base_url: str = BASE_URL,
        timeout: aiohttp.ClientTimeout | None = _DEFAULT_TIMEOUT,
    ) -> None:
        """Initializes an AiohttpTransport.

        :param auth: Credentials for the Schlage cloud service.
        :type auth: pyschlage.Auth
        :param session: The aiohttp session to issue requests on.
        :type session: aiohttp.ClientSession
        :param base_url: The API root to issue requests against.
        :type base_url: str
        :param timeout: The timeout for each request. ``None`` uses the
            session's own.
        :type timeout: aiohttp.ClientTimeout or None
        """
        self._auth = auth
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    async def send(self, request: Request) -> Any:
        """Issues a request against the Schlage WiFi cloud service.

        A request the service rejects with ``401`` is retried once with a newly
        minted token, since the cached one can be revoked, or judged expired by
        a clock that disagrees with this one, before it expires here.

        Failures below the service propagate unwrapped, as requests' own do on
        the synchronous API: :class:`aiohttp.ClientError` and
        :class:`TimeoutError` for the connection, :class:`ValueError` for a
        success whose body is not JSON, and
        :class:`botocore.exceptions.BotoCoreError` when minting a token cannot
        reach Cognito.

        :param request: The request to issue.
        :type request: pyschlage.request.Request
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: When the service answers with
            any other error.
        """
        token = await self._auth.async_access_token()
        resp = await self._request(request, token)
        if resp.status == HTTPStatus.UNAUTHORIZED:
            self._auth.invalidate_access_token(token)
            token = await self._auth.async_access_token()
            resp = await self._request(request, token)
        if resp.ok:
            return resp.body
        message = resp.reason
        if isinstance(resp.body, dict):
            message = resp.body.get("message") or message
        if resp.status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise NotAuthorizedError(message)
        # The status is carried so that callers can branch on it, as the
        # synchronous transport's errors allow: saving a notification
        # treats 404 and 409 as reasons to try another way.
        raise UnknownError(message, status_code=resp.status)

    async def _request(self, request: Request, token: str) -> _Response:
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Api-Key": API_KEY,
        }
        kwargs: dict[str, Any] = {}
        if self._timeout is not None:
            kwargs["timeout"] = self._timeout
        base_url = request.base_url or self._base_url
        async with self._session.request(
            request.method,
            f"{base_url}/{request.path.lstrip('/')}",
            params=_stringify(request.params) if request.params else None,
            json=request.json,
            headers=headers,
            **kwargs,
        ) as resp:
            # The service is inconsistent about Content-Type, so decode
            # leniently rather than trusting the header.
            try:
                body = await resp.json(content_type=None)
            except ValueError:
                # An error page from something in front of the service, such
                # as a gateway, rather than the service's own JSON. That only
                # matters on a failure; a success that will not decode is a
                # real problem and stays one.
                if resp.ok:
                    raise
                body = None
            return _Response(resp.ok, resp.status, resp.reason or "", body)
