from __future__ import annotations

from typing import Any
from unittest import mock

import pytest

from pyschlage import api
from pyschlage.exceptions import NotAuthorizedError, UnknownError
from pyschlage.lock import Lock


def test_locks(mock_auth: mock.Mock, lock_json: dict[str, Any]) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value=[lock_json]))
    locks = schlage.locks()
    assert len(locks) == 1
    mock_auth.request.assert_called_once_with(
        "get", "devices", params={"archetype": "lock"}
    )


def test_locks_with_access_codes(
    mock_auth: mock.Mock,
    lock_json: dict[str, Any],
    access_code_json: dict[str, Any],
    notification_json: dict[str, Any],
) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = [
        mock.Mock(json=mock.Mock(return_value=[lock_json])),
        mock.Mock(json=mock.Mock(return_value=[notification_json])),
        mock.Mock(json=mock.Mock(return_value=[access_code_json])),
    ]
    locks = schlage.locks(include_access_codes=True)
    assert len(locks) == 1
    mock_auth.request.assert_has_calls(
        [
            mock.call("get", "devices", params={"archetype": "lock"}),
            mock.call(
                "get", "notifications", params={"deviceId": lock_json["deviceId"]}
            ),
            mock.call(
                "get",
                "devices/__wifi_uuid__/storage/accesscode",
                params={"limit": 100},
            ),
        ]
    )


def test_locks_with_credentials(
    mock_auth: mock.Mock,
    lock_json: dict[str, Any],
    credential_json: dict[str, Any],
    notification_json: dict[str, Any],
) -> None:
    encode_json = dict(lock_json, deviceId="__encode_uuid__", devicetypeId="be489wifi")
    selene_json = dict(
        lock_json, deviceId="__selene_uuid__", devicetypeId="gselentwifi"
    )
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = [
        mock.Mock(json=mock.Mock(return_value=[encode_json, selene_json])),
        mock.Mock(json=mock.Mock(return_value=[notification_json])),
        mock.Mock(json=mock.Mock(return_value=[credential_json])),
    ]
    locks = schlage.locks(include_credentials=True)
    assert len(locks) == 2
    assert locks[0].credentials is None
    assert locks[1].credentials is not None
    assert credential_json["fobId"] in locks[1].credentials
    mock_auth.request.assert_has_calls(
        [
            mock.call("get", "devices", params={"archetype": "lock"}),
            mock.call("get", "notifications", params={"deviceId": "__selene_uuid__"}),
            mock.call(
                "get",
                "devices/__selene_uuid__/storage/fob/",
                params={"limit": 250},
            ),
        ]
    )


def test_users(mock_auth: mock.Mock, lock_users_json: list[dict]) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value=lock_users_json)
    )

    users = schlage.users()
    assert len(users) == 2
    mock_auth.request.assert_called_once_with("get", "users")


def test_bridges(mock_auth: mock.Mock, bridge_json: dict[str, Any]) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value=[bridge_json])
    )

    bridges = schlage.bridges()
    assert len(bridges) == 1
    assert bridges[0].device_id == "__bridge_uuid__"
    assert bridges[0].name == "Hallway Bridge"
    mock_auth.request.assert_called_once_with(
        "get", "devices", params={"devicetypeId": "br400"}
    )


def test_ping_bridge_reachable(
    mock_auth: mock.Mock, bridge_json: dict[str, Any]
) -> None:
    schlage = api.Schlage(mock_auth)
    assert schlage.ping_bridge("__bridge_uuid__") is True
    bridge = api.Bridge.from_json(mock_auth, bridge_json)
    assert schlage.ping_bridge(bridge) is True
    assert mock_auth.request.call_args_list == [
        mock.call(
            "post",
            "devices/__bridge_uuid__/commands",
            json={"name": "pingbridge", "data": {}},
        ),
        mock.call(
            "post",
            "devices/__bridge_uuid__/commands",
            json={"name": "pingbridge", "data": {}},
        ),
    ]


def test_ping_bridge_timeout_returns_false(mock_auth: mock.Mock) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = UnknownError("Gateway Timeout", status_code=504)
    assert schlage.ping_bridge("__bridge_uuid__") is False


@pytest.mark.parametrize("status_code", [401, 403, 500, None])
def test_ping_bridge_propagates_non_504_unknown_error(
    mock_auth: mock.Mock, status_code: int | None
) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = UnknownError("boom", status_code=status_code)
    with pytest.raises(UnknownError, match="boom"):
        schlage.ping_bridge("__bridge_uuid__")


def test_ping_bridge_propagates_not_authorized(mock_auth: mock.Mock) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = NotAuthorizedError("denied")
    with pytest.raises(NotAuthorizedError, match="denied"):
        schlage.ping_bridge("__bridge_uuid__")


def test_ping_bridge_command_error_504_returns_false(mock_auth: mock.Mock) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(
            return_value={
                "result": None,
                "error": {"statusCode": 504, "message": "Bridge offline"},
            }
        )
    )
    assert schlage.ping_bridge("__bridge_uuid__") is False


def test_ping_bridge_command_error_non_504_raises(mock_auth: mock.Mock) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(
            return_value={
                "result": None,
                "error": {"statusCode": 500, "message": "Bridge error"},
            }
        )
    )
    with pytest.raises(UnknownError, match="Bridge error") as exc_info:
        schlage.ping_bridge("__bridge_uuid__")
    assert exc_info.value.status_code == 500


def test_link_lock_to_bridge_uses_owner_user_id(
    mock_auth: mock.Mock, ble_lock_json: dict[str, Any]
) -> None:
    schlage = api.Schlage(mock_auth)
    lock = Lock.from_json(mock_auth, ble_lock_json)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value={"result": {"status": "ok"}, "error": None})
    )

    schlage.link_lock_to_bridge("__bridge_uuid__", lock)

    mock_auth.request.assert_called_once_with(
        "post",
        "devices/__bridge_uuid__/commands",
        json={
            "name": "linklock",
            "data": {
                "deviceId": "__ble_uuid__",
                "devicetypeId": "be479",
                "physicalId": "EA:10:CA:87:19:F6",
                "macAddress": "EA:10:CA:87:19:F6",
                "CAT": "abcdef",
                "SAT": "ghijkl",
                "userId": "user-uuid",
            },
        },
    )


def test_link_lock_to_bridge_falls_back_to_auth_user_id(
    mock_auth: mock.Mock, ble_lock_json: dict[str, Any]
) -> None:
    ble_lock_json["users"] = []
    schlage = api.Schlage(mock_auth)
    lock = Lock.from_json(mock_auth, ble_lock_json)
    mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value="ok"))

    schlage.link_lock_to_bridge("__bridge_uuid__", lock)

    mock_auth.request.assert_called_once_with(
        "post",
        "devices/__bridge_uuid__/commands",
        json={
            "name": "linklock",
            "data": {
                "deviceId": "__ble_uuid__",
                "devicetypeId": "be479",
                "physicalId": "EA:10:CA:87:19:F6",
                "macAddress": "EA:10:CA:87:19:F6",
                "CAT": "abcdef",
                "SAT": "ghijkl",
                "userId": "<user-id>",
            },
        },
    )


def test_link_lock_to_bridge_validation_errors(
    mock_auth: mock.Mock, ble_lock_json: dict[str, Any]
) -> None:
    schlage = api.Schlage(mock_auth)
    lock = Lock.from_json(mock_auth, ble_lock_json)

    with pytest.raises(ValueError, match="bridge_device_id"):
        schlage.link_lock_to_bridge("   ", lock)

    lock.device_id = "  "
    with pytest.raises(ValueError, match="device_id"):
        schlage.link_lock_to_bridge("__bridge_uuid__", lock)
    lock.device_id = "__ble_uuid__"

    lock.device_type = "be489wifi"
    with pytest.raises(ValueError, match="Sense"):
        schlage.link_lock_to_bridge("__bridge_uuid__", lock)
    lock.device_type = "be479"

    lock.mac_address = "  "
    with pytest.raises(ValueError, match="mac_address"):
        schlage.link_lock_to_bridge("__bridge_uuid__", lock)
    lock.mac_address = "EA:10:CA:87:19:F6"

    lock._cat = ""
    with pytest.raises(ValueError, match="CAT and SAT"):
        schlage.link_lock_to_bridge("__bridge_uuid__", lock)
    lock._cat = "abcdef"

    lock._sat = ""
    with pytest.raises(ValueError, match="CAT and SAT"):
        schlage.link_lock_to_bridge("__bridge_uuid__", lock)


def test_link_lock_to_bridge_command_error(
    mock_auth: mock.Mock, ble_lock_json: dict[str, Any]
) -> None:
    schlage = api.Schlage(mock_auth)
    lock = Lock.from_json(mock_auth, ble_lock_json)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(
            return_value={
                "result": None,
                "error": {"statusCode": 409, "message": "Bridge full"},
            }
        )
    )

    with pytest.raises(UnknownError, match="Bridge full") as exc_info:
        schlage.link_lock_to_bridge("__bridge_uuid__", lock)
    assert exc_info.value.status_code == 409


def test_unlink_lock_from_bridge(
    mock_auth: mock.Mock, ble_lock_json: dict[str, Any]
) -> None:
    schlage = api.Schlage(mock_auth)
    lock = Lock.from_json(mock_auth, ble_lock_json)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value={"result": {}})
    )

    schlage.unlink_lock_from_bridge("__bridge_uuid__", lock)

    mock_auth.request.assert_called_once_with(
        "post",
        "devices/__bridge_uuid__/commands",
        json={
            "name": "unlinklock",
            "data": {
                "deviceId": "__ble_uuid__",
                "devicetypeId": "be479",
                "physicalId": "EA:10:CA:87:19:F6",
                "macAddress": "EA:10:CA:87:19:F6",
                "userId": "user-uuid",
            },
        },
    )


def test_unlink_lock_from_bridge_command_error_defaults(
    mock_auth: mock.Mock, ble_lock_json: dict[str, Any]
) -> None:
    schlage = api.Schlage(mock_auth)
    lock = Lock.from_json(mock_auth, ble_lock_json)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value={"error": {"statusCode": "bad", "message": ""}})
    )

    with pytest.raises(UnknownError, match="Failed to unlink lock from bridge") as exc:
        schlage.unlink_lock_from_bridge("__bridge_uuid__", lock)
    assert exc.value.status_code is None


def test_unlink_lock_from_bridge_empty_body_succeeds(
    mock_auth: mock.Mock, ble_lock_json: dict[str, Any]
) -> None:
    schlage = api.Schlage(mock_auth)
    lock = Lock.from_json(mock_auth, ble_lock_json)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(side_effect=ValueError("No JSON body"))
    )

    schlage.unlink_lock_from_bridge("__bridge_uuid__", lock)
    mock_auth.request.assert_called_once()


def test_invitations(mock_auth: mock.Mock, invitation_json: dict[str, Any]) -> None:
    other = dict(invitation_json, inviteId="invite-uuid-2", deviceId="__other__")
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value=[invitation_json, other])
    )

    all_invites = schlage.invitations()
    assert len(all_invites) == 2
    assert all_invites[0].invite_id == "invite-uuid-1"
    mock_auth.request.assert_called_once_with("get", "invitations/")

    filtered = schlage.invitations(device_id="__wifi_uuid__")
    assert len(filtered) == 1
    assert filtered[0].invite_id == "invite-uuid-1"


def test_delete_invitation(mock_auth: mock.Mock) -> None:
    schlage = api.Schlage(mock_auth)
    schlage.delete_invitation(" invite-uuid-1 ")
    mock_auth.request.assert_called_once_with("delete", "invitations/invite-uuid-1")


@pytest.mark.parametrize("bad_id", ["", "   ", None])
def test_delete_invitation_invalid(mock_auth: mock.Mock, bad_id: Any) -> None:
    schlage = api.Schlage(mock_auth)
    with pytest.raises(ValueError, match="invite_id"):
        schlage.delete_invitation(bad_id)


def test_accept_invitation(mock_auth: mock.Mock, lock_json: dict[str, Any]) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value=lock_json))

    lock = schlage.accept_invitation("  secret-invite-token  ")

    assert isinstance(lock, Lock)
    assert lock.device_id == lock_json["deviceId"]
    assert lock.name == lock_json["name"]
    mock_auth.request.assert_called_once_with(
        "post", "devices", json={"invitationToken": "secret-invite-token"}
    )


@pytest.mark.parametrize("bad_token", ["", "   ", None, 123])
def test_accept_invitation_invalid(mock_auth: mock.Mock, bad_token: Any) -> None:
    schlage = api.Schlage(mock_auth)
    with pytest.raises(ValueError, match="token"):
        schlage.accept_invitation(bad_token)
    mock_auth.request.assert_not_called()


def test_accept_invitation_sparse_response_fetches_lock(
    mock_auth: mock.Mock, lock_json: dict[str, Any]
) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = [
        mock.Mock(json=mock.Mock(return_value={"deviceId": "__wifi_uuid__"})),
        mock.Mock(json=mock.Mock(return_value=lock_json)),
    ]

    lock = schlage.accept_invitation("secret-invite-token")

    assert isinstance(lock, Lock)
    assert lock.device_id == "__wifi_uuid__"
    assert lock.name == lock_json["name"]
    mock_auth.request.assert_has_calls(
        [
            mock.call(
                "post", "devices", json={"invitationToken": "secret-invite-token"}
            ),
            mock.call("get", "devices/__wifi_uuid__"),
        ]
    )


@pytest.mark.parametrize("bad_body", [None, "ok", [], {}, {"deviceId": "   "}])
def test_accept_invitation_unexpected_response(
    mock_auth: mock.Mock, bad_body: Any
) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value=bad_body))

    with pytest.raises(UnknownError, match="Unexpected response accepting invitation"):
        schlage.accept_invitation("secret-invite-token")
