import asyncio
from collections.abc import AsyncIterator
from typing import Any, cast

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from pyschlage.aio.transport import AiohttpTransport
from pyschlage.auth import API_KEY, Auth
from pyschlage.exceptions import NotAuthorizedError, UnknownError
from pyschlage.request import Request


class StubAuth:
    """An Auth that gives tokens without a connection to Cognito.

    When a token is rejected, the next token has the next number.
    """

    def __init__(self) -> None:
        self.token = "<token>"
        self.rejected: list[str] = []

    async def async_access_token(self) -> str:
        return self.token

    def invalidate_access_token(self, token: str) -> None:
        self.rejected.append(token)
        self.token = f"<token-{len(self.rejected)}>"


class FakeService:
    """A real HTTP server that records requests and serves canned responses."""

    def __init__(self) -> None:
        self.status = 200
        self.body: Any = {"ok": True}
        self.content_type = "application/json"
        self.raw_body: bytes | None = None
        self.delay = 0.0
        # Statuses to send first, one for each request, before ``status``.
        self.statuses: list[int] = []
        self.requests: list[dict[str, Any]] = []

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "query": dict(request.query),
                "headers": dict(request.headers),
                "json": await request.json() if request.can_read_body else None,
            }
        )
        if self.delay:
            await asyncio.sleep(self.delay)
        return web.Response(
            body=(
                self.raw_body
                if self.raw_body is not None
                else web.json_response(self.body).body
            ),
            status=self.statuses.pop(0) if self.statuses else self.status,
            content_type=self.content_type,
        )


@pytest.fixture
def service() -> FakeService:
    return FakeService()


@pytest.fixture
def auth() -> StubAuth:
    return StubAuth()


@pytest.fixture
async def base_url(service: FakeService) -> AsyncIterator[str]:
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", service.handle)
    server = TestServer(app)
    await server.start_server()
    yield str(server.make_url("")).rstrip("/")
    await server.close()


@pytest.fixture
async def transport(auth: StubAuth, base_url: str) -> AsyncIterator[AiohttpTransport]:
    async with aiohttp.ClientSession() as session:
        yield AiohttpTransport(cast(Auth, auth), session, base_url=base_url)


class TestSend:
    async def test_returns_decoded_json(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        service.body = {"identityId": "abc"}
        got = await transport.send(Request("get", "users/@me"))
        assert got == {"identityId": "abc"}

    async def test_sends_auth_headers(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        await transport.send(Request("get", "users/@me"))
        headers = service.requests[0]["headers"]
        assert headers["Authorization"] == "Bearer <token>"
        assert headers["X-Api-Key"] == API_KEY

    async def test_strips_leading_slash(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        await transport.send(Request("get", "/devices"))
        assert service.requests[0]["path"] == "/devices"

    async def test_stringifies_params(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        await transport.send(
            Request("get", "devices", params={"limit": 10, "sort": "desc"})
        )
        assert service.requests[0]["query"] == {"limit": "10", "sort": "desc"}

    async def test_omits_none_params(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        await transport.send(
            Request("post", "notifications", params={"deviceId": None, "a": 1})
        )
        assert service.requests[0]["query"] == {"a": "1"}

    async def test_tolerates_trailing_slash_on_base_url(
        self, auth: StubAuth, base_url: str, service: FakeService
    ) -> None:
        async with aiohttp.ClientSession() as session:
            transport = AiohttpTransport(cast(Auth, auth), session, f"{base_url}/")
            await transport.send(Request("get", "/devices"))
        assert service.requests[0]["path"] == "/devices"

    async def test_omits_empty_params(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        await transport.send(Request("get", "devices", params={}))
        assert service.requests[0]["query"] == {}

    async def test_sends_json_body(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        await transport.send(
            Request("put", "devices/abc", json={"attributes": {"a": 1}})
        )
        assert service.requests[0]["json"] == {"attributes": {"a": 1}}

    async def test_tolerates_wrong_content_type(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        service.content_type = "text/plain"
        service.body = {"ok": True}
        assert await transport.send(Request("get", "devices")) == {"ok": True}

    async def test_handles_empty_204_response(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        service.status = 204
        service.raw_body = b""
        assert await transport.send(Request("delete", "devices/abc/logs")) is None

    async def test_sends_custom_headers_with_auth(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        await transport.send(
            Request("get", "devices", headers={"Accept": "application/json"})
        )
        headers = service.requests[0]["headers"]
        assert headers["Authorization"] == "Bearer <token>"
        assert headers["X-Api-Key"] == API_KEY
        assert headers["Accept"] == "application/json"

    async def test_unauthenticated_200_first_omits_auth_headers(
        self, transport: AiohttpTransport, service: FakeService, auth: StubAuth
    ) -> None:
        service.body = [{"version": "11.00.000000"}]
        got = await transport.send(
            Request(
                "get",
                "firmware/be489wifi",
                headers={"Accept": "application/json; version=3"},
                authenticated=False,
            )
        )
        assert got == [{"version": "11.00.000000"}]
        assert len(service.requests) == 1
        headers = service.requests[0]["headers"]
        assert "Authorization" not in headers
        assert "X-Api-Key" not in headers
        assert headers["Accept"] == "application/json; version=3"
        assert auth.rejected == []

    async def test_unauthenticated_401_retries_once_with_bearer_only(
        self, transport: AiohttpTransport, service: FakeService, auth: StubAuth
    ) -> None:
        service.statuses = [401]
        service.body = [{"version": "11.00.000000"}]
        got = await transport.send(
            Request(
                "get",
                "firmware/be489wifi",
                headers={"Accept": "application/json; version=3"},
                authenticated=False,
            )
        )
        assert got == [{"version": "11.00.000000"}]
        assert len(service.requests) == 2
        first_headers = service.requests[0]["headers"]
        assert "Authorization" not in first_headers
        assert "X-Api-Key" not in first_headers
        retry_headers = service.requests[1]["headers"]
        assert retry_headers["Authorization"] == "Bearer <token>"
        assert "X-Api-Key" not in retry_headers
        assert retry_headers["Accept"] == "application/json; version=3"
        assert auth.rejected == []

    async def test_unauthenticated_401_then_401_raises_not_authorized(
        self, transport: AiohttpTransport, service: FakeService, auth: StubAuth
    ) -> None:
        service.status = 401
        service.body = {"message": "denied"}
        with pytest.raises(NotAuthorizedError, match="denied"):
            await transport.send(
                Request("get", "firmware/be489wifi", authenticated=False)
            )
        assert len(service.requests) == 2
        assert "Authorization" not in service.requests[0]["headers"]
        assert service.requests[1]["headers"]["Authorization"] == "Bearer <token>"
        assert "X-Api-Key" not in service.requests[1]["headers"]
        assert auth.rejected == []


class TestTimeout:
    async def test_applies_its_own_timeout(
        self, auth: StubAuth, base_url: str, service: FakeService
    ) -> None:
        service.delay = 0.2
        async with aiohttp.ClientSession() as session:
            transport = AiohttpTransport(
                cast(Auth, auth),
                session,
                base_url,
                timeout=aiohttp.ClientTimeout(total=0.05),
            )
            with pytest.raises(TimeoutError):
                await transport.send(Request("get", "devices"))

    async def test_none_defers_to_the_session(
        self, auth: StubAuth, base_url: str, service: FakeService
    ) -> None:
        service.delay = 0.2
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=0.05)
        ) as session:
            transport = AiohttpTransport(
                cast(Auth, auth), session, base_url, timeout=None
            )
            with pytest.raises(TimeoutError):
                await transport.send(Request("get", "devices"))

    async def test_default_overrides_the_session(
        self, auth: StubAuth, base_url: str, service: FakeService
    ) -> None:
        service.delay = 0.2
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=0.05)
        ) as session:
            transport = AiohttpTransport(cast(Auth, auth), session, base_url)
            assert await transport.send(Request("get", "devices")) == {"ok": True}


class TestRejectedToken:
    async def test_retries_once_with_a_new_token(
        self, transport: AiohttpTransport, service: FakeService, auth: StubAuth
    ) -> None:
        service.statuses = [401]
        assert await transport.send(Request("get", "devices")) == {"ok": True}
        assert auth.rejected == ["<token>"]
        assert [r["headers"]["Authorization"] for r in service.requests] == [
            "Bearer <token>",
            "Bearer <token-1>",
        ]

    async def test_gives_up_after_one_retry(
        self, transport: AiohttpTransport, service: FakeService, auth: StubAuth
    ) -> None:
        service.status = 401
        service.body = {"message": "nope"}
        with pytest.raises(NotAuthorizedError, match="nope"):
            await transport.send(Request("get", "devices"))
        assert len(service.requests) == 2

    async def test_does_not_retry_forbidden(
        self, transport: AiohttpTransport, service: FakeService, auth: StubAuth
    ) -> None:
        service.status = 403
        with pytest.raises(NotAuthorizedError):
            await transport.send(Request("get", "devices"))
        assert len(service.requests) == 1
        assert auth.rejected == []


class TestAlternateBaseUrl:
    async def test_request_base_url_wins(
        self, service: FakeService, transport: AiohttpTransport
    ) -> None:
        # Set the default root URL of the transport to a host that does not
        # exist. Then a successful call must use the root URL of the request.
        real_base = transport._base_url
        transport._base_url = "http://127.0.0.1:1"
        service.body = {"CAT": "abcd"}
        got = await transport.send(
            Request("post", "catstar/abc", json={"value": "ff"}, base_url=real_base)
        )
        assert got == {"CAT": "abcd"}
        assert service.requests[0]["path"] == "/catstar/abc"


class TestErrors:
    @pytest.mark.parametrize("status", [401, 403])
    async def test_not_authorized(
        self, transport: AiohttpTransport, service: FakeService, status: int
    ) -> None:
        service.status = status
        service.body = {
            "failureMessage": {"errorCode": "E_AUTH", "errorMessage": "nope"}
        }
        with pytest.raises(NotAuthorizedError, match="nope") as excinfo:
            await transport.send(Request("get", "devices"))
        assert excinfo.value.status_code == status
        assert excinfo.value.error_code == "E_AUTH"

    async def test_unknown_error_uses_message(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        service.status = 500
        service.body = {"message": "boom"}
        with pytest.raises(UnknownError, match="boom") as excinfo:
            await transport.send(Request("get", "devices"))
        assert excinfo.value.error_code is None

    @pytest.mark.parametrize(
        ("body", "want_message", "want_error_code"),
        [
            (
                {
                    "statusCode": 500,
                    "error": "Internal Server Error",
                    "failureMessage": {
                        "errorCode": "LOCK_BUSY",
                        "errorMessage": "Lock is busy",
                    },
                },
                "Lock is busy",
                "LOCK_BUSY",
            ),
            (
                {
                    "statusCode": 504,
                    "error": "Gateway Timeout",
                    "failureMessage": {"errorCode": 504, "errorMessage": ""},
                },
                "Gateway Timeout",
                "504",
            ),
            (
                {
                    "statusCode": 500,
                    "failureMessage": {"errorCode": "E_FAIL"},
                },
                "Internal Server Error",
                "E_FAIL",
            ),
        ],
    )
    async def test_unknown_error_parses_command_failure_message(
        self,
        transport: AiohttpTransport,
        service: FakeService,
        body: Any,
        want_message: str,
        want_error_code: str | None,
    ) -> None:
        service.status = 500
        service.body = body
        with pytest.raises(UnknownError, match=want_message) as excinfo:
            await transport.send(Request("post", "devices/abc/commands"))
        assert excinfo.value.status_code == 500
        assert excinfo.value.error_code == want_error_code

    async def test_unknown_error_without_message(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        service.status = 500
        service.body = ["not", "a", "dict"]
        with pytest.raises(UnknownError):
            await transport.send(Request("get", "devices"))

    @pytest.mark.parametrize("body", [{}, {"message": None}, {"message": ""}])
    async def test_unknown_error_falls_back_to_reason(
        self, transport: AiohttpTransport, service: FakeService, body: Any
    ) -> None:
        service.status = 500
        service.body = body
        with pytest.raises(UnknownError, match="Internal Server Error"):
            await transport.send(Request("get", "devices"))

    @pytest.mark.parametrize("status", [404, 409, 500])
    async def test_unknown_error_carries_status_code(
        self, transport: AiohttpTransport, service: FakeService, status: int
    ) -> None:
        service.status = status
        with pytest.raises(UnknownError) as excinfo:
            await transport.send(Request("get", "devices"))
        assert excinfo.value.status_code == status

    async def test_error_page_that_is_not_json(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        service.status = 502
        service.content_type = "text/html"
        service.raw_body = b"<html>upstream unavailable</html>"
        with pytest.raises(UnknownError, match="Bad Gateway") as excinfo:
            await transport.send(Request("get", "devices"))
        assert excinfo.value.status_code == 502

    async def test_success_that_is_not_json_still_raises(
        self, transport: AiohttpTransport, service: FakeService
    ) -> None:
        service.content_type = "text/html"
        service.raw_body = b"<html>surprise</html>"
        with pytest.raises(ValueError):
            await transport.send(Request("get", "devices"))
