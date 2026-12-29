"""Tests for the request shapes shared by both API layers."""

from pyschlage import request


class TestKwargs:
    def test_omits_what_is_not_set(self) -> None:
        assert request.Request("get", "devices").kwargs == {}

    def test_passes_params_and_body(self) -> None:
        req = request.Request("put", "devices/abc", params={"a": 1}, json={"b": 2})
        assert req.kwargs == {"params": {"a": 1}, "json": {"b": 2}}

    def test_passes_an_alternate_base_url(self) -> None:
        req = request.Request("get", "x", base_url="https://example.test/v1")
        assert req.kwargs == {"base_url": "https://example.test/v1"}


class TestMintCat:
    def test_targets_the_catstar_service(self) -> None:
        req = request.mint_cat("__device_uuid__", "0a1b2c")
        assert req.method == "post"
        assert req.path == "catstar/__device_uuid__"
        assert req.json == {"value": "0a1b2c"}
        assert req.base_url == request.CATSTAR_BASE_URL

    def test_base_url_has_no_trailing_slash(self) -> None:
        # Request paths are joined to the root URL with a "/". A "/" at the end
        # of the root URL would give two.
        assert not request.CATSTAR_BASE_URL.endswith("/")


class TestGetCredentials:
    def test_default_limit(self) -> None:
        req = request.get_credentials("__device_uuid__")
        assert req == request.Request(
            "get", "devices/__device_uuid__/storage/fob/", params={"limit": 250}
        )


class TestMaintenanceRequests:
    def test_delete_logs(self) -> None:
        req = request.delete_logs("__device_uuid__")
        assert req == request.Request("delete", "devices/__device_uuid__/logs")

    def test_clear_history(self) -> None:
        req = request.clear_history("__device_uuid__", cat="__cat__", user_id="__uid__")
        assert req == request.Request(
            "post",
            "devices/__device_uuid__/commands",
            json={
                "name": "clearhistory",
                "data": {
                    "CAT": "__cat__",
                    "deviceId": "__device_uuid__",
                    "userId": "__uid__",
                },
            },
        )

    def test_update_lock_datetime(self) -> None:
        req = request.update_lock_datetime(
            "__device_uuid__", cat="__cat__", user_id="__uid__"
        )
        assert req == request.Request(
            "post",
            "devices/__device_uuid__/commands",
            json={
                "name": "updatelockdatetime",
                "data": {
                    "CAT": "__cat__",
                    "deviceId": "__device_uuid__",
                    "userId": "__uid__",
                },
            },
        )

    def test_ping_lock(self) -> None:
        req = request.ping_lock("__device_uuid__")
        assert req == request.Request(
            "post",
            "devices/__device_uuid__/commands",
            json={"name": "pinglock", "data": {}},
        )

    def test_ping_bridge(self) -> None:
        req = request.ping_bridge("__bridge_uuid__")
        assert req == request.Request(
            "post",
            "devices/__bridge_uuid__/commands",
            json={"name": "pingbridge", "data": {}},
        )


class TestBridgeLinkCommands:
    def test_link_lock(self) -> None:
        req = request.link_lock(
            "__bridge_uuid__",
            device_id="__lock_uuid__",
            device_type="be479",
            mac_address="EA:10:CA:87:19:F6",
            cat="abcdef",
            sat="ghijkl",
            user_id="user-uuid",
        )
        assert req == request.Request(
            "post",
            "devices/__bridge_uuid__/commands",
            json={
                "name": "linklock",
                "data": {
                    "deviceId": "__lock_uuid__",
                    "devicetypeId": "be479",
                    "physicalId": "EA:10:CA:87:19:F6",
                    "macAddress": "EA:10:CA:87:19:F6",
                    "CAT": "abcdef",
                    "SAT": "ghijkl",
                    "userId": "user-uuid",
                },
            },
        )

    def test_unlink_lock(self) -> None:
        req = request.unlink_lock(
            "__bridge_uuid__",
            device_id="__lock_uuid__",
            device_type="be479",
            mac_address="EA:10:CA:87:19:F6",
            user_id="user-uuid",
        )
        assert req == request.Request(
            "post",
            "devices/__bridge_uuid__/commands",
            json={
                "name": "unlinklock",
                "data": {
                    "deviceId": "__lock_uuid__",
                    "devicetypeId": "be479",
                    "physicalId": "EA:10:CA:87:19:F6",
                    "macAddress": "EA:10:CA:87:19:F6",
                    "userId": "user-uuid",
                },
            },
        )
