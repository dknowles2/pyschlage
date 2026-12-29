"""The layer between the asynchronous API and the network."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any, NamedTuple, Protocol

import aiohttp

from ..auth import API_KEY, BASE_URL, Auth, _extract_error_details
from ..exceptions import NotAuthorizedError, UnknownError
from ..request import Request

_DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=60)


def _stringify(params: dict[str, Any]) -> dict[str, str]:
    """Changes query parameter values to strings, as aiohttp requires.

    A ``None`` value is removed, as requests does. It is not sent as the
    string ``"None"``.
    """
    return {k: str(v) for k, v in params.items() if v is not None}


class _Response(NamedTuple):
    ok: bool
    status: int
    reason: str
    body: Any


class Transport(Protocol):
    """The layer between the API client and the network.

    Implement this to replace HTTP, for example in tests or to connect to the
    service in a different way.
    """

    async def send(self, request: Request) -> Any:
        """Sends a request and returns the decoded JSON response.

        :param request: The request to send.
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
        :param session: The aiohttp session to send requests with.
        :type session: aiohttp.ClientSession
        :param base_url: The root URL of the API.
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
        """Sends a request to the Schlage WiFi cloud service.

        If the service rejects a request with ``401``, this method gets a new
        token and tries the request one more time. The service can revoke the
        cached token before it expires. Also, a server clock can be different
        from the local clock, so the server can think that the token expired.

        Errors below the service level are not wrapped, as with requests in
        the synchronous API. These errors are :class:`aiohttp.ClientError` and
        :class:`TimeoutError` for the connection, :class:`ValueError` for a
        successful response with a body that is not JSON, and
        :class:`botocore.exceptions.BotoCoreError` when the library cannot
        connect to Cognito to get a token.

        :param request: The request to send.
        :type request: pyschlage.request.Request
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: When the service answers with
            any other error.
        """
        if request.authenticated:
            token = await self._auth.async_access_token()
            resp = await self._request(request, token, include_api_key=True)
            if resp.status == HTTPStatus.UNAUTHORIZED:
                self._auth.invalidate_access_token(token)
                token = await self._auth.async_access_token()
                resp = await self._request(request, token, include_api_key=True)
        else:
            resp = await self._request(request, None, include_api_key=False)
            if resp.status == HTTPStatus.UNAUTHORIZED:
                # Mirror AWSTokenAuthenticator.REFRESH_TOKEN_AUTHENTICATOR:
                # retry once with Cognito Bearer token and no X-Api-Key.
                token = await self._auth.async_access_token()
                resp = await self._request(request, token, include_api_key=False)
        if resp.ok:
            return resp.body
        message, error_code = _extract_error_details(resp.body, resp.reason)
        if resp.status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise NotAuthorizedError(
                message, status_code=resp.status, error_code=error_code
            )
        # Include the status so that callers can use it, as they can with the
        # errors of the synchronous transport. For example, when it saves a
        # notification, the client tries a different request on 404 and 409.
        raise UnknownError(message, status_code=resp.status, error_code=error_code)

    async def _request(
        self, request: Request, token: str | None, *, include_api_key: bool
    ) -> _Response:
        headers: dict[str, str] = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if include_api_key:
            headers["X-Api-Key"] = API_KEY
        if request.headers:
            headers.update(request.headers)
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
            # The service does not always send the correct Content-Type, so
            # ignore the header and try to decode JSON.
            try:
                body = await resp.json(content_type=None)
            except ValueError:
                # This is an error page from a device in front of the service,
                # for example a gateway. It is not JSON from the service. We
                # ignore it on a failure. On a success, a body that does not
                # decode is a real problem, so we raise the error.
                if resp.ok:
                    raise
                body = None
            return _Response(resp.ok, resp.status, resp.reason or "", body)
