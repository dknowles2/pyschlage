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

    def test_passes_headers_and_unauthenticated(self) -> None:
        req = request.Request(
            "get",
            "firmware/be489wifi",
            headers={"Accept": "application/json; version=3"},
            authenticated=False,
        )
        assert req.kwargs == {
            "headers": {"Accept": "application/json; version=3"},
            "authenticated": False,
        }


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


class TestAsyncCommandsAndFirmware:
    def test_send_async_command_default_data(self) -> None:
        req = request.send_async_command("__device_uuid__", "pinglock")
        assert req == request.Request(
            "post",
            "devices/__device_uuid__/commands",
            params={"async": "true"},
            json={"data": {}, "name": "pinglock"},
        )

    def test_get_command_status(self) -> None:
        req = request.get_command_status("__device_uuid__", "__cmd_id__")
        assert req == request.Request(
            "post", "devices/__device_uuid__/commands/__cmd_id__"
        )

    def test_get_available_firmware(self) -> None:
        req = request.get_available_firmware("be489wifi", sni=0)
        assert req == request.Request(
            "get",
            "firmware/be489wifi",
            params={"v": 3, "page": 1, "sni": 0},
            base_url=request.FIRMWARE_BASE_URL,
            headers={"Accept": request.FIRMWARE_ACCEPT_HEADER},
            authenticated=False,
        )
        assert not request.FIRMWARE_BASE_URL.endswith("/")

    def test_update_lock_firmware(self) -> None:
        req = request.update_lock_firmware(
            "__device_uuid__",
            user_id="__user__",
            firmware_url="https://example.test/fw.bin",
            delay_update=True,
        )
        assert req == request.Request(
            "post",
            "devices/__device_uuid__/commands",
            params={"async": "true"},
            json={
                "data": {
                    "userId": "__user__",
                    "firmwareVersionURL": "https://example.test/fw.bin",
                    "delayUpdate": 1,
                },
                "name": request.UPDATE_LOCK_FIRMWARE,
            },
        )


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

    def test_delete_all_access_codes(self) -> None:
        req = request.delete_all_access_codes("__device_uuid__")
        assert req == request.Request(
            "post",
            "devices/__device_uuid__/commands",
            json={
                "name": "deleteallaccesscodes",
                "data": {"deviceId": "__device_uuid__"},
            },
        )

    def test_put_lock_name(self) -> None:
        req = request.put_lock_name("__device_uuid__", "Front Door")
        assert req == request.Request(
            "put",
            "devices/__device_uuid__",
            json={"name": "Front Door"},
        )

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

    def test_get_bridges(self) -> None:
        assert request.get_bridges() == request.Request(
            "get", "devices", params={"devicetypeId": "br400"}
        )

    def test_get_bridge_url_encoded(self) -> None:
        assert request.get_bridge("br/1") == request.Request("get", "devices/br%2F1")

    def test_put_bridge_name_url_encoded(self) -> None:
        assert request.put_bridge_name("br/1", "Hallway") == request.Request(
            "put", "devices/br%2F1", json={"name": "Hallway"}
        )

    def test_update_bridge_firmware(self) -> None:
        assert request.update_bridge_firmware(
            "__bridge_uuid__",
            user_id="user-uuid",
            firmware_url="https://example.test/br400.bin",
        ) == request.Request(
            "post",
            "devices/__bridge_uuid__/commands",
            json={
                "name": request.UPDATE_BRIDGE_FIRMWARE,
                "data": {
                    "firmwareVersionURL": "https://example.test/br400.bin",
                    "userId": "user-uuid",
                },
            },
        )


class TestSharingAndUsers:
    def test_get_invitations(self) -> None:
        assert request.get_invitations() == request.Request("get", "invitations/")

    def test_create_invitation(self) -> None:
        body = {"name": "Alice", "deviceId": "dev-1", "accessLevel": "guest"}
        assert request.create_invitation(body) == request.Request(
            "post", "invitations/", json=body
        )

    def test_delete_invitation_url_encoded(self) -> None:
        assert request.delete_invitation("inv/1") == request.Request(
            "delete", "invitations/inv%2F1"
        )

    def test_accept_invitation(self) -> None:
        assert request.accept_invitation("tok-123") == request.Request(
            "post", "devices", json={"invitationToken": "tok-123"}
        )

    def test_update_lock_user_url_encoded(self) -> None:
        body = {"identityId": "usr/1", "role": "admin", "friendlyName": "", "email": ""}
        assert request.update_lock_user("dev/1", "usr/1", body) == request.Request(
            "put", "devices/dev%2F1/users/usr%2F1", json=body
        )

    def test_remove_lock_user_url_encoded(self) -> None:
        assert request.remove_lock_user("dev/1", "usr/1") == request.Request(
            "delete", "devices/dev%2F1/users/usr%2F1"
        )
