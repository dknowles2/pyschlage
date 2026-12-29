from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest import mock

import pytest

from pyschlage import Bridge
from pyschlage.aio import Bridge as AioBridge
from pyschlage.bridge import bridge_owner_user_id
from pyschlage.exceptions import NotAuthenticatedError, UnknownError
from pyschlage.user import User


def test_from_json(mock_auth: mock.Mock, bridge_json: dict[str, Any]) -> None:
    bridge = Bridge.from_json(mock_auth, bridge_json)
    assert bridge.device_id == "__bridge_uuid__"
    assert bridge.device_type == "br400"
    assert bridge.name == "Hallway Bridge"
    assert bridge.model_name == "BR400"
    assert bridge.physical_id == "AA:BB:CC:DD:EE:FF"
    assert bridge.serial_number == "BR400-SN-1"
    assert bridge.role == "owner"
    assert bridge.created == datetime(2023, 1, 1, 12, 0, 0, tzinfo=UTC)
    assert bridge.last_updated == datetime(2023, 1, 2, 12, 0, 0, tzinfo=UTC)
    assert bridge.firmware_version == "01.02.03"
    assert bridge.ble_firmware_version == "00.01.02"
    assert bridge.manufacturer_name == "Schlage"
    assert "user-uuid" in bridge.users
    assert len(bridge.related_devices) == 1
    assert bridge.related_devices[0].device_id == "__ble_uuid__"


def test_from_json_empty_and_malformed(mock_auth: mock.Mock) -> None:
    empty = Bridge.from_json(mock_auth, {})
    assert empty.device_id == ""
    assert empty.device_type == "br400"
    assert empty.name == ""
    assert empty.model_name == ""
    assert empty.physical_id is None
    assert empty.serial_number is None
    assert empty.role is None
    assert empty.created is None
    assert empty.last_updated is None
    assert empty.firmware_version is None
    assert empty.ble_firmware_version is None
    assert empty.manufacturer_name is None
    assert empty.users == {}
    assert empty.related_devices == []

    malformed = Bridge.from_json(
        mock_auth,
        {
            "deviceId": 123,
            "devicetypeId": "",
            "name": None,
            "modelName": 456,
            "physicalId": "",
            "serialNumber": 789,
            "role": "  OWNER ",
            "created": "not-a-timestamp",
            "lastUpdated": "   ",
            "attributes": "not-a-dict",
            "users": ["bad", {"identityId": ""}, {"identityId": "u1"}],
            "relatedDevices": ["bad", {"deviceId": ""}],
        },
    )
    assert malformed.device_id == ""
    assert malformed.device_type == "br400"
    assert malformed.role == "owner"
    assert malformed.created is None
    assert malformed.last_updated is None
    assert list(malformed.users.keys()) == ["u1"]
    assert malformed.related_devices == []


def test_aio_bridge_from_json(bridge_json: dict[str, Any]) -> None:
    b1 = AioBridge.from_json(bridge_json)
    b2 = AioBridge.from_json(bridge_json)
    assert b1 == b2
    assert b1.device_id == "__bridge_uuid__"
    assert b1.firmware_version == "01.02.03"
    assert b1.ble_firmware_version == "00.01.02"
    assert b1.manufacturer_name == "Schlage"


def test_bridge_owner_user_id() -> None:
    owner = User(name="Owner", email="o@e.com", user_id="u-owner", role="owner")
    guest = User(name="Guest", email="g@e.com", user_id="u-guest", role="guest")
    blank = User(name="Blank", email="b@e.com", user_id="", role="owner")

    assert bridge_owner_user_id({"g": guest, "o": owner}, "fallback") == "u-owner"
    assert bridge_owner_user_id({"b": blank, "g": guest}, "fallback") == "u-guest"
    assert bridge_owner_user_id({"b": blank}, "fallback") == "fallback"
    assert bridge_owner_user_id(None, "fallback") == "fallback"


def test_refresh(
    mock_auth: mock.Mock, bridge: Bridge, bridge_json: dict[str, Any]
) -> None:
    updated = dict(bridge_json, name="Renamed Bridge")
    mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value=updated))

    bridge.refresh()

    assert bridge.name == "Renamed Bridge"
    mock_auth.request.assert_called_once_with("get", "devices/__bridge_uuid__")


def test_refresh_errors(mock_auth: mock.Mock) -> None:
    with pytest.raises(NotAuthenticatedError):
        Bridge(device_id="__bridge_uuid__").refresh()

    with pytest.raises(ValueError, match="bridge_device_id"):
        Bridge(_auth=mock_auth, device_id="   ").refresh()


def test_ping(mock_auth: mock.Mock, bridge: Bridge) -> None:
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value={"result": {}})
    )
    assert bridge.ping() is True
    mock_auth.request.assert_called_once_with(
        "post",
        "devices/__bridge_uuid__/commands",
        json={"name": "pingbridge", "data": {}},
    )


def test_ping_timeout_returns_false(mock_auth: mock.Mock, bridge: Bridge) -> None:
    mock_auth.request.side_effect = UnknownError("Gateway Timeout", status_code=504)
    assert bridge.ping() is False


def test_ping_non_504_error_propagates(mock_auth: mock.Mock, bridge: Bridge) -> None:
    mock_auth.request.side_effect = UnknownError("boom", status_code=500)
    with pytest.raises(UnknownError, match="boom"):
        bridge.ping()


def test_ping_command_error_propagates(mock_auth: mock.Mock, bridge: Bridge) -> None:
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value={"error": {"statusCode": 500, "message": "failed"}})
    )
    with pytest.raises(UnknownError, match="failed"):
        bridge.ping()


def test_ping_unauthenticated() -> None:
    with pytest.raises(NotAuthenticatedError):
        Bridge(device_id="__bridge_uuid__").ping()


def test_set_name_full_response(
    mock_auth: mock.Mock, bridge: Bridge, bridge_json: dict[str, Any]
) -> None:
    updated = dict(bridge_json, name="Garage Bridge")
    mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value=updated))

    bridge.set_name("  Garage Bridge  ")

    assert bridge.name == "Garage Bridge"
    mock_auth.request.assert_called_once_with(
        "put", "devices/__bridge_uuid__", json={"name": "Garage Bridge"}
    )


def test_set_name_empty_response(mock_auth: mock.Mock, bridge: Bridge) -> None:
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(side_effect=ValueError("No JSON"))
    )

    bridge.set_name("Garage Bridge")

    assert bridge.name == "Garage Bridge"
    assert bridge.firmware_version == "01.02.03"


def test_set_name_sparse_response_preserves_metadata(
    mock_auth: mock.Mock, bridge: Bridge
) -> None:
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(
            return_value={"deviceId": "__bridge_uuid__", "name": "Garage Bridge"}
        )
    )

    bridge.set_name("Garage Bridge")

    assert bridge.name == "Garage Bridge"
    assert bridge.firmware_version == "01.02.03"
    assert bridge.serial_number == "BR400-SN-1"
    assert "user-uuid" in bridge.users
    assert len(bridge.related_devices) == 1


def test_set_name_errors(mock_auth: mock.Mock, bridge: Bridge) -> None:
    with pytest.raises(NotAuthenticatedError):
        Bridge(device_id="__bridge_uuid__").set_name("New")

    for bad_name in ("", "   ", None, 123):
        with pytest.raises(ValueError, match="name"):
            bridge.set_name(bad_name)  # type: ignore[arg-type]


def test_get_available_firmware(mock_auth: mock.Mock, bridge: Bridge) -> None:
    manifest = [
        {
            "version": "01.03.00",
            "name": "Bridge 1.3",
            "deviceType": "sensegateway",
            "isPublic": True,
            "links": [{"rel": "self", "href": "https://example.test/br400.bin"}],
        }
    ]
    mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value=manifest))

    releases = bridge.get_available_firmware()

    assert len(releases) == 1
    assert releases[0].version == "01.03.00"
    assert releases[0].url == "https://example.test/br400.bin"
    mock_auth.request.assert_called_once_with(
        "get",
        "firmware/sensegateway",
        params={"v": 3, "page": 1, "sni": 1},
        base_url="https://api.allegionengage.com/api",
        headers={"Accept": "application/json; version=3"},
        authenticated=False,
    )


def test_get_available_firmware_unauthenticated() -> None:
    with pytest.raises(NotAuthenticatedError):
        Bridge(device_id="__bridge_uuid__").get_available_firmware()


def test_update_firmware(mock_auth: mock.Mock, bridge: Bridge) -> None:
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value={"result": {"status": "ok"}, "error": None})
    )

    bridge.update_firmware("  https://example.test/br400.bin  ")

    mock_auth.request.assert_called_once_with(
        "post",
        "devices/__bridge_uuid__/commands",
        json={
            "name": "fwupdatebridge",
            "data": {
                "firmwareVersionURL": "https://example.test/br400.bin",
                "userId": "user-uuid",
            },
        },
    )


def test_update_firmware_command_error(mock_auth: mock.Mock, bridge: Bridge) -> None:
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(
            return_value={"error": {"statusCode": 400, "message": "bad url"}}
        )
    )
    with pytest.raises(UnknownError, match="bad url"):
        bridge.update_firmware("https://example.test/br400.bin")


def test_update_firmware_errors(mock_auth: mock.Mock, bridge: Bridge) -> None:
    with pytest.raises(NotAuthenticatedError):
        Bridge(device_id="__bridge_uuid__").update_firmware("https://example.test/x")

    with pytest.raises(TypeError, match="firmware_url"):
        bridge.update_firmware(123)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="firmware_url"):
        bridge.update_firmware("   ")
