"""Tests for asynchronous remote commands and firmware update support."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any
from unittest import mock

import pytest

import pyschlage
from pyschlage import AsyncCommandResponse, Firmware, request
import pyschlage.aio
from pyschlage.exceptions import NotAuthenticatedError
from pyschlage.firmware import (
    firmware_endpoint_for,
    firmware_sni_for,
    parse_firmware_manifest,
    validate_firmware_update_args,
)
from pyschlage.lock import Lock


class TestExports:
    def test_public_exports(self) -> None:
        assert pyschlage.AsyncCommandResponse is AsyncCommandResponse
        assert pyschlage.Firmware is Firmware
        assert pyschlage.aio.AsyncCommandResponse is AsyncCommandResponse
        assert pyschlage.aio.Firmware is Firmware


class TestAsyncCommandResponse:
    def test_from_json_full(self) -> None:
        raw = {
            "id": "cmd-123",
            "deviceId": "dev-456",
            "name": "updatelockfirmware",
            "userId": "user-789",
            "request": {"name": "updatelockfirmware", "data": {}},
            "error": {"statusCode": 400, "message": "Bad request"},
        }
        resp = AsyncCommandResponse.from_json(raw)
        assert resp == AsyncCommandResponse(
            command_id="cmd-123",
            device_id="dev-456",
            name="updatelockfirmware",
            user_id="user-789",
            error_status_code=400,
            error_message="Bad request",
        )

    def test_from_json_minimal(self) -> None:
        resp = AsyncCommandResponse.from_json({"id": "cmd-123"})
        assert resp == AsyncCommandResponse(command_id="cmd-123")

    @pytest.mark.parametrize("raw", [None, [], "oops", 42])
    def test_from_json_non_dict(self, raw: Any) -> None:
        assert AsyncCommandResponse.from_json(raw) == AsyncCommandResponse()

    def test_from_json_malformed_fields(self) -> None:
        raw = {
            "id": 123,
            "deviceId": ["bad"],
            "name": None,
            "userId": {"nested": True},
            "error": {"statusCode": True, "message": 999},
        }
        assert AsyncCommandResponse.from_json(raw) == AsyncCommandResponse()

    def test_from_json_non_dict_error(self) -> None:
        raw = {"id": "cmd-1", "error": "string error"}
        assert AsyncCommandResponse.from_json(raw) == AsyncCommandResponse(
            command_id="cmd-1"
        )

    def test_frozen(self) -> None:
        resp = AsyncCommandResponse(command_id="cmd-1")
        with pytest.raises(FrozenInstanceError):
            resp.command_id = "cmd-2"  # type: ignore[misc]


class TestFirmwareModel:
    def test_from_json_full(self) -> None:
        raw = {
            "version": "11.00.000000",
            "name": "Encode v11",
            "description": "Stability improvements",
            "deviceType": "be489wifi",
            "isPublic": True,
            "extendedVersion": "11.00.000000M",
            "links": [
                {"rel": "notes", "href": "https://example.test/notes"},
                {"rel": "SELF", "href": "https://example.test/fw.bin"},
            ],
        }
        fw = Firmware.from_json(raw)
        assert fw == Firmware(
            version="11.00.000000",
            name="Encode v11",
            description="Stability improvements",
            device_type="be489wifi",
            is_public=True,
            is_mandatory=True,
            url="https://example.test/fw.bin",
        )

    def test_from_json_optional_extended_version(self) -> None:
        raw = {
            "version": "11.00.000000",
            "extendedVersion": "O",
            "links": [{"rel": "self", "href": "https://example.test/fw.bin"}],
        }
        fw = Firmware.from_json(raw)
        assert fw.is_mandatory is False
        assert fw.url == "https://example.test/fw.bin"

    @pytest.mark.parametrize("raw", [None, [], "bad", 123])
    def test_from_json_non_dict(self, raw: Any) -> None:
        assert Firmware.from_json(raw) == Firmware(version="")

    def test_from_json_malformed_fields_and_links(self) -> None:
        raw = {
            "version": 11,
            "name": None,
            "description": ["bad"],
            "deviceType": 123,
            "isPublic": "true",
            "extendedVersion": None,
            "links": [
                "not-a-dict",
                {"rel": "self", "href": ""},
                {"rel": "self", "href": 123},
                {"rel": 123, "href": "https://example.test/skip"},
            ],
        }
        assert Firmware.from_json(raw) == Firmware(
            version="",
            name="",
            description="",
            device_type="",
            is_public=False,
            is_mandatory=False,
            url=None,
        )

    def test_from_json_non_list_links(self) -> None:
        fw = Firmware.from_json({"version": "1.0.0", "links": "invalid"})
        assert fw.url is None

    def test_parse_firmware_manifest_skips_non_dicts(self) -> None:
        raw = [
            {"version": "1.0.0"},
            "bad-entry",
            None,
            {"version": "2.0.0"},
        ]
        assert parse_firmware_manifest(raw) == [
            Firmware(version="1.0.0"),
            Firmware(version="2.0.0"),
        ]

    @pytest.mark.parametrize("raw", [None, {}, "not-a-list", 42])
    def test_parse_firmware_manifest_non_list(self, raw: Any) -> None:
        assert parse_firmware_manifest(raw) == []

    def test_frozen(self) -> None:
        fw = Firmware(version="1.0.0")
        with pytest.raises(FrozenInstanceError):
            fw.version = "2.0.0"  # type: ignore[misc]


class TestFirmwareEndpointMapping:
    @pytest.mark.parametrize(
        ("device_type", "expected"),
        [
            ("be479", "sense2"),
            ("br400", "sensegateway"),
            ("be459", "be459wifi"),
            ("be459ble", "be459wifi"),
            ("be459wifi", "be459wifi"),
            ("be489", "be489wifi"),
            ("be489ble", "be489wifi"),
            ("be489wifi", "be489wifi"),
            ("be489ble2", "be489wifi2"),
            ("be489wb2", "be489wifi2"),
            ("be489wifi2", "be489wifi2"),
            ("be489ble3", "be489wifi3"),
            ("be489wb3", "be489wifi3"),
            ("be489wifi3", "be489wifi3"),
            ("be499", "be499wifi"),
            ("be499ble", "be499wifi"),
            ("be499wifi", "be499wifi"),
            ("be499ble2", "be499wifi2"),
            ("be499wb2", "be499wifi2"),
            ("be499wifi2", "be499wifi2"),
            ("fe789", "fe789wifi"),
            ("fe789ble", "fe789wifi"),
            ("fe789wifi", "fe789wifi"),
            ("fe789ble2", "fe789wifi2"),
            ("fe789wb2", "fe789wifi2"),
            ("fe789wifi2", "fe789wifi2"),
            ("be889", "be889wifi"),
            ("be889ble", "be889wifi"),
            ("be889wifi", "be889wifi"),
            ("gselent", "gselentwifi"),
            ("gselentble", "gselentwifi"),
            ("gselentwifi", "gselentwifi"),
            ("gselsec", "gselsecwifi"),
            ("gselsecble", "gselsecwifi"),
            ("gselsecwifi", "gselsecwifi"),
            ("sselent", "sselentwifi"),
            ("sselentble", "sselentwifi"),
            ("sselentwifi", "sselentwifi"),
            ("sselsec", "sselsecwifi"),
            ("sselsecble", "sselsecwifi"),
            ("sselsecwifi", "sselsecwifi"),
            ("  BE489WIFI  ", "be489wifi"),
        ],
    )
    def test_known_device_types(self, device_type: str, expected: str) -> None:
        assert firmware_endpoint_for(device_type) == expected

    @pytest.mark.parametrize(
        "device_type",
        ["", "   ", "unknown", "be489wifi99", "be489wb", "be499wb", "fe789wb"],
    )
    def test_unknown_device_types_raise(self, device_type: str) -> None:
        with pytest.raises(ValueError, match="Unsupported device type"):
            firmware_endpoint_for(device_type)


class TestFirmwareSni:
    @pytest.mark.parametrize(
        ("device_type", "firmware_version", "expected"),
        [
            # Denali WiFi (be489wifi): sni=0 only below 11.00.000000
            ("be489wifi", "9.0.0", 0),
            ("be489wifi", "09.00.000000", 0),
            ("be489wifi", "10.99.999999", 0),
            ("be489wifi", "10", 0),
            ("be489wifi", "11.00.000000", 1),
            ("be489wifi", "11.0.0", 1),
            ("be489wifi", "11", 1),
            ("be489wifi", "11.0.0.1", 1),
            ("be489wifi", "12.00.000000", 1),
            # Encode Plus WiFi (be499wifi): sni=0 only below 3.00.000000
            ("be499wifi", "2.99.999999", 0),
            ("be499wifi", "02.00.000000", 0),
            ("be499wifi", "3.00.000000", 1),
            ("be499wifi", "3.0.1", 1),
            ("be499wifi", "4.00.000000", 1),
            # Case-insensitive device_type
            ("BE489WIFI", "9.0.0", 0),
            # Other models / generations always use sni=1
            ("be489wifi2", "1.0.0", 1),
            ("be489wifi3", "1.0.0", 1),
            ("be499wifi2", "1.0.0", 1),
            ("be489ble", "1.0.0", 1),
            ("fe789wifi", "1.0.0", 1),
            ("be459wifi", "1.0.0", 1),
            ("be889wifi", "1.0.0", 1),
            ("be479", "1.0.0", 1),
            # Missing or unparseable firmware version defaults to sni=1
            ("be489wifi", None, 1),
            ("be489wifi", "", 1),
            ("be489wifi", "   ", 1),
            ("be489wifi", "v9.0.0", 1),
            ("be489wifi", "9.0.beta", 1),
            ("be489wifi", "\u0669.0.0", 1),
        ],
    )
    def test_sni_calculation(
        self, device_type: str, firmware_version: str | None, expected: int
    ) -> None:
        assert firmware_sni_for(device_type, firmware_version) == expected


class TestValidateFirmwareUpdateArgs:
    def test_valid(self) -> None:
        validate_firmware_update_args("https://example.test/fw.bin", False)
        validate_firmware_update_args("https://example.test/fw.bin", True)

    @pytest.mark.parametrize("url", [None, 123, ["https://example.test/fw.bin"]])
    def test_non_string_url_raises_type_error(self, url: Any) -> None:
        with pytest.raises(TypeError, match="firmware_url"):
            validate_firmware_update_args(url, False)

    @pytest.mark.parametrize("url", ["", "   "])
    def test_empty_url_raises_value_error(self, url: str) -> None:
        with pytest.raises(ValueError, match="firmware_url"):
            validate_firmware_update_args(url, False)

    @pytest.mark.parametrize("delay", [0, 1, "true", None])
    def test_non_bool_delay_raises_type_error(self, delay: Any) -> None:
        with pytest.raises(TypeError, match="delay_update"):
            validate_firmware_update_args("https://example.test/fw.bin", delay)


class TestSyncAsyncCommandsAndFirmware:
    def test_send_async_command(
        self, mock_auth: mock.Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        mock_auth.request.return_value = mock.Mock(
            json=mock.Mock(
                return_value={
                    "id": "cmd-1",
                    "deviceId": lock.device_id,
                    "name": "pinglock",
                    "userId": "user-1",
                }
            )
        )
        resp = lock.send_async_command("pinglock")
        assert resp == AsyncCommandResponse(
            command_id="cmd-1",
            device_id=lock.device_id,
            name="pinglock",
            user_id="user-1",
        )
        mock_auth.request.assert_called_once_with(
            "post",
            f"devices/{lock.device_id}/commands",
            params={"async": "true"},
            json={"data": {}, "name": "pinglock"},
        )

    def test_send_async_command_with_data(
        self, mock_auth: mock.Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        mock_auth.request.return_value = mock.Mock(
            json=mock.Mock(return_value={"id": "cmd-2"})
        )
        resp = lock.send_async_command("custom", {"k": "v"})
        assert resp == AsyncCommandResponse(command_id="cmd-2")
        mock_auth.request.assert_called_once_with(
            "post",
            f"devices/{lock.device_id}/commands",
            params={"async": "true"},
            json={"data": {"k": "v"}, "name": "custom"},
        )

    def test_send_async_command_empty_body(
        self, mock_auth: mock.Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        mock_auth.request.return_value = mock.Mock(
            json=mock.Mock(side_effect=ValueError("empty"))
        )
        assert lock.send_async_command("pinglock") == AsyncCommandResponse()

    def test_send_async_command_unauthenticated(self) -> None:
        lock = Lock(device_id="dev-1")
        with pytest.raises(NotAuthenticatedError):
            lock.send_async_command("pinglock")

    def test_get_command_status(
        self, mock_auth: mock.Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        payload = {
            "commandId": "cmd-1",
            "deviceId": lock.device_id,
            "name": "updatelockfirmware",
            "data": {},
        }
        mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value=payload))
        assert lock.get_command_status(" cmd-1 ") == payload
        mock_auth.request.assert_called_once_with(
            "post",
            f"devices/{lock.device_id}/commands/cmd-1",
        )

    def test_get_command_status_empty_body(
        self, mock_auth: mock.Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        mock_auth.request.return_value = mock.Mock(
            json=mock.Mock(side_effect=ValueError("empty"))
        )
        assert lock.get_command_status("cmd-1") == {}

    @pytest.mark.parametrize("command_id", ["", "   ", None, 123])
    def test_get_command_status_invalid_id(
        self,
        mock_auth: mock.Mock,
        wifi_lock_json: dict[str, Any],
        command_id: Any,
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        with pytest.raises(ValueError, match="command_id"):
            lock.get_command_status(command_id)
        mock_auth.request.assert_not_called()

    def test_get_command_status_unauthenticated(self) -> None:
        lock = Lock(device_id="dev-1")
        with pytest.raises(NotAuthenticatedError):
            lock.get_command_status("cmd-1")

    def test_get_available_firmware_sni_0_and_1(
        self, mock_auth: mock.Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        lock.device_type = "be489wifi"
        lock.firmware_version = "9.0.0"
        mock_auth.request.return_value = mock.Mock(
            json=mock.Mock(
                return_value=[
                    {
                        "version": "11.00.000000",
                        "name": "v11",
                        "description": "desc",
                        "deviceType": "be489wifi",
                        "isPublic": True,
                        "extendedVersion": "M",
                        "links": [{"rel": "self", "href": "https://example.test/v11"}],
                    }
                ]
            )
        )
        firmwares = lock.get_available_firmware()
        assert firmwares == [
            Firmware(
                version="11.00.000000",
                name="v11",
                description="desc",
                device_type="be489wifi",
                is_public=True,
                is_mandatory=True,
                url="https://example.test/v11",
            )
        ]
        mock_auth.request.assert_called_once_with(
            "get",
            "firmware/be489wifi",
            params={"v": 3, "page": 1, "sni": 0},
            base_url=request.FIRMWARE_BASE_URL,
            headers={"Accept": request.FIRMWARE_ACCEPT_HEADER},
            authenticated=False,
        )

        mock_auth.request.reset_mock()
        lock.firmware_version = "11.00.000000"
        lock.get_available_firmware()
        mock_auth.request.assert_called_once_with(
            "get",
            "firmware/be489wifi",
            params={"v": 3, "page": 1, "sni": 1},
            base_url=request.FIRMWARE_BASE_URL,
            headers={"Accept": request.FIRMWARE_ACCEPT_HEADER},
            authenticated=False,
        )

    def test_get_available_firmware_unauthenticated(self) -> None:
        lock = Lock(device_id="dev-1", device_type="be489wifi")
        with pytest.raises(NotAuthenticatedError):
            lock.get_available_firmware()

    @pytest.mark.parametrize(
        ("delay_update", "expected_delay"), [(False, 0), (True, 1)]
    )
    def test_update_firmware(
        self,
        mock_auth: mock.Mock,
        wifi_lock_json: dict[str, Any],
        delay_update: bool,
        expected_delay: int,
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        mock_auth.user_id = "user-123"
        mock_auth.request.return_value = mock.Mock(
            json=mock.Mock(
                return_value={
                    "id": "fw-cmd-1",
                    "deviceId": lock.device_id,
                    "name": "updatelockfirmware",
                    "userId": "user-123",
                }
            )
        )
        resp = lock.update_firmware(
            "https://example.test/fw.bin", delay_update=delay_update
        )
        assert resp == AsyncCommandResponse(
            command_id="fw-cmd-1",
            device_id=lock.device_id,
            name="updatelockfirmware",
            user_id="user-123",
        )
        mock_auth.request.assert_called_once_with(
            "post",
            f"devices/{lock.device_id}/commands",
            params={"async": "true"},
            json={
                "name": "updatelockfirmware",
                "data": {
                    "userId": "user-123",
                    "firmwareVersionURL": "https://example.test/fw.bin",
                    "delayUpdate": expected_delay,
                },
            },
        )

    def test_update_firmware_empty_body(
        self, mock_auth: mock.Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        mock_auth.user_id = "user-123"
        mock_auth.request.return_value = mock.Mock(
            json=mock.Mock(side_effect=ValueError("empty"))
        )
        assert (
            lock.update_firmware("https://example.test/fw.bin")
            == AsyncCommandResponse()
        )

    def test_update_firmware_unauthenticated(self) -> None:
        lock = Lock(device_id="dev-1")
        with pytest.raises(NotAuthenticatedError):
            lock.update_firmware("https://example.test/fw.bin")
