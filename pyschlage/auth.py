"""Authentication support for the Schlage WiFi cloud service."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import wraps
from http import HTTPStatus
import json
import threading
import time
from typing import Any, TypeVar

from botocore.exceptions import ClientError
import pycognito
from pycognito import utils
import requests

from .exceptions import NotAuthorizedError, UnknownError

_DEFAULT_TIMEOUT = 60
_NOT_AUTHORIZED_ERRORS = (
    "NotAuthorizedException",
    "InvalidPasswordException",
    "PasswordResetRequiredException",
    "UserNotFoundException",
    "UserNotConfirmedException",
)
API_KEY = "hnuu9jbbJr7MssFDWm5nU2Z7nG5Q5rxsaqWsE7e9"
BASE_URL = "https://api.allegion.yonomi.cloud/v1"
CLIENT_ID = "t5836cptp2s1il0u9lki03j5"
CLIENT_SECRET = "1kfmt18bgaig51in4j4v1j3jbe7ioqtjhle5o6knqc5dat0tpuvo"
USER_POOL_REGION = "us-west-2"
USER_POOL_ID = USER_POOL_REGION + "_2zhrVs9d4"

# Renew the access token this many seconds before it expires. Then it cannot
# expire between the expiry check and the request that uses it.
_EXPIRY_SKEW = timedelta(seconds=60)

_R = TypeVar("_R")
_Req = TypeVar("_Req", requests.Request, requests.PreparedRequest)


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    """Decodes the payload of a JWT without verifying its signature."""
    payload_b64 = token.split(".")[1]
    padding = "=" * (-len(payload_b64) % 4)
    return json.loads(base64.urlsafe_b64decode(payload_b64 + padding))


def _translate_auth_errors(fn: Callable[..., _R]) -> Callable[..., _R]:
    @wraps(fn)
    def wrapper(*args, **kwargs) -> _R:
        try:
            return fn(*args, **kwargs)
        except ClientError as ex:
            resp_err = ex.response.get("Error", {})
            if resp_err.get("Code") in _NOT_AUTHORIZED_ERRORS:
                raise NotAuthorizedError(
                    resp_err.get("Message", "Not authorized")
                ) from ex
            raise UnknownError(str(ex)) from ex

    return wrapper


def _extract_error_details(body: Any, reason: str) -> tuple[str, str | None]:
    """Extracts an error message and optional error code from an HTTP error body."""
    error_code: str | None = None
    if not isinstance(body, dict):
        return reason, None

    failure_message = body.get("failureMessage")
    failure_error_message: str | None = None
    if isinstance(failure_message, dict):
        raw_code = failure_message.get("errorCode")
        if isinstance(raw_code, str) and raw_code:
            error_code = raw_code
        elif isinstance(raw_code, int) and not isinstance(raw_code, bool):
            error_code = str(raw_code)
        raw_msg = failure_message.get("errorMessage")
        if isinstance(raw_msg, str) and raw_msg:
            failure_error_message = raw_msg

    for candidate in (body.get("message"), failure_error_message, body.get("error")):
        if isinstance(candidate, str) and candidate:
            return candidate, error_code

    return reason, error_code


def _translate_http_errors(
    fn: Callable[..., requests.Response],
) -> Callable[..., requests.Response]:
    @wraps(fn)
    def wrapper(*args, **kwargs) -> requests.Response:
        resp = fn(*args, **kwargs)
        try:
            resp.raise_for_status()
            return resp
        except requests.HTTPError as ex:
            try:
                body = resp.json()
            except ValueError:
                body = None
            message, error_code = _extract_error_details(body, resp.reason or "")
            if resp.status_code in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
                raise NotAuthorizedError(
                    message, status_code=resp.status_code, error_code=error_code
                ) from ex
            raise UnknownError(
                message, status_code=resp.status_code, error_code=error_code
            ) from ex

    return wrapper


class _Cognito(pycognito.Cognito):
    """pycognito.Cognito subclass with a timezone-safe check_token().

    ``pycognito.Cognito.check_token()`` compares naive local datetimes
    (``datetime.now()`` and ``datetime.fromtimestamp(exp)``). Python ignores
    ``fold`` when it compares naive datetimes. Thus, in the hour that repeats
    when DST ends, a new token seems to expire immediately.
    """

    def check_token(self, renew: bool = True) -> bool:
        """Checks the ``exp`` claim of the access token using UTC time."""
        if not self.access_token:
            raise AttributeError("Access Token Required to Check Token")
        dec_access_token = _decode_jwt_payload(self.access_token)
        expired: bool = time.time() >= dec_access_token["exp"]
        if expired and renew:
            self.renew_access_token()
        return expired


class _ThreadSafeRequestsSrpAuth(utils.RequestsSrpAuth):
    """RequestsSrpAuth subclass that lets only one thread authenticate or renew."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._lock = threading.Lock()

    def __call__(self, request: _Req) -> _Req:
        with self._lock:
            return super().__call__(request)


def _token_expires_at(token: str) -> datetime:
    """Returns the expiry time of a JWT, without verifying its signature."""
    return datetime.fromtimestamp(_decode_jwt_payload(token)["exp"], tz=UTC)


class Auth:
    """Handles authentication for the Schlage WiFi cloud service."""

    def __init__(self, username: str, password: str) -> None:
        """Initializes an Auth object.

        :param username: The username associated with the Schlage account.
        :type username: str
        :param password: The password for the account.
        :type password: str
        """
        self.cognito = _Cognito(
            username=username,
            user_pool_region=USER_POOL_REGION,
            user_pool_id=USER_POOL_ID,
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
        )
        self.auth = _ThreadSafeRequestsSrpAuth(
            password=password,
            cognito=self.cognito,
        )
        self._password = password
        self._user_id: str | None = None
        self._user_id_lock = threading.Lock()
        # Made on first use, one for each event loop. An asyncio.Lock binds to
        # the first loop that waits on it. If we made it here, an Auth used in
        # more than one asyncio.run() call would fail.
        self._async_lock: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
        self._rejected_token: str | None = None

    @_translate_auth_errors
    def authenticate(self):
        """Performs authentication with AWS.

        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        self.auth(requests.Request())

    async def async_access_token(self) -> str:
        """Returns a valid access token. Gets a new token if necessary.

        The Cognito library is synchronous, so a worker thread gets and renews
        tokens. This occurs only when a new token is necessary (about one time
        each hour). Usually, this method only checks the expiry of the cached
        token locally, with no I/O.

        :rtype: str
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        :meta private:
        """
        # Read the token one time. Then the token that we check is the token
        # that we return, even if a synchronous thread renews it meanwhile.
        token = self.cognito.access_token
        if not self._needs_token(token):
            return token

        async with self._loop_lock():
            # Another task possibly got a token while we waited for the lock.
            token = self.cognito.access_token
            if self._needs_token(token):
                token = await asyncio.to_thread(self._blocking_get_token)
        return token

    def invalidate_access_token(self, token: str) -> None:
        """Marks a token that the service rejected. The next call gets a new one.

        This marks only ``token``, and only if it is still the current token.
        A rejection can arrive after a new token replaced the old one. That
        rejection must not change the mark on the new token, which possibly was
        also rejected.

        :param token: The access token that the service rejected.
        :type token: str
        :meta private:
        """
        if self.cognito.access_token == token:
            self._rejected_token = token

    def _loop_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._async_lock is None or self._async_lock[0] is not loop:
            self._async_lock = (loop, asyncio.Lock())
        return self._async_lock[1]

    def _needs_token(self, token: str | None) -> bool:
        if not token or token == self._rejected_token:
            return True
        return datetime.now(UTC) + _EXPIRY_SKEW >= _token_expires_at(token)

    @_translate_auth_errors
    def _blocking_get_token(self) -> str:
        """Authenticates or renews. Call this only from a worker thread.

        This method holds the same lock as the synchronous renewal. Thus, if a
        thread and an event loop both use one :class:`Auth`, they do not renew
        the same Cognito tokens at the same time. The asyncio lock in
        :meth:`async_access_token` only puts tasks in order.
        """
        with self.auth._lock:
            # The synchronous code possibly renewed while we waited.
            token = self.cognito.access_token
            if not self._needs_token(token):
                return token
            if token:
                try:
                    self.cognito.renew_access_token()
                    return self.cognito.access_token
                except ClientError as ex:
                    # Sign in again only if the service rejected the refresh
                    # token. Two more requests would make throttling or a
                    # service fault worse, so we raise those errors.
                    code = ex.response.get("Error", {}).get("Code")
                    if code != "NotAuthorizedException":
                        raise
            self.cognito.authenticate(password=self._password)
            return self.cognito.access_token

    @property
    def user_id(self) -> str:
        """Returns the unique user id for the authenticated user."""
        with self._user_id_lock:
            if self._user_id is None:
                self._user_id = self._get_user_id()
            return self._user_id

    def _get_user_id(self) -> str:
        resp = self.request("get", "users/@me")
        return resp.json()["identityId"]

    @_translate_http_errors
    @_translate_auth_errors
    def request(
        self,
        method: str,
        path: str,
        base_url: str = BASE_URL,
        *,
        authenticated: bool = True,
        **kwargs,
    ) -> requests.Response:
        """Sends a request to the Schlage WiFi cloud service.

        :meta private:
        """
        url = f"{base_url}/{path.lstrip('/')}"
        kwargs.setdefault("timeout", _DEFAULT_TIMEOUT)
        if authenticated:
            kwargs["auth"] = self.auth
            headers = dict(kwargs.get("headers") or {})
            headers["X-Api-Key"] = API_KEY
            kwargs["headers"] = headers
            # pylint: disable=missing-timeout
            return requests.request(method, url, **kwargs)
        if "headers" in kwargs:
            kwargs["headers"] = dict(kwargs["headers"])
        # pylint: disable=missing-timeout
        resp = requests.request(method, url, **kwargs)
        if resp.status_code == HTTPStatus.UNAUTHORIZED:
            # Mirror AWSTokenAuthenticator.REFRESH_TOKEN_AUTHENTICATOR: retry
            # once with Cognito Bearer token and no X-Api-Key.
            kwargs["auth"] = self.auth
            # pylint: disable=missing-timeout
            resp = requests.request(method, url, **kwargs)
        return resp
