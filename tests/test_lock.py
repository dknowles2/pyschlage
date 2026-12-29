from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from unittest.mock import Mock, call, patch

import pytest

from pyschlage.code import AccessCode, DaysOfWeek
from pyschlage.device import (
    AlarmMode,
    BatteryState,
    DoorState,
    LockState,
    OperatingMode,
)
from pyschlage.exceptions import (
    NotAuthenticatedError,
    NotAuthorizedError,
    UnknownError,
)
from pyschlage.lock import AUTO_LOCK_TIMES, Lock, LockSchedule, SupportedFeatures
from pyschlage.log import LockLog
from pyschlage.notification import Notification
from pyschlage.user import User


class TestLock:
    def test_from_json(self, mock_auth, lock_json):
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock._auth == mock_auth
        assert lock.device_id == "__wifi_uuid__"
        assert lock.name == "Door Lock"
        assert lock.model_name == "__model_name__"
        assert lock.device_type == "be489wifi"
        assert lock.connected is True
        assert lock.battery_level == 95
        assert lock.battery_voltage == 5319
        assert lock.is_locked
        assert lock._cat == "01234"
        assert lock._sat == "98765"
        assert lock.is_jammed is False
        assert lock.beeper_enabled is True
        assert lock.lock_and_leave_enabled is True
        assert lock.auto_lock_time == 0
        assert lock.firmware_version == "10.00.00264232"
        assert lock.mac_address == "AA:BB:CC:00:11:22"
        assert lock.timezone == timezone(timedelta(hours=-5))
        assert lock.users == {
            "user-uuid": User("asdf", "asdf@asdf.com", "user-uuid", "owner"),
            "foo-bar-uuid": User("Foo Bar", "foo@bar.xyz", "foo-bar-uuid", "guest"),
        }

    def test_from_json_attributes(self, mock_auth, lock_json):
        lock_json["attributes"].update(
            {
                "doorState": 1,
                "manufacturerName": "Schlage ",
                "maxUserCodes": 250,
                "opMode": 2,
            }
        )
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.ble_firmware_version == "0118.000103.015"
        assert lock.wifi_firmware_version == "03.15.00.01"
        assert lock.keypad_firmware_version == "03.00.00250052"
        assert lock.serial_number == "d34db33f"
        assert lock.manufacturer_name == "Schlage "
        assert lock.access_code_length == 4
        assert lock.max_user_codes == 250
        assert lock.battery_low_state == BatteryState.NORMAL
        assert lock.door_state == DoorState.OPEN
        assert lock.alarm_mode == AlarmMode.DISABLED
        assert lock.alarm_sensitivity == 0
        assert lock.operating_mode == OperatingMode.HOMEKIT
        assert lock.supported_features == SupportedFeatures()

    def test_from_json_supported_features(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        lock_json["attributes"]["supportedFeatures"] = {
            "activityAlarm": 1,
            "scheduledLocking": 2,
            "vlac": 1,
            "wifiUpdateCommand": 1,
        }
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.supported_features == SupportedFeatures(
            activity_alarm=True,
            scheduled_locking=True,
            variable_length_access_codes=True,
            wifi_update_command=True,
        )

    @pytest.mark.parametrize(
        "supported_features",
        [
            None,
            {},
            {
                "activityAlarm": 0,
                "scheduledLocking": -1,
                "vlac": None,
                "wifiUpdateCommand": 0,
            },
        ],
    )
    def test_from_json_supported_features_false_or_missing(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        supported_features: Any,
    ) -> None:
        lock_json["attributes"]["supportedFeatures"] = supported_features
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.supported_features == SupportedFeatures()

    def test_supported_features_frozen(self) -> None:
        features = SupportedFeatures()
        with pytest.raises(FrozenInstanceError):
            features.activity_alarm = True  # type: ignore[misc]

    def test_from_json_attributes_missing(
        self, mock_auth, wifi_lock_unavailable_json
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_unavailable_json)
        assert lock.access_code_length is None
        assert lock.battery_low_state is None
        assert lock.door_state is None
        assert lock.alarm_mode is None
        assert lock.operating_mode is None
        assert lock.timezone is None

    @pytest.mark.parametrize(
        ("raw_tz", "want_tz"),
        [
            (0, UTC),
            (0.0, UTC),
            (-16, timezone(timedelta(hours=-4))),
            (-20, timezone(timedelta(hours=-5))),
            (-20.0, timezone(timedelta(hours=-5))),
            (-14, timezone(timedelta(hours=-3, minutes=-30))),
            (22, timezone(timedelta(hours=5, minutes=30))),
            (22.0, timezone(timedelta(hours=5, minutes=30))),
            (23, timezone(timedelta(hours=5, minutes=45))),
            (-48, timezone(timedelta(hours=-12))),
            (56, timezone(timedelta(hours=14))),
        ],
    )
    def test_from_json_timezone_valid(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        raw_tz: float,
        want_tz: timezone,
    ) -> None:
        lock_json["attributes"]["timezone"] = raw_tz
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.timezone == want_tz

    @pytest.mark.parametrize(
        "raw_tz",
        [
            None,
            True,
            False,
            -20.5,
            0.25,
            float("nan"),
            float("inf"),
            float("-inf"),
            "-20",
            -999,
            -60,
            -49,
            57,
        ],
    )
    def test_from_json_timezone_invalid(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        raw_tz: Any,
    ) -> None:
        lock_json["attributes"]["timezone"] = raw_tz
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.timezone is None

    def test_from_json_timezone_missing_in_attributes(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        # Even if top-level timezone is present, only attributes.timezone is read.
        del lock_json["attributes"]["timezone"]
        assert lock_json["timezone"] == -20
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.timezone is None

    def test_from_json_timezone_suppressed_for_sense_and_bridged(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        ble_lock_json: dict[str, Any],
    ) -> None:
        # Bridged Sense fixture (be479 + relatedDevices + bogus -60).
        assert Lock.from_json(mock_auth, ble_lock_json).timezone is None

        # Standalone Sense (be479, no relatedDevices) with valid offset is suppressed.
        ble_lock_json["relatedDevices"] = []
        ble_lock_json["attributes"]["timezone"] = -20
        assert Lock.from_json(mock_auth, ble_lock_json).timezone is None

        # Non-Sense lock with relatedDevices (bridged) is also suppressed.
        lock_json["relatedDevices"] = [{"deviceId": "__bridge_uuid__"}]
        lock_json["attributes"]["timezone"] = -20
        assert Lock.from_json(mock_auth, lock_json).timezone is None

        # Non-empty raw relatedDevices suppresses even if entries are malformed.
        lock_json["relatedDevices"] = [{}]
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.related_devices == []
        assert lock.timezone is None

    @pytest.mark.parametrize(
        ("raw_length", "want_length"),
        [
            (4, 4),
            (6, 6),
            (8, 8),
            (0, None),
            (-1, None),
            (-2, None),
            (None, None),
        ],
    )
    def test_from_json_access_code_length(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        raw_length: int | None,
        want_length: int | None,
    ) -> None:
        lock_json["attributes"]["accessCodeLength"] = raw_length
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.access_code_length == want_length

    def test_from_json_unknown_enum_values(self, mock_auth, lock_json) -> None:
        lock_json["attributes"].update(
            {
                "batteryLowState": 99,
                "doorState": 99,
                "alarmSelection": 99,
                "opMode": 99,
            }
        )
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.battery_low_state == BatteryState.UNKNOWN
        assert lock.door_state == DoorState.UNKNOWN
        assert lock.alarm_mode == AlarmMode.UNKNOWN
        assert lock.operating_mode == OperatingMode.UNKNOWN

    def test_from_json_cat_optional(
        self, mock_auth: Mock, lock_json: dict[Any, Any]
    ) -> None:
        lock_json.pop("CAT", None)
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock._cat == ""

    def test_from_json_no_connected(
        self, mock_auth: Mock, lock_json: dict[Any, Any]
    ) -> None:
        lock_json.pop("connected")
        lock = Lock.from_json(mock_auth, lock_json)
        assert not lock.connected

    def test_from_json_is_jammed(self, mock_auth, lock_json):
        lock_json["attributes"]["lockState"] = 2
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.is_locked is False
        assert lock.is_jammed

    @pytest.mark.parametrize(
        ("lock_state", "is_locked", "is_jammed"),
        [
            (0, False, False),  # UNLOCKED
            (1, True, False),  # LOCKED
            (2, False, True),  # JAMMED
            (3, None, None),  # UNKNOWN
            (4, False, True),  # MOTOR_JAMMED
            (5, False, False),  # PASSAGE_MODE
            (6, True, False),  # DEADLOCKED
            (-1, None, None),  # INVALID
        ],
    )
    def test_from_json_lock_states(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        lock_state: int,
        is_locked: bool | None,
        is_jammed: bool | None,
    ) -> None:
        lock_json["attributes"]["lockState"] = lock_state
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.is_locked is is_locked
        assert lock.is_jammed is is_jammed

    def test_from_json_wifi_lock_unavailable(
        self, mock_auth, wifi_lock_unavailable_json
    ):
        lock = Lock.from_json(mock_auth, wifi_lock_unavailable_json)
        assert lock.battery_level is None
        assert lock.battery_voltage is None
        assert lock.firmware_version is None
        assert lock.is_locked is None
        assert lock.is_jammed is None

    def test_from_json_no_model_name(
        self, mock_auth: Mock, lock_json: dict[Any, Any]
    ) -> None:
        lock_json.pop("modelName", None)
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.model_name == ""

    @pytest.mark.parametrize(
        "diagnostics", [{}, None, {"currentVoltage": 5319}, "missing"]
    )
    def test_from_json_no_battery_voltage(
        self, mock_auth: Mock, lock_json: dict[Any, Any], diagnostics: Any
    ) -> None:
        if diagnostics == "missing":
            lock_json["attributes"].pop("diagnostics")
        else:
            lock_json["attributes"]["diagnostics"] = diagnostics
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.battery_voltage is None

    def test_diagnostics(self, mock_auth: Mock, lock_json: dict) -> None:
        lock = Lock.from_json(mock_auth, lock_json)
        want = {
            "CAT": "<REDACTED>",
            "SAT": "<REDACTED>",
            "attributes": {
                "CAT": "<REDACTED>",
                "SAT": "<REDACTED>",
                "accessCodeLength": 4,
                "actAlarmBuzzerEnabled": 0,
                "actAlarmState": 0,
                "actuationCurrentMax": 226,
                "alarmSelection": 0,
                "alarmSensitivity": 0,
                "alarmState": 0,
                "autoLockTime": 0,
                "batteryChangeDate": 1669017530,
                "batteryLevel": 95,
                "batteryLowState": 0,
                "batterySaverConfig": {"activePeriod": [], "enabled": 0},
                "batterySaverState": 0,
                "beeperEnabled": 1,
                "bleFirmwareVersion": "0118.000103.015",
                "diagnostics": {
                    "currentVoltage": 5319,
                    "filterVoltage": 5319,
                    "noLoadVoltage": 5319,
                    "someOtherReading": "<REDACTED>",
                },
                "firmwareUpdate": {
                    "status": {"additionalInfo": None, "updateStatus": None}
                },
                "homePosCurrentMax": 153,
                "keypadFirmwareVersion": "03.00.00250052",
                "lockAndLeaveEnabled": 1,
                "lockState": 1,
                "lockStateMetadata": {
                    "UUID": "<REDACTED>",
                    "actionType": "periodicDeepQuery",
                    "clientId": "<REDACTED>",
                    "name": "<REDACTED>",
                },
                "macAddress": "<REDACTED>",
                "mainFirmwareVersion": "10.00.00264232",
                "mode": 2,
                "modelName": "__model_name__",
                "periodicDeepQueryTimeSetting": 60,
                "psPollEnabled": 1,
                "serialNumber": "<REDACTED>",
                "timezone": -20,
                "wifiFirmwareVersion": "03.15.00.01",
                "wifiRssi": -42,
            },
            "connected": True,
            "connectivityUpdated": "2022-12-04T20:58:22.000Z",
            "created": "2020-04-05T21:53:11.000Z",
            "deviceId": "<REDACTED>",
            "devicetypeId": "be489wifi",
            "lastUpdated": "2022-12-04T20:58:22.000Z",
            "macAddress": "<REDACTED>",
            "modelName": "__model_name__",
            "name": "Door Lock",
            "physicalId": "<REDACTED>",
            "relatedDevices": ["<REDACTED>"],
            "role": "owner",
            "serialNumber": "<REDACTED>",
            "timezone": -20,
            "users": ["<REDACTED>"],
        }
        assert lock.get_diagnostics() == want

    def test_refresh(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().refresh()
        lock = Lock.from_json(mock_auth, lock_json)
        lock_json["name"] = "<NAME>"

        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=lock_json)),
            Mock(json=Mock(return_value=[notification_json])),
            Mock(json=Mock(return_value=[access_code_json])),
        ]
        lock.refresh()

        mock_auth.request.assert_has_calls([call("get", "devices/__wifi_uuid__")])
        assert lock.name == "<NAME>"

    def test_refresh_preserves_access_codes(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
        access_code: AccessCode,
    ) -> None:
        """Regression test for https://github.com/dknowles2/pyschlage/issues/303.

        refresh() without include_access_codes=True must keep the access codes
        from a previous fetch. It must not clear them.
        """
        lock = Lock.from_json(mock_auth, lock_json)
        assert access_code.access_code_id is not None
        lock.access_codes = {access_code.access_code_id: access_code}

        lock_json["name"] = "<NAME>"
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=lock_json)),
        ]
        lock.refresh(include_access_codes=False)

        assert lock.name == "<NAME>"
        assert lock.access_codes == {access_code.access_code_id: access_code}

    def test_refresh_clears_access_codes_when_not_previously_fetched(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        access_code_json: dict[str, Any],
    ) -> None:
        """Access codes should remain None when they were never fetched."""
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.access_codes is None

        lock_json["name"] = "<NAME>"
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=lock_json)),
        ]
        lock.refresh(include_access_codes=False)

        assert lock.name == "<NAME>"
        assert lock.access_codes is None

    def test_refresh_with_access_codes(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().refresh()
        lock = Lock.from_json(mock_auth, lock_json)
        lock_json["name"] = "<NAME>"

        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=lock_json)),
            Mock(json=Mock(return_value=[notification_json])),
            Mock(json=Mock(return_value=[access_code_json])),
        ]
        lock.refresh(include_access_codes=True)

        mock_auth.request.assert_has_calls(
            [
                call("get", "devices/__wifi_uuid__"),
                call(
                    "get", "notifications", params={"deviceId": lock_json["deviceId"]}
                ),
                call(
                    "get",
                    "devices/__wifi_uuid__/storage/accesscode",
                    params={"limit": 100},
                ),
            ]
        )
        assert lock.name == "<NAME>"

    def test_send_command_unauthenticated(self):
        with pytest.raises(NotAuthenticatedError):
            Lock().send_command("foo", data={"bar": "baz"})

    def test_lock_wifi(self, mock_auth, wifi_lock_json):
        initial_json = deepcopy(wifi_lock_json)
        initial_json["attributes"]["lockState"] = 0
        lock = Lock.from_json(mock_auth, initial_json)

        new_json = deepcopy(wifi_lock_json)
        new_json["attributes"]["lockState"] = 1

        mock_auth.request.return_value = Mock(json=Mock(return_value=new_json))
        lock.lock()

        mock_auth.request.assert_called_once_with(
            "put", "devices/__wifi_uuid__", json={"attributes": {"lockState": 1}}
        )
        assert lock.is_locked

    @pytest.mark.parametrize(
        "device_type",
        ["gselentwifi", "gselsecwifi", "sselentwifi", "sselsecwifi"],
    )
    def test_lock_selene(self, mock_auth, wifi_lock_json, device_type: str):
        # Selene locks are WiFi locks, so the lock state is written as an
        # attribute, not sent as a command.
        initial_json = deepcopy(wifi_lock_json)
        initial_json["devicetypeId"] = device_type
        initial_json["attributes"]["lockState"] = 0
        lock = Lock.from_json(mock_auth, initial_json)

        new_json = deepcopy(initial_json)
        new_json["attributes"]["lockState"] = 1
        mock_auth.request.return_value = Mock(json=Mock(return_value=new_json))
        lock.lock()

        mock_auth.request.assert_called_once_with(
            "put", "devices/__wifi_uuid__", json={"attributes": {"lockState": 1}}
        )
        assert lock.is_locked

    def test_unlock_wifi(self, mock_auth, wifi_lock_json):
        initial_json = deepcopy(wifi_lock_json)
        initial_json["attributes"]["lockState"] = 1
        lock = Lock.from_json(mock_auth, initial_json)

        new_json = deepcopy(wifi_lock_json)
        new_json["attributes"]["lockState"] = 0

        mock_auth.request.return_value = Mock(json=Mock(return_value=new_json))
        lock.unlock()

        mock_auth.request.assert_called_once_with(
            "put", "devices/__wifi_uuid__", json={"attributes": {"lockState": 0}}
        )
        assert not lock.is_locked

    def test_lock_ble(self, mock_auth, ble_lock_json):
        with pytest.raises(NotAuthenticatedError):
            Lock().lock()

        initial_json = deepcopy(ble_lock_json)
        initial_json["attributes"]["lockState"] = 0
        lock = Lock.from_json(mock_auth, initial_json)
        mock_auth.request.return_value = Mock(
            json=Mock(
                return_value={
                    "result": {
                        "state": 1,
                        "batteryLevel": 77,
                        "alarmEnabled": 2,
                    },
                    "error": None,
                }
            )
        )
        lock.lock()

        command_json = {
            "data": {
                "CAT": "abcdef",
                "deviceId": "__ble_uuid__",
                "state": 1,
                "userId": "<user-id>",
            },
            "name": "changelockstate",
        }
        mock_auth.request.assert_called_once_with(
            "post", "devices/__ble_uuid__/commands", json=command_json
        )
        assert lock.is_locked is True
        assert lock.is_jammed is False
        assert lock.battery_level == 77
        assert lock.alarm_mode == AlarmMode.TAMPER

    def test_unlock_ble(self, mock_auth, ble_lock_json):
        with pytest.raises(NotAuthenticatedError):
            Lock().unlock()

        lock = Lock.from_json(mock_auth, ble_lock_json)
        mock_auth.request.return_value = Mock(
            json=Mock(
                return_value={
                    "result": {
                        "state": 0,
                        "batteryLevel": 60,
                        "alarmSelection": 3,
                    },
                    "error": None,
                }
            )
        )
        lock.unlock()

        command_json = {
            "data": {
                "CAT": "abcdef",
                "deviceId": "__ble_uuid__",
                "state": 0,
                "userId": "<user-id>",
            },
            "name": "changelockstate",
        }
        mock_auth.request.assert_called_once_with(
            "post", "devices/__ble_uuid__/commands", json=command_json
        )
        assert lock.is_locked is False
        assert lock.is_jammed is False
        assert lock.battery_level == 60
        assert lock.alarm_mode == AlarmMode.FORCED_ENTRY

    @pytest.mark.parametrize(
        ("result_payload", "want_locked", "want_jammed", "want_battery", "want_alarm"),
        [
            (
                {"state": 2},
                False,
                True,
                66,
                AlarmMode.DISABLED,
            ),
            (
                {"lockState": 4, "batteryLevel": 50, "alarmSelection": 1},
                False,
                True,
                50,
                AlarmMode.LOCK_UNLOCK,
            ),
            (
                {"state": 3},
                None,
                None,
                66,
                AlarmMode.DISABLED,
            ),
            (
                {},
                True,
                False,
                66,
                AlarmMode.DISABLED,
            ),
        ],
    )
    def test_toggle_ble_result_variants(
        self,
        mock_auth: Mock,
        ble_lock_json: dict[str, Any],
        result_payload: dict[str, Any],
        want_locked: bool | None,
        want_jammed: bool | None,
        want_battery: int | None,
        want_alarm: AlarmMode | None,
    ) -> None:
        lock = Lock.from_json(mock_auth, ble_lock_json)
        # Note: when the reply has an error and a valid result dict, the app
        # updates the state from the result. It does not fail.
        mock_auth.request.return_value = Mock(
            json=Mock(
                return_value={
                    "result": result_payload,
                    "error": {"statusCode": 0, "message": "ignored"},
                }
            )
        )
        lock.unlock()
        assert lock.is_locked is want_locked
        assert lock.is_jammed is want_jammed
        assert lock.battery_level == want_battery
        assert lock.alarm_mode == want_alarm

    @pytest.mark.parametrize(
        ("response_payload", "want_message", "want_status_code"),
        [
            (
                {
                    "result": None,
                    "error": {"statusCode": 504, "message": "Lock timed out"},
                },
                "Lock timed out",
                504,
            ),
            (
                {"error": {"message": "Bridge offline"}},
                "Bridge offline",
                None,
            ),
            (
                {"result": None, "error": {"statusCode": 500, "message": ""}},
                "Failed to change lock state",
                500,
            ),
            (
                {"result": None, "error": None},
                "Failed to change lock state",
                None,
            ),
            (
                {},
                "Failed to change lock state",
                None,
            ),
            (
                None,
                "Failed to change lock state",
                None,
            ),
        ],
    )
    def test_toggle_ble_missing_result_raises_and_preserves_state(
        self,
        mock_auth: Mock,
        ble_lock_json: dict[str, Any],
        response_payload: Any,
        want_message: str,
        want_status_code: int | None,
    ) -> None:
        lock = Lock.from_json(mock_auth, ble_lock_json)
        assert lock.is_locked is True
        assert lock.is_jammed is False
        assert lock.battery_level == 66
        assert lock.alarm_mode == AlarmMode.DISABLED

        mock_auth.request.return_value = Mock(json=Mock(return_value=response_payload))
        with pytest.raises(UnknownError, match=want_message) as exc_info:
            lock.unlock()

        assert exc_info.value.status_code == want_status_code
        assert lock.is_locked is True
        assert lock.is_jammed is False
        assert lock.battery_level == 66
        assert lock.alarm_mode == AlarmMode.DISABLED

    def test_logs(
        self,
        mock_auth: Mock,
        wifi_lock: Lock,
        log_json: dict[str, Any],
        lock_log: LockLog,
    ):
        with pytest.raises(NotAuthenticatedError):
            Lock().logs()

        mock_auth.request.return_value = Mock(json=Mock(return_value=[log_json]))
        assert wifi_lock.logs(limit=10, sort_desc=True) == [lock_log]
        mock_auth.request.assert_called_once_with(
            "get", "devices/__wifi_uuid__/logs", params={"limit": 10, "sort": "desc"}
        )

        mock_auth.reset_mock()
        mock_auth.request.return_value = Mock(json=Mock(return_value=[log_json]))
        assert wifi_lock.logs() == [lock_log]
        mock_auth.request.assert_called_once_with(
            "get", "devices/__wifi_uuid__/logs", params={}
        )

    def test_refresh_access_codes(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
        notification: Notification,
    ) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().refresh_access_codes()
        lock = Lock.from_json(mock_auth, lock_json)

        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[notification_json])),
            Mock(json=Mock(return_value=[access_code_json])),
        ]
        lock.refresh_access_codes()

        mock_auth.request.assert_has_calls(
            [
                call("get", "notifications", params={"deviceId": lock.device_id}),
                call(
                    "get",
                    "devices/__wifi_uuid__/storage/accesscode",
                    params={"limit": 100},
                ),
            ]
        )
        notification.device_type = lock.device_type
        want_code = AccessCode.from_json(
            mock_auth, access_code_json, device=lock, notification=notification
        )
        assert lock.access_codes == {
            access_code_json["accesscodeId"]: want_code,
        }

    def test_get_access_codes(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        lock = Lock.from_json(mock_auth, lock_json)
        notification2_json = notification_json.copy()
        notification2_json.update(
            {
                "notificationId": "<user-id>_other-access-code",
                "filterValue": "Some other acces code",
            }
        )
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[notification_json, notification2_json])),
            Mock(json=Mock(return_value=[access_code_json])),
        ]
        [ac] = lock.get_access_codes()
        assert ac._notification is not None
        assert ac._notification.notification_id == f"<user-id>_{ac.access_code_id}"
        assert ac.notify_on_use

    @pytest.mark.parametrize(
        ("device_type", "max_user_codes", "expected_limit"),
        [
            ("be489wifi", 250, 250),
            ("be459wifi", 50, 50),
            ("be479", 20, 20),
            ("be489wifi", None, 100),
            ("be489wifi", 0, 100),
            ("be489wifi", -1, 100),
            ("be489wifi2", None, 100),
            ("be499wifi", None, 100),
            ("fe789wifi", None, 100),
            ("be459wifi", None, 250),
            ("be889wifi", None, 250),
            ("gselentwifi", None, 250),
            ("gselsecwifi", None, 250),
            ("sselentwifi", None, 250),
            ("sselsecwifi", None, 250),
            ("be479", None, 30),
            ("be479", 0, 30),
            ("unknownwifi", None, 30),
            ("", None, 30),
        ],
    )
    def test_get_access_codes_limit(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        access_code_json: dict[str, Any],
        device_type: str,
        max_user_codes: int | None,
        expected_limit: int,
    ) -> None:
        lock_data = deepcopy(lock_json)
        lock_data["devicetypeId"] = device_type
        if max_user_codes is not None:
            lock_data["attributes"]["maxUserCodes"] = max_user_codes
        lock = Lock.from_json(mock_auth, lock_data)

        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[])),
            Mock(json=Mock(return_value=[access_code_json])),
        ]
        lock.get_access_codes()

        mock_auth.request.assert_has_calls(
            [
                call("get", "notifications", params={"deviceId": lock.device_id}),
                call(
                    "get",
                    "devices/__wifi_uuid__/storage/accesscode",
                    params={"limit": expected_limit},
                ),
            ]
        )

    def test_add_access_code(
        self,
        mock_auth: Mock,
        wifi_lock: Lock,
        notification_json: dict[str, Any],
    ) -> None:
        code = AccessCode(name="New Code", code="4321")
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value={"accesscodeId": "__new_access_code_uuid__"})),
            Mock(json=Mock(return_value=notification_json)),
        ]
        wifi_lock.add_access_code(code)
        assert code._auth == mock_auth
        assert code._device == wifi_lock
        assert code.access_code_id == "__new_access_code_uuid__"
        mock_auth.request.assert_any_call(
            "post",
            "devices/__wifi_uuid__/commands",
            json={
                "data": {
                    "friendlyName": "New Code",
                    "accessCode": 4321,
                    "accessCodeLength": 4,
                    "notificationEnabled": 0,
                    "disabled": 0,
                    "activationSecs": 0,
                    "expirationSecs": 4294967295,
                    "schedule1": {
                        "daysOfWeek": "7F",
                        "startHour": 0,
                        "startMinute": 0,
                        "endHour": 23,
                        "endMinute": 59,
                    },
                },
                "name": "addaccesscode",
            },
        )

    @pytest.mark.parametrize("name", ["", "   ", "\t\n", None])
    def test_set_name_rejects_blank(
        self, mock_auth: Mock, wifi_lock: Lock, name: Any
    ) -> None:
        with pytest.raises(ValueError, match="non-empty string"):
            wifi_lock.set_name(name)
        with pytest.raises(ValueError, match="non-empty string"):
            Lock().set_name(name)
        mock_auth.request.assert_not_called()

    def test_set_name_not_authenticated(self) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().set_name("Front Door")

    def test_set_name_full_response(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any], wifi_lock: Lock
    ) -> None:
        updated = deepcopy(wifi_lock_json)
        updated["name"] = "Front Door"
        mock_auth.request.return_value = Mock(json=Mock(return_value=updated))
        wifi_lock.set_name("  Front Door  ")
        mock_auth.request.assert_called_once_with(
            "put", "devices/__wifi_uuid__", json={"name": "Front Door"}
        )
        assert wifi_lock.name == "Front Door"

    def test_set_name_sparse_response_and_sense(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        ble_lock = Lock.from_json(mock_auth, ble_lock_json)
        mock_auth.request.return_value = Mock(json=Mock(side_effect=ValueError))
        ble_lock.set_name("Side Door")
        mock_auth.request.assert_called_once_with(
            "put", "devices/__ble_uuid__", json={"name": "Side Door"}
        )
        assert ble_lock.name == "Side Door"

    def test_set_beeper_not_authenticated(self) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().set_beeper(True)

    def test_set_beeper(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any], wifi_lock: Lock
    ) -> None:
        assert wifi_lock.beeper_enabled
        wifi_lock_json["attributes"]["beeperEnabled"] = 0
        mock_auth.request.return_value = Mock(json=Mock(return_value=wifi_lock_json))
        wifi_lock.set_beeper(False)
        mock_auth.request.assert_called_once_with(
            "put", "devices/__wifi_uuid__", json={"attributes": {"beeperEnabled": 0}}
        )
        assert not wifi_lock.beeper_enabled

    def test_set_lock_and_leave(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any], wifi_lock: Lock
    ) -> None:
        assert wifi_lock.lock_and_leave_enabled
        wifi_lock_json["attributes"]["lockAndLeaveEnabled"] = 0
        mock_auth.request.return_value = Mock(json=Mock(return_value=wifi_lock_json))
        wifi_lock.set_lock_and_leave(False)
        mock_auth.request.assert_called_once_with(
            "put",
            "devices/__wifi_uuid__",
            json={"attributes": {"lockAndLeaveEnabled": 0}},
        )
        assert not wifi_lock.lock_and_leave_enabled

    def test_auto_lock_times_constant(self) -> None:
        assert AUTO_LOCK_TIMES == (
            0,
            5,
            15,
            30,
            60,
            120,
            240,
            300,
            360,
            600,
            900,
            1800,
        )

    def test_set_auto_lock_time(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any], wifi_lock: Lock
    ) -> None:
        with pytest.raises(ValueError):
            wifi_lock.set_auto_lock_time(1)

        assert wifi_lock.auto_lock_time == 0
        wifi_lock_json["attributes"]["autoLockTime"] = 15
        mock_auth.request.return_value = Mock(json=Mock(return_value=wifi_lock_json))
        wifi_lock.set_auto_lock_time(15)
        mock_auth.request.assert_called_once_with(
            "put",
            "devices/__wifi_uuid__",
            json={"attributes": {"autoLockTime": 15}},
        )
        assert wifi_lock.auto_lock_time == 15

    @pytest.mark.parametrize(
        ("device_type", "valid_times", "invalid_times"),
        [
            (
                "be489wifi",
                (0, 15, 30, 60, 120, 240, 360, 600),
                (5, 300, 900, 1800),
            ),
            (
                "be489wifi2",
                (0, 15, 30, 60, 120, 240, 360, 600),
                (5, 300, 900, 1800),
            ),
            (
                "be459wifi",
                (0, 15, 30, 60, 120, 240, 360, 600),
                (5, 300, 900, 1800),
            ),
            (
                "gselentwifi",
                (0, 15, 30, 60, 120, 240, 360, 600),
                (5, 300, 900, 1800),
            ),
            (
                "gselsecwifi",
                (0, 15, 30, 60, 120, 240, 360, 600),
                (5, 300, 900, 1800),
            ),
            (
                "sselentwifi",
                (0, 15, 30, 60, 120, 240, 360, 600),
                (5, 300, 900, 1800),
            ),
            (
                "sselsecwifi",
                (0, 15, 30, 60, 120, 240, 360, 600),
                (5, 300, 900, 1800),
            ),
            (
                "be499wifi",
                (0, 15, 30, 60, 120, 240, 300),
                (5, 360, 600, 900, 1800),
            ),
            (
                "fe789wifi",
                (0, 5, 15, 30, 60, 120, 240, 360, 600),
                (300, 900, 1800),
            ),
            (
                "be479",
                (0, 15, 30, 60, 120, 240),
                (5, 300, 360, 600, 900, 1800),
            ),
            (
                "be889wifi",
                (0, 30, 60, 120, 300, 600, 900, 1800),
                (5, 15, 240, 360),
            ),
            (
                "unknownwifi",
                AUTO_LOCK_TIMES,
                (1, 10, 45),
            ),
            (
                "",
                AUTO_LOCK_TIMES,
                (1, 10, 45),
            ),
        ],
    )
    def test_set_auto_lock_time_per_model(
        self,
        mock_auth: Mock,
        wifi_lock_json: dict[str, Any],
        device_type: str,
        valid_times: tuple[int, ...],
        invalid_times: tuple[int, ...],
    ) -> None:
        lock_data = deepcopy(wifi_lock_json)
        lock_data["devicetypeId"] = device_type
        lock = Lock.from_json(mock_auth, lock_data)
        assert lock.auto_lock_times() == valid_times

        for delay in invalid_times:
            with pytest.raises(ValueError, match="auto_lock_time must be one of"):
                lock.set_auto_lock_time(delay)
        mock_auth.request.assert_not_called()

        for delay in valid_times:
            mock_auth.reset_mock()
            resp_data = deepcopy(lock_data)
            resp_data["attributes"]["autoLockTime"] = delay
            mock_auth.request.return_value = Mock(json=Mock(return_value=resp_data))
            lock.set_auto_lock_time(delay)
            mock_auth.request.assert_called_once_with(
                "put",
                "devices/__wifi_uuid__",
                json={"attributes": {"autoLockTime": delay}},
            )
            assert lock.auto_lock_time == delay


class TestKeypadDisabled:
    def test_true(self, wifi_lock: Lock) -> None:
        logs = [
            LockLog(
                created_at=datetime(2023, 1, 1, 0, 0, 0, tzinfo=UTC),
                message="Unlocked by keypad",
            ),
            LockLog(
                created_at=datetime(2023, 1, 1, 1, 0, 0, tzinfo=UTC),
                message="Keypad disabled invalid code",
                event_code=11,
            ),
        ]
        assert wifi_lock.keypad_disabled(logs) is True

    def test_true_unsorted(self, wifi_lock: Lock) -> None:
        logs = [
            LockLog(
                created_at=datetime(2023, 1, 1, 1, 0, 0, tzinfo=UTC),
                message="Keypad disabled invalid code",
                event_code=11,
            ),
            LockLog(
                created_at=datetime(2023, 1, 1, 0, 0, 0, tzinfo=UTC),
                message="Unlocked by keypad",
            ),
        ]
        assert wifi_lock.keypad_disabled(logs) is True

    def test_false(self, wifi_lock: Lock) -> None:
        logs = [
            LockLog(
                created_at=datetime(2023, 1, 1, 0, 0, 0, tzinfo=UTC),
                message="Keypad disabled invalid code",
                event_code=11,
            ),
            LockLog(
                created_at=datetime(2023, 1, 1, 1, 0, 0, tzinfo=UTC),
                message="Unlocked by keypad",
            ),
        ]
        assert wifi_lock.keypad_disabled(logs) is False

    def test_fetches_logs(self, wifi_lock: Mock) -> None:
        with patch.object(wifi_lock, "logs") as logs_mock:
            logs_mock.return_value = [
                LockLog(
                    created_at=datetime(2023, 1, 1, 0, 0, 0, tzinfo=UTC),
                    message="Unlocked by keypad",
                ),
                LockLog(
                    created_at=datetime(2023, 1, 1, 1, 0, 0, tzinfo=UTC),
                    message="Keypad disabled invalid code",
                    event_code=11,
                ),
            ]
            assert wifi_lock.keypad_disabled() is True
            wifi_lock.logs.assert_called_once_with()

    def test_fetches_logs_no_logs(self, wifi_lock: Lock) -> None:
        with patch.object(wifi_lock, "logs") as logs_mock:
            logs_mock.return_value = []
            assert wifi_lock.keypad_disabled() is False
            logs_mock.assert_called_once_with()


class TestChangedBy:
    def test_thumbturn(self, wifi_lock: Lock) -> None:
        assert wifi_lock.lock_state_metadata is not None
        wifi_lock.lock_state_metadata.action_type = "thumbTurn"
        assert wifi_lock.last_changed_by() == "thumbturn"

    def test_one_touch_locking(self, wifi_lock: Lock) -> None:
        assert wifi_lock.lock_state_metadata is not None
        wifi_lock.lock_state_metadata.action_type = "1touchLocking"
        assert wifi_lock.last_changed_by() == "1-touch locking"

    def test_nfc_device(self, wifi_lock: Lock) -> None:
        assert wifi_lock.lock_state_metadata is not None
        wifi_lock.lock_state_metadata.action_type = "AppleHomeNFC"
        wifi_lock.lock_state_metadata.uuid = "user-uuid"
        assert wifi_lock.last_changed_by() == "apple nfc device - asdf"

    def test_nfc_device_no_uuid(self, wifi_lock: Lock) -> None:
        assert wifi_lock.lock_state_metadata is not None
        wifi_lock.lock_state_metadata.action_type = "AppleHomeNFC"
        wifi_lock.lock_state_metadata.uuid = None
        assert wifi_lock.last_changed_by() == "apple nfc device"

    def test_keypad(self, wifi_lock: Lock) -> None:
        assert wifi_lock.lock_state_metadata is not None
        wifi_lock.lock_state_metadata.action_type = "accesscode"
        wifi_lock.lock_state_metadata.name = "secret code"
        assert wifi_lock.last_changed_by() == "keypad - secret code"

    def test_mobile_device(self, wifi_lock: Lock) -> None:
        assert wifi_lock.lock_state_metadata is not None
        wifi_lock.lock_state_metadata.action_type = "virtualKey"
        wifi_lock.lock_state_metadata.uuid = "user-uuid"
        assert wifi_lock.last_changed_by() == "mobile device - asdf"

        wifi_lock.lock_state_metadata.uuid = "unknown"
        assert wifi_lock.last_changed_by() == "mobile device"

        wifi_lock.lock_state_metadata.uuid = None
        assert wifi_lock.last_changed_by() == "mobile device"

    def test_unknown(self, wifi_lock: Lock) -> None:
        assert wifi_lock.last_changed_by() == "unknown"

    def test_deep_query(self, wifi_lock: Lock) -> None:
        assert wifi_lock.lock_state_metadata is not None
        wifi_lock.lock_state_metadata.action_type = "deepQuery"
        assert wifi_lock.last_changed_by() is None

    def test_deep_query_only_metadata_from_json(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        initial = deepcopy(lock_json)
        initial["attributes"]["lockStateMetadata"] = {
            "UUID": None,
            "actionType": "deepQuery",
            "clientId": None,
            "name": None,
        }
        lock = Lock.from_json(mock_auth, initial)
        assert lock.lock_state_metadata is not None
        assert lock.lock_state_metadata.action_type == "deepQuery"
        assert lock.last_changed_by() is None

    def test_refresh_preserves_metadata_on_deep_query(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        initial = deepcopy(lock_json)
        initial["attributes"]["lockStateMetadata"] = {
            "UUID": None,
            "actionType": "thumbTurn",
            "clientId": None,
            "name": None,
        }
        lock = Lock.from_json(mock_auth, initial)
        assert lock.last_changed_by() == "thumbturn"

        polled = deepcopy(lock_json)
        polled["attributes"]["lockStateMetadata"] = {
            "UUID": None,
            "actionType": "deepQuery",
            "clientId": None,
            "name": None,
        }
        mock_auth.request.return_value = Mock(json=Mock(return_value=polled))
        lock.refresh()
        assert lock.lock_state_metadata is not None
        assert lock.lock_state_metadata.action_type == "thumbTurn"
        assert lock.last_changed_by() == "thumbturn"

        next_action = deepcopy(lock_json)
        next_action["attributes"]["lockStateMetadata"] = {
            "UUID": None,
            "actionType": "1touchLocking",
            "clientId": None,
            "name": None,
        }
        mock_auth.request.return_value = Mock(json=Mock(return_value=next_action))
        lock.refresh()
        assert lock.lock_state_metadata is not None
        assert lock.lock_state_metadata.action_type == "1touchLocking"
        assert lock.last_changed_by() == "1-touch locking"

    def test_refresh_with_deep_query_when_no_prior_metadata(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        initial = deepcopy(lock_json)
        initial["attributes"].pop("lockStateMetadata", None)
        lock = Lock.from_json(mock_auth, initial)
        assert lock.lock_state_metadata is None
        assert lock.last_changed_by() is None

        polled = deepcopy(lock_json)
        polled["attributes"]["lockStateMetadata"] = {
            "UUID": None,
            "actionType": "deepQuery",
            "clientId": None,
            "name": None,
        }
        mock_auth.request.return_value = Mock(json=Mock(return_value=polled))
        lock.refresh()
        assert lock.lock_state_metadata is not None
        assert lock.lock_state_metadata.action_type == "deepQuery"
        assert lock.last_changed_by() is None

    def test_no_metadata(self, wifi_lock: Lock) -> None:
        wifi_lock.lock_state_metadata = None
        assert wifi_lock.last_changed_by() is None


class TestLockSchedule:
    def test_defaults_and_to_json(self) -> None:
        sched = LockSchedule()
        assert sched.days_of_week == DaysOfWeek()
        assert sched.start_hour == 22
        assert sched.start_minute == 0
        assert sched.enabled is True
        assert sched.to_json(1) == {
            "scheduleNum": 1,
            "startHour": 22,
            "startMinute": 0,
            "daysOfWeek": "7F",
            "disabled": 0,
        }

    def test_to_json_zero_pads_single_digit_hex_days(self) -> None:
        sat_only = LockSchedule(
            days_of_week=DaysOfWeek(
                sun=False,
                mon=False,
                tue=False,
                wed=False,
                thu=False,
                fri=False,
                sat=True,
            ),
            start_hour=0,
            start_minute=5,
        )
        assert sat_only.to_json(1) == {
            "scheduleNum": 1,
            "startHour": 0,
            "startMinute": 5,
            "daysOfWeek": "01",
            "disabled": 0,
        }
        disabled_empty = LockSchedule(
            days_of_week=DaysOfWeek(*(False,) * 7),
            start_hour=23,
            start_minute=59,
            enabled=False,
        )
        assert disabled_empty.to_json(2) == {
            "scheduleNum": 2,
            "startHour": 23,
            "startMinute": 59,
            "daysOfWeek": "00",
            "disabled": 1,
        }

    @pytest.mark.parametrize("bad_hour", [-1, 24, True, False, 1.5, "22"])
    def test_rejects_invalid_start_hour(self, bad_hour: Any) -> None:
        with pytest.raises(ValueError, match="start_hour"):
            LockSchedule(start_hour=bad_hour)

    @pytest.mark.parametrize("bad_minute", [-1, 60, True, False, 0.5, "0"])
    def test_rejects_invalid_start_minute(self, bad_minute: Any) -> None:
        with pytest.raises(ValueError, match="start_minute"):
            LockSchedule(start_minute=bad_minute)

    def test_rejects_invalid_days_of_week_type(self) -> None:
        with pytest.raises(TypeError, match="days_of_week"):
            LockSchedule(days_of_week="7F")  # type: ignore[arg-type]

    @pytest.mark.parametrize("bad_day", [5, 1, 0, "x", None])
    def test_rejects_non_bool_days_of_week_fields(self, bad_day: Any) -> None:
        with pytest.raises(TypeError, match="All days_of_week fields must be bool"):
            LockSchedule(days_of_week=DaysOfWeek(sun=bad_day))
        sched = LockSchedule()
        sched.days_of_week.sun = bad_day
        with pytest.raises(TypeError, match="All days_of_week fields must be bool"):
            sched.to_json(1)

    def test_rejects_invalid_enabled_type(self) -> None:
        with pytest.raises(TypeError, match="enabled"):
            LockSchedule(enabled=1)  # type: ignore[arg-type]

    def test_rejects_enabled_with_no_days(self) -> None:
        with pytest.raises(ValueError, match="at least one day"):
            LockSchedule(days_of_week=DaysOfWeek(*(False,) * 7), enabled=True)

    def test_to_json_revalidates_after_mutation(self) -> None:
        sched = LockSchedule()
        sched.start_hour = 99
        with pytest.raises(ValueError, match="start_hour"):
            sched.to_json(1)

    @pytest.mark.parametrize("bad_num", [0, -1, True, "1"])
    def test_to_json_rejects_invalid_schedule_num(self, bad_num: Any) -> None:
        sched = LockSchedule()
        with pytest.raises(ValueError, match="schedule_num"):
            sched.to_json(bad_num)

    def test_from_json(self) -> None:
        sched = LockSchedule.from_json(
            {
                "scheduleNum": 1,
                "startHour": 21,
                "startMinute": 30,
                "daysOfWeek": "3E",
                "disabled": 0,
            }
        )
        assert sched == LockSchedule(
            days_of_week=DaysOfWeek.from_str("3E"),
            start_hour=21,
            start_minute=30,
            enabled=True,
        )

    def test_from_json_disabled_or_empty_days(self) -> None:
        # disabled=1 -> disabled
        assert (
            LockSchedule.from_json(
                {
                    "scheduleNum": 1,
                    "startHour": 22,
                    "startMinute": 0,
                    "daysOfWeek": "7F",
                    "disabled": 1,
                }
            ).enabled
            is False
        )
        # disabled=False (bool, not int) -> not treated as 0
        assert (
            LockSchedule.from_json(
                {
                    "scheduleNum": 1,
                    "startHour": 22,
                    "startMinute": 0,
                    "daysOfWeek": "7F",
                    "disabled": False,
                }
            ).enabled
            is False
        )
        # disabled=0 but daysOfWeek="00" -> treated as disabled, does not crash
        assert (
            LockSchedule.from_json(
                {
                    "scheduleNum": 1,
                    "startHour": 22,
                    "startMinute": 0,
                    "daysOfWeek": "00",
                    "disabled": 0,
                }
            ).enabled
            is False
        )
        # Explicit None for startHour/startMinute/daysOfWeek uses defaults
        assert LockSchedule.from_json(
            {
                "scheduleNum": 1,
                "startHour": None,
                "startMinute": None,
                "daysOfWeek": None,
                "disabled": 1,
            }
        ) == LockSchedule(
            days_of_week=DaysOfWeek(*(False,) * 7),
            start_hour=22,
            start_minute=0,
            enabled=False,
        )


class TestScheduledLocking:
    def test_from_json_schedules_and_max_schedules(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        lock_json["attributes"]["maxSchedule"] = "2"
        lock_json["attributes"]["scheduleParams"] = [
            # Intentionally out of order to verify sorting by scheduleNum.
            {
                "scheduleNum": 2,
                "startHour": 23,
                "startMinute": 30,
                "daysOfWeek": "41",
                "disabled": 1,
            },
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "3E",
                "disabled": 0,
            },
        ]
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.max_schedules == 2
        assert lock.schedules == [
            LockSchedule(
                days_of_week=DaysOfWeek.from_str("3E"),
                start_hour=22,
                start_minute=0,
                enabled=True,
            ),
            LockSchedule(
                days_of_week=DaysOfWeek.from_str("41"),
                start_hour=23,
                start_minute=30,
                enabled=False,
            ),
        ]

    def test_from_json_filters_empty_disabled_placeholders(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        lock_json["attributes"]["scheduleParams"] = [
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "7F",
                "disabled": 0,
            },
            {
                "scheduleNum": 2,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "00",
                "disabled": 1,
            },
        ]
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.schedules == [
            LockSchedule(
                days_of_week=DaysOfWeek(),
                start_hour=22,
                start_minute=0,
                enabled=True,
            )
        ]

    @pytest.mark.parametrize(
        ("raw_max", "want"),
        [
            ("2", 2),
            (" 3 ", 3),
            (2, 2),
            ("0", None),
            (0, None),
            ("-1", None),
            (-1, None),
            ("", None),
            ("abc", None),
            (None, None),
            (True, None),
        ],
    )
    def test_from_json_max_schedules_parsing(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        raw_max: Any,
        want: int | None,
    ) -> None:
        lock_json["attributes"]["maxSchedule"] = raw_max
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.max_schedules == want

    @pytest.mark.parametrize("raw_params", [None, [], "invalid"])
    def test_from_json_empty_or_invalid_schedule_params(
        self, mock_auth: Mock, lock_json: dict[str, Any], raw_params: Any
    ) -> None:
        lock_json["attributes"]["scheduleParams"] = raw_params
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.schedules == []

    @pytest.mark.parametrize(
        "bad_entry",
        [
            {
                "scheduleNum": 1,
                "startHour": "22",
                "startMinute": 0,
                "daysOfWeek": "7F",
                "disabled": 0,
            },
            {
                "scheduleNum": 1,
                "startHour": 22.0,
                "startMinute": 0,
                "daysOfWeek": "7F",
                "disabled": 0,
            },
            {
                "scheduleNum": 1,
                "startHour": 255,
                "startMinute": 0,
                "daysOfWeek": "00",
                "disabled": 1,
            },
            {
                "scheduleNum": 1,
                "startHour": -1,
                "startMinute": -1,
                "daysOfWeek": "00",
                "disabled": 1,
            },
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "ZZ",
                "disabled": 0,
            },
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": 127,
                "disabled": 0,
            },
            "not-a-dict",
        ],
    )
    def test_from_json_skips_malformed_schedule_entries(
        self, mock_auth: Mock, lock_json: dict[str, Any], bad_entry: Any
    ) -> None:
        valid_entry = {
            "scheduleNum": 2,
            "startHour": 21,
            "startMinute": 30,
            "daysOfWeek": "7F",
            "disabled": 0,
        }
        lock_json["attributes"]["scheduleParams"] = [bad_entry, valid_entry]
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.schedules == [LockSchedule(start_hour=21, start_minute=30)]

    def test_from_json_schedule_params_without_schedule_num(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        lock_json["attributes"]["scheduleParams"] = [
            {"startHour": 21, "startMinute": 0, "daysOfWeek": "7F", "disabled": 0},
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "3E",
                "disabled": 0,
            },
        ]
        lock = Lock.from_json(mock_auth, lock_json)
        assert [s.start_hour for s in lock.schedules] == [22, 21]

    @pytest.mark.parametrize(
        ("device_type", "firmware", "feature_flag", "want"),
        [
            ("be489wifi", "10.00.00264232", 1, True),
            ("be489wifi", None, 1, True),
            ("be489wifi", "10.00.00264232", 0, False),
            ("be499wifi", "4.18.0", 1, True),
            ("be499wifi2", "04.00.01", 1, True),
            ("be499ble", "10.0.0", 1, True),
            ("be499wifi", "3.99.99", 1, False),
            ("be499wifi", None, 1, False),
            ("be499wifi", "unknown", 1, False),
            ("be499wifi", "4.18.0", 0, False),
        ],
    )
    def test_supports_scheduled_locking(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        device_type: str,
        firmware: str | None,
        feature_flag: int,
        want: bool,
    ) -> None:
        lock_json["devicetypeId"] = device_type
        if firmware is None:
            lock_json["attributes"].pop("mainFirmwareVersion", None)
        else:
            lock_json["attributes"]["mainFirmwareVersion"] = firmware
        lock_json["attributes"]["supportedFeatures"] = {
            "scheduledLocking": feature_flag
        }
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.supports_scheduled_locking is want

    def test_diagnostics_includes_schedule_params(
        self, mock_auth: Mock, lock_json: dict[str, Any]
    ) -> None:
        params = [
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "7F",
                "disabled": 0,
            }
        ]
        lock_json["attributes"]["scheduleParams"] = params
        lock_json["attributes"]["maxSchedule"] = "2"
        diag = Lock.from_json(mock_auth, lock_json).get_diagnostics()
        assert diag["attributes"]["scheduleParams"] == params
        assert diag["attributes"]["maxSchedule"] == "2"

    def test_set_schedules_single(
        self, mock_auth: Mock, wifi_lock: Lock, lock_json: dict[str, Any]
    ) -> None:
        sched = LockSchedule(
            days_of_week=DaysOfWeek(sun=False, sat=False),
            start_hour=22,
            start_minute=30,
        )
        updated = deepcopy(lock_json)
        updated["attributes"]["scheduleParams"] = [
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 30,
                "daysOfWeek": "3E",
                "disabled": 0,
            },
            {
                "scheduleNum": 2,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "00",
                "disabled": 1,
            },
        ]
        mock_auth.request.return_value = Mock(json=Mock(return_value=updated))
        wifi_lock.set_schedules([sched])
        mock_auth.request.assert_called_once_with(
            "put",
            "devices/__wifi_uuid__",
            json={
                "attributes": {
                    "scheduleLock": {
                        "maxSchedules": 2,
                        "scheduleParams": [
                            {
                                "scheduleNum": 1,
                                "startHour": 22,
                                "startMinute": 30,
                                "daysOfWeek": "3E",
                                "disabled": 0,
                            },
                            {
                                "scheduleNum": 2,
                                "startHour": 22,
                                "startMinute": 0,
                                "daysOfWeek": "00",
                                "disabled": 1,
                            },
                        ],
                    }
                }
            },
        )
        assert wifi_lock.schedules == [sched]

    def test_set_schedules_empty_disables_all(
        self, mock_auth: Mock, wifi_lock: Lock, lock_json: dict[str, Any]
    ) -> None:
        updated = deepcopy(lock_json)
        updated["attributes"]["scheduleParams"] = [
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "00",
                "disabled": 1,
            },
            {
                "scheduleNum": 2,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "00",
                "disabled": 1,
            },
        ]
        mock_auth.request.return_value = Mock(json=Mock(return_value=updated))
        wifi_lock.set_schedules([])
        mock_auth.request.assert_called_once_with(
            "put",
            "devices/__wifi_uuid__",
            json={
                "attributes": {
                    "scheduleLock": {
                        "maxSchedules": 2,
                        "scheduleParams": [
                            {
                                "scheduleNum": 1,
                                "startHour": 22,
                                "startMinute": 0,
                                "daysOfWeek": "00",
                                "disabled": 1,
                            },
                            {
                                "scheduleNum": 2,
                                "startHour": 22,
                                "startMinute": 0,
                                "daysOfWeek": "00",
                                "disabled": 1,
                            },
                        ],
                    }
                }
            },
        )
        assert wifi_lock.schedules == []

    def test_set_schedules_places_enabled_before_disabled(
        self, mock_auth: Mock, wifi_lock: Lock, lock_json: dict[str, Any]
    ) -> None:
        disabled = LockSchedule(start_hour=21, enabled=False)
        enabled = LockSchedule(start_hour=22, enabled=True)
        mock_auth.request.return_value = Mock(json=Mock(return_value=lock_json))
        wifi_lock.set_schedules([disabled, enabled])
        sent = mock_auth.request.call_args.kwargs["json"]["attributes"]["scheduleLock"]
        assert sent["scheduleParams"] == [
            {
                "scheduleNum": 1,
                "startHour": 22,
                "startMinute": 0,
                "daysOfWeek": "7F",
                "disabled": 0,
            },
            {
                "scheduleNum": 2,
                "startHour": 21,
                "startMinute": 0,
                "daysOfWeek": "7F",
                "disabled": 1,
            },
        ]

    def test_set_schedules_validation_errors(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        s1 = LockSchedule(start_hour=22, start_minute=0)
        s2 = LockSchedule(start_hour=23, start_minute=0)
        s3 = LockSchedule(start_hour=20, start_minute=0)

        with pytest.raises(ValueError, match="At most 2 schedules"):
            wifi_lock.set_schedules([s1, s2, s3])

        with pytest.raises(ValueError, match="Duplicate enabled lock schedules"):
            wifi_lock.set_schedules([s1, LockSchedule(start_hour=22, start_minute=0)])

        with pytest.raises(TypeError, match="Expected LockSchedule"):
            wifi_lock.set_schedules(["not-a-schedule"])  # type: ignore[list-item]

        for bad_seq in ("", b"", bytearray()):
            with pytest.raises(TypeError, match="sequence of LockSchedule"):
                wifi_lock.set_schedules(bad_seq)  # type: ignore[arg-type]

        mock_auth.request.assert_not_called()

    def test_set_schedules_max_schedules_wire_limit(
        self, mock_auth: Mock, wifi_lock: Lock, lock_json: dict[str, Any]
    ) -> None:
        s1 = LockSchedule(start_hour=22, start_minute=0)
        s2 = LockSchedule(start_hour=23, start_minute=0)
        s3 = LockSchedule(start_hour=20, start_minute=0)
        mock_auth.request.return_value = Mock(json=Mock(return_value=lock_json))

        # max_schedules=1 enforces at most 1 entry, still sends 2 wire slots.
        wifi_lock.max_schedules = 1
        with pytest.raises(ValueError, match="At most 1 schedules"):
            wifi_lock.set_schedules([s1, s2])
        wifi_lock.set_schedules([s1])
        sent = mock_auth.request.call_args.kwargs["json"]["attributes"]["scheduleLock"]
        assert sent["maxSchedules"] == 2
        assert len(sent["scheduleParams"]) == 2

        # max_schedules=4 still caps at 2 wire slots (matching the app).
        wifi_lock.max_schedules = 4
        with pytest.raises(ValueError, match="At most 2 schedules"):
            wifi_lock.set_schedules([s1, s2, s3])

        # bool max_schedules is ignored (not treated as int 1 / emitted as True).
        wifi_lock.max_schedules = True
        wifi_lock.set_schedules([s1, s2])
        sent = mock_auth.request.call_args.kwargs["json"]["attributes"]["scheduleLock"]
        assert type(sent["maxSchedules"]) is int
        assert sent["maxSchedules"] == 2

    def test_set_schedules_unauthenticated(self) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().set_schedules([])

    @pytest.mark.parametrize(
        ("device_type", "expected"),
        [
            ("gselent", True),
            ("gselentble", True),
            ("gselentwifi", True),
            ("gselsec", True),
            ("gselsecble", True),
            ("gselsecwifi", True),
            ("sselent", True),
            ("sselentble", True),
            ("sselentwifi", True),
            ("sselsec", True),
            ("sselsecble", True),
            ("sselsecwifi", True),
            ("be489wifi", False),
            ("be499wifi", False),
            ("fe789wifi", False),
            ("be459wifi", False),
            ("be889wifi", False),
            ("be479", False),
            ("br400", False),
            ("", False),
        ],
    )
    def test_supports_credentials(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        device_type: str,
        expected: bool,
    ) -> None:
        lock_json["devicetypeId"] = device_type
        lock = Lock.from_json(mock_auth, lock_json)
        assert lock.supports_credentials is expected

    def test_get_and_refresh_credentials(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        credential_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().get_credentials()

        lock_json["devicetypeId"] = "gselentwifi"
        lock = Lock.from_json(mock_auth, lock_json)
        fob_id = credential_json["fobId"]
        fob_notif = deepcopy(notification_json)
        fob_notif["notificationId"] = f"<user-id>_{fob_id}"
        other_notif = deepcopy(notification_json)
        other_notif["notificationId"] = f"<other-user>_{fob_id}"
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[fob_notif, other_notif])),
            Mock(json=Mock(return_value=[credential_json, {"friendlyName": "No ID"}])),
        ]
        lock.refresh_credentials()
        assert lock.credentials is not None
        assert list(lock.credentials.keys()) == [fob_id]
        cred = lock.credentials[fob_id]
        assert cred.name == "Front Fob"
        assert cred.notify_on_use is True
        assert cred._notification is not None
        assert cred._notification.notification_id == f"<user-id>_{fob_id}"
        mock_auth.request.assert_has_calls(
            [
                call("get", "notifications", params={"deviceId": "__wifi_uuid__"}),
                call(
                    "get",
                    "devices/__wifi_uuid__/storage/fob/",
                    params={"limit": 250},
                ),
            ]
        )

    def test_refresh_preserves_and_reloads_credentials(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        credential_json: dict[str, Any],
    ) -> None:
        # Non-Selene lock skips fetching credentials even when include_credentials=True.
        encode_lock = Lock.from_json(mock_auth, lock_json)
        mock_auth.request.side_effect = [Mock(json=Mock(return_value=lock_json))]
        encode_lock.refresh(include_credentials=True)
        assert encode_lock.credentials is None
        mock_auth.request.assert_called_once_with("get", "devices/__wifi_uuid__")

        # Selene lock refreshes and preserves credentials.
        selene_json = dict(lock_json, devicetypeId="gselentwifi")
        lock = Lock.from_json(mock_auth, selene_json)
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[])),
            Mock(json=Mock(return_value=[credential_json])),
        ]
        lock.refresh_credentials()
        assert lock.credentials is not None
        saved_creds = lock.credentials

        # refresh(include_credentials=False) preserves existing credentials.
        mock_auth.request.side_effect = [Mock(json=Mock(return_value=selene_json))]
        lock.refresh()
        assert lock.credentials == saved_creds

        # refresh(include_credentials=True) fetches credentials again.
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=selene_json)),
            Mock(json=Mock(return_value=[])),
            Mock(json=Mock(return_value=[credential_json])),
        ]
        lock.refresh(include_credentials=True)
        assert lock.credentials is not None
        assert credential_json["fobId"] in lock.credentials

    def test_delete_all_credentials(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        credential_json: dict[str, Any],
    ) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().delete_all_credentials()

        lock = Lock.from_json(mock_auth, lock_json)
        mock_auth.request.return_value = Mock()
        # Works when credentials has not been fetched yet.
        lock.delete_all_credentials()
        assert lock.credentials is None
        mock_auth.request.assert_called_once_with(
            "post",
            "devices/__wifi_uuid__/commands",
            json={"data": {"fobId": ""}, "name": "deleteallfobs"},
        )

        # Clears cached credentials dict when populated.
        mock_auth.request.reset_mock()
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[])),
            Mock(json=Mock(return_value=[credential_json])),
            Mock(),
        ]
        lock.refresh_credentials()
        assert lock.credentials
        lock.delete_all_credentials()
        assert lock.credentials == {}

    def test_delete_all_access_codes(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        ble_lock_json: dict[str, Any],
        access_code_json: dict[str, Any],
    ) -> None:
        ble_lock = Lock.from_json(mock_auth, ble_lock_json)
        with pytest.raises(ValueError, match="WiFi locks"):
            ble_lock.delete_all_access_codes()
        with pytest.raises(ValueError, match="WiFi locks"):
            Lock().delete_all_access_codes()
        mock_auth.request.assert_not_called()

        with pytest.raises(NotAuthenticatedError):
            Lock(device_type="be489wifi").delete_all_access_codes()

        lock = Lock.from_json(mock_auth, lock_json)
        mock_auth.request.return_value = Mock(json=Mock(side_effect=ValueError))
        # Works when access_codes has not been fetched yet and body is empty.
        lock.delete_all_access_codes()
        assert lock.access_codes is None
        mock_auth.request.assert_called_once_with(
            "post",
            "devices/__wifi_uuid__/commands",
            json={
                "data": {"deviceId": "__wifi_uuid__"},
                "name": "deleteallaccesscodes",
            },
        )

        # Clears cached access_codes dict when populated.
        mock_auth.request.reset_mock()
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[])),
            Mock(json=Mock(return_value=[access_code_json])),
            Mock(json=Mock(return_value={})),
        ]
        lock.refresh_access_codes()
        assert lock.access_codes
        lock.delete_all_access_codes()
        assert lock.access_codes == {}

        # Command error in HTTP 200 body raises UnknownError and preserves cache.
        mock_auth.request.reset_mock()
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[])),
            Mock(json=Mock(return_value=[access_code_json])),
            Mock(
                json=Mock(
                    return_value={
                        "error": {"statusCode": 500, "message": "Device offline"}
                    }
                )
            ),
        ]
        lock.refresh_access_codes()
        assert lock.access_codes
        with pytest.raises(UnknownError, match="Device offline") as exc_info:
            lock.delete_all_access_codes()
        assert exc_info.value.status_code == 500
        assert lock.access_codes != {}

    def test_find_credential_and_credential_for_log(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        credential_json: dict[str, Any],
    ) -> None:
        lock = Lock.from_json(mock_auth, lock_json)
        log = LockLog(
            created_at=datetime(2023, 3, 1, 17, 26, 47, tzinfo=UTC),
            message="Unlocked by key fob",
            event_code=75,
            fob_id="A1B2C3D4E5F67890ABCDEF1234567890",
        )
        assert lock.find_credential(credential_json["fobId"]) is None
        assert lock.credential_for_log(log) is None

        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[])),
            Mock(json=Mock(return_value=[credential_json])),
        ]
        lock.refresh_credentials()
        found = lock.find_credential("A1B2C3D4E5F67890ABCDEF1234567890")
        assert found is not None
        assert found.name == "Front Fob"
        assert lock.credential_for_log(log) is found

    def test_credential_save_and_delete_update_lock_cache(
        self,
        mock_auth: Mock,
        lock_json: dict[str, Any],
        credential_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        selene_json = dict(lock_json, devicetypeId="gselentwifi")
        lock = Lock.from_json(mock_auth, selene_json)
        old_id = credential_json["fobId"]
        new_id = "new-fob-id"

        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=[])),
            Mock(json=Mock(return_value=[credential_json])),
        ]
        lock.refresh_credentials()
        assert lock.credentials is not None
        cred = lock.credentials[old_id]

        # save() with changed fobId re-keys lock.credentials.
        notif_resp = dict(notification_json, notificationId=f"<user-id>_{new_id}")
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value={"fobId": new_id})),
            Mock(json=Mock(return_value=notif_resp)),
        ]
        cred.save()
        assert old_id not in lock.credentials
        assert lock.credentials[new_id] is cred

        # save() with unchanged fobId keeps the cache entry.
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value={"fobId": new_id})),
            Mock(json=Mock(return_value=notif_resp)),
        ]
        cred.save()
        assert lock.credentials[new_id] is cred

        # delete() removes the credential from lock.credentials.
        mock_auth.request.side_effect = [Mock(), Mock()]
        cred.delete()
        assert new_id not in lock.credentials
        assert lock.credentials == {}


class TestMaintenance:
    def test_clear_logs_wifi(self, mock_auth: Mock, wifi_lock: Lock) -> None:
        wifi_lock.clear_logs()
        mock_auth.request.assert_called_once_with(
            "delete", "devices/__wifi_uuid__/logs"
        )

    def test_clear_logs_sense(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        ble_lock = Lock.from_json(mock_auth, ble_lock_json)
        ble_lock.clear_logs()
        mock_auth.request.assert_called_once_with(
            "post",
            "devices/__ble_uuid__/commands",
            json={
                "name": "clearhistory",
                "data": {
                    "CAT": "abcdef",
                    "deviceId": "__ble_uuid__",
                    "userId": "<user-id>",
                },
            },
        )

    def test_clear_logs_unauthenticated(self) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().clear_logs()

    def test_update_datetime_sense(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        ble_lock = Lock.from_json(mock_auth, ble_lock_json)
        ble_lock.update_datetime()
        mock_auth.request.assert_called_once_with(
            "post",
            "devices/__ble_uuid__/commands",
            json={
                "name": "updatelockdatetime",
                "data": {
                    "CAT": "abcdef",
                    "deviceId": "__ble_uuid__",
                    "userId": "<user-id>",
                },
            },
        )

    def test_update_datetime_wifi_raises(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        with pytest.raises(ValueError, match="bridged"):
            wifi_lock.update_datetime()
        mock_auth.request.assert_not_called()

    def test_update_datetime_unauthenticated(self) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock(device_type="be479").update_datetime()

    def test_ping_reachable(self, mock_auth: Mock, wifi_lock: Lock) -> None:
        assert wifi_lock.ping() is True
        mock_auth.request.assert_called_once_with(
            "post",
            "devices/__wifi_uuid__/commands",
            json={"name": "pinglock", "data": {}},
        )

    def test_ping_timeout_returns_false(self, mock_auth: Mock, wifi_lock: Lock) -> None:
        mock_auth.request.side_effect = UnknownError("Gateway Timeout", status_code=504)
        assert wifi_lock.ping() is False

    @pytest.mark.parametrize("status_code", [401, 403, 500, None])
    def test_ping_propagates_non_504_unknown_error(
        self, mock_auth: Mock, wifi_lock: Lock, status_code: int | None
    ) -> None:
        mock_auth.request.side_effect = UnknownError("boom", status_code=status_code)
        with pytest.raises(UnknownError, match="boom"):
            wifi_lock.ping()

    def test_clear_logs_sense_command_error(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        ble_lock = Lock.from_json(mock_auth, ble_lock_json)
        mock_auth.request.return_value = Mock(
            json=Mock(
                return_value={
                    "result": None,
                    "error": {"statusCode": 500, "message": "Clear failed"},
                }
            )
        )
        with pytest.raises(UnknownError, match="Clear failed") as exc_info:
            ble_lock.clear_logs()
        assert exc_info.value.status_code == 500

    def test_update_datetime_sense_command_error(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        ble_lock = Lock.from_json(mock_auth, ble_lock_json)
        mock_auth.request.return_value = Mock(
            json=Mock(
                return_value={
                    "result": None,
                    "error": {"statusCode": 503, "message": "Bridge busy"},
                }
            )
        )
        with pytest.raises(UnknownError, match="Bridge busy") as exc_info:
            ble_lock.update_datetime()
        assert exc_info.value.status_code == 503

    def test_ping_command_error_504_returns_false(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        mock_auth.request.return_value = Mock(
            json=Mock(
                return_value={
                    "result": None,
                    "error": {"statusCode": 504, "message": "Timeout"},
                }
            )
        )
        assert wifi_lock.ping() is False

    def test_ping_command_error_non_504_raises(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        mock_auth.request.return_value = Mock(
            json=Mock(
                return_value={
                    "result": None,
                    "error": {"statusCode": 500, "message": "Ping failed"},
                }
            )
        )
        with pytest.raises(UnknownError, match="Ping failed") as exc_info:
            wifi_lock.ping()
        assert exc_info.value.status_code == 500

    @pytest.mark.parametrize(
        "payload",
        [
            {"result": None, "error": {"statusCode": 0, "message": ""}},
            {"result": {"ok": True}, "error": {"statusCode": 0, "message": "ignored"}},
        ],
    )
    def test_ping_ignores_benign_zero_status_error(
        self, mock_auth: Mock, wifi_lock: Lock, payload: dict[str, Any]
    ) -> None:
        mock_auth.request.return_value = Mock(json=Mock(return_value=payload))
        assert wifi_lock.ping() is True

    def test_delete_all_credentials_command_error(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        mock_auth.request.return_value = Mock(
            json=Mock(
                return_value={
                    "result": None,
                    "error": {"statusCode": 500, "message": "Delete all failed"},
                }
            )
        )
        with pytest.raises(UnknownError, match="Delete all failed") as exc_info:
            wifi_lock.delete_all_credentials()
        assert exc_info.value.status_code == 500

    def test_ping_propagates_not_authorized(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        mock_auth.request.side_effect = NotAuthorizedError("denied")
        with pytest.raises(NotAuthorizedError, match="denied"):
            wifi_lock.ping()

    def test_ping_unauthenticated(self) -> None:
        with pytest.raises(NotAuthenticatedError):
            Lock().ping()


class TestRelatedDevicesAndDualDoor:
    def test_public_exports(self) -> None:
        import pyschlage
        import pyschlage.aio

        assert "DualDoorConfig" in pyschlage.__all__
        assert "RelatedDevice" in pyschlage.__all__
        assert "DualDoorConfig" in pyschlage.aio.__all__
        assert "RelatedDevice" in pyschlage.aio.__all__
        assert pyschlage.DualDoorConfig is pyschlage.aio.DualDoorConfig
        assert pyschlage.RelatedDevice is pyschlage.aio.RelatedDevice

    def test_related_devices_from_ble_lock(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        from pyschlage.lock import RelatedDevice

        lock = Lock.from_json(mock_auth, ble_lock_json)
        assert lock.related_devices == [RelatedDevice(device_id="__bridge_uuid__")]

    def test_related_devices_full_and_malformed_skipped(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        from pyschlage.lock import RelatedDevice

        wifi_lock_json["relatedDevices"] = [
            {
                "deviceId": "bridge-1",
                "devicetypeId": "br400",
                "name": "Hallway Bridge",
                "physicalId": "11:22:33:44:55:66",
                "role": "owner",
            },
            {
                "deviceId": "bridge-2",
                "devicetypeId": 123,
                "name": None,
                "physicalId": ["bad"],
                "role": "",
            },
            {"deviceId": ""},
            {"name": "no-id"},
            "not-a-dict",
            123,
            None,
        ]
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        assert lock.related_devices == [
            RelatedDevice(
                device_id="bridge-1",
                device_type="br400",
                name="Hallway Bridge",
                physical_id="11:22:33:44:55:66",
                role="owner",
            ),
            RelatedDevice(device_id="bridge-2"),
        ]

    @pytest.mark.parametrize("raw_related", [None, "not-a-list", 42, {}])
    def test_related_devices_non_list_defaults_empty(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any], raw_related: Any
    ) -> None:
        wifi_lock_json["relatedDevices"] = raw_related
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        assert lock.related_devices == []

    @pytest.mark.parametrize(
        ("config", "unlock", "lock_t", "deadlock"),
        [
            (0, False, False, False),
            (1, True, False, False),
            (2, False, True, False),
            (3, True, True, False),
            (4, False, False, True),
            (5, True, False, True),
            (6, False, True, True),
            (7, True, True, True),
            (15, True, True, True),
        ],
    )
    def test_dual_door_bitmask_parsing_and_serialization(
        self,
        mock_auth: Mock,
        wifi_lock_json: dict[str, Any],
        config: int,
        unlock: bool,
        lock_t: bool,
        deadlock: bool,
    ) -> None:
        from pyschlage.lock import DualDoorConfig

        wifi_lock_json["attributes"]["dualDoorComm"] = {
            "pairingStatus": True,
            "linkedDevMacAddr": "AA:BB:CC:DD:EE:FF",
            "config": config,
        }
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        assert lock.dual_door == DualDoorConfig(
            paired=True,
            linked_device_mac_address="AA:BB:CC:DD:EE:FF",
            unlock_together=unlock,
            lock_together=lock_t,
            deadlock_together=deadlock,
        )
        assert lock.dual_door.to_bitmask() == (config & 7)

    @pytest.mark.parametrize(
        ("raw_comm", "expected_paired", "expected_mac", "expected_mask"),
        [
            (
                {"pairingStatus": 1, "linkedDevMacAddr": "", "config": None},
                True,
                None,
                0,
            ),
            ({"pairingStatus": 0, "config": 3}, False, None, 3),
            (
                {"pairingStatus": None, "linkedDevMacAddr": None, "config": 4},
                False,
                None,
                4,
            ),
        ],
    )
    def test_dual_door_int_and_partial_fields(
        self,
        mock_auth: Mock,
        wifi_lock_json: dict[str, Any],
        raw_comm: dict[str, Any],
        expected_paired: bool,
        expected_mac: str | None,
        expected_mask: int,
    ) -> None:
        wifi_lock_json["attributes"]["dualDoorComm"] = raw_comm
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        assert lock.dual_door is not None
        assert lock.dual_door.paired is expected_paired
        assert lock.dual_door.linked_device_mac_address == expected_mac
        assert lock.dual_door.to_bitmask() == expected_mask

    @pytest.mark.parametrize(
        "bad_comm",
        [
            None,
            "bad",
            123,
            [],
            {},
            {"unknownKey": 1},
            {"pairingStatus": "true"},
            {"pairingStatus": 2},
            {"pairingStatus": -1},
            {"linkedDevMacAddr": 12345},
            {"config": True},
            {"config": -1},
            {"config": "7"},
        ],
    )
    def test_dual_door_malformed_returns_none(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any], bad_comm: Any
    ) -> None:
        wifi_lock_json["attributes"]["dualDoorComm"] = bad_comm
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        assert lock.dual_door is None

    def test_dual_door_diagnostics_redaction(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        wifi_lock_json["attributes"]["dualDoorComm"] = {
            "pairingStatus": True,
            "linkedDevMacAddr": "AA:BB:CC:DD:EE:FF",
            "config": 5,
        }
        wifi_lock_json["relatedDevices"] = [{"deviceId": "secret-bridge"}]
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        diag = lock.get_diagnostics()
        assert diag["attributes"]["dualDoorComm"]["pairingStatus"] is True
        assert diag["attributes"]["dualDoorComm"]["config"] == 5
        assert diag["attributes"]["dualDoorComm"]["linkedDevMacAddr"] == "<REDACTED>"
        assert diag["relatedDevices"] == ["<REDACTED>"]

    @pytest.mark.parametrize(
        ("unlock", "lock_t", "deadlock", "expected_mask"),
        [
            (False, False, False, 0),
            (True, False, False, 1),
            (False, True, False, 2),
            (True, True, False, 3),
            (False, False, True, 4),
            (True, False, True, 5),
            (False, True, True, 6),
            (True, True, True, 7),
        ],
    )
    def test_set_dual_door_config(
        self,
        mock_auth: Mock,
        wifi_lock_json: dict[str, Any],
        unlock: bool,
        lock_t: bool,
        deadlock: bool,
        expected_mask: int,
    ) -> None:
        from pyschlage.lock import DualDoorConfig

        lock = Lock.from_json(mock_auth, wifi_lock_json)
        updated_json = {
            **wifi_lock_json,
            "attributes": {
                **wifi_lock_json["attributes"],
                "dualDoorComm": {
                    "pairingStatus": True,
                    "linkedDevMacAddr": "11:22:33:44:55:66",
                    "config": expected_mask,
                },
            },
        }
        mock_auth.request.return_value = Mock(json=Mock(return_value=updated_json))

        lock.set_dual_door_config(
            unlock_together=unlock,
            lock_together=lock_t,
            deadlock_together=deadlock,
        )

        mock_auth.request.assert_called_once_with(
            "put",
            "devices/__wifi_uuid__",
            json={"attributes": {"dualDoorComm": {"config": expected_mask}}},
        )
        assert lock.dual_door == DualDoorConfig(
            paired=True,
            linked_device_mac_address="11:22:33:44:55:66",
            unlock_together=unlock,
            lock_together=lock_t,
            deadlock_together=deadlock,
        )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"unlock_together": 1, "lock_together": False, "deadlock_together": False},
            {"unlock_together": False, "lock_together": 0, "deadlock_together": False},
            {
                "unlock_together": False,
                "lock_together": False,
                "deadlock_together": "true",
            },
            {
                "unlock_together": None,
                "lock_together": False,
                "deadlock_together": False,
            },
        ],
    )
    def test_set_dual_door_config_rejects_non_bool(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any], kwargs: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        with pytest.raises(TypeError, match="must be a bool"):
            lock.set_dual_door_config(**kwargs)
        mock_auth.request.assert_not_called()

    def test_set_dual_door_config_unauthenticated(self) -> None:
        lock = Lock(device_id="__wifi_uuid__")
        with pytest.raises(NotAuthenticatedError):
            lock.set_dual_door_config(
                unlock_together=True, lock_together=False, deadlock_together=False
            )


class TestSharingAndUsers:
    def test_lock_role_from_json(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        assert Lock.from_json(mock_auth, wifi_lock_json).role == "owner"

        admin_json = deepcopy(wifi_lock_json)
        admin_json["role"] = " ADMIN "
        assert Lock.from_json(mock_auth, admin_json).role == "admin"

        no_role_json = deepcopy(wifi_lock_json)
        no_role_json.pop("role")
        assert Lock.from_json(mock_auth, no_role_json).role is None

        empty_role_json = deepcopy(wifi_lock_json)
        empty_role_json["role"] = ""
        assert Lock.from_json(mock_auth, empty_role_json).role is None

    def test_invitations(
        self,
        mock_auth: Mock,
        wifi_lock: Lock,
        invitation_json: dict[str, Any],
    ) -> None:
        other = dict(invitation_json, inviteId="invite-other", deviceId="__other__")
        mock_auth.request.return_value = Mock(
            json=Mock(return_value=[invitation_json, other])
        )
        invites = wifi_lock.invitations()
        assert len(invites) == 1
        assert invites[0].invite_id == "invite-uuid-1"
        assert invites[0].device_id == "__wifi_uuid__"
        mock_auth.request.assert_called_once_with("get", "invitations/")

    def test_invitations_unauthenticated(self, wifi_lock: Lock) -> None:
        wifi_lock._auth = None
        with pytest.raises(NotAuthenticatedError):
            wifi_lock.invitations()

    def test_invite_user(
        self,
        mock_auth: Mock,
        wifi_lock: Lock,
        invitation_json: dict[str, Any],
    ) -> None:
        mock_auth.request.return_value = Mock(json=Mock(return_value=invitation_json))
        inv = wifi_lock.invite_user("Alice", access_level="Guest")
        assert inv.invite_id == "invite-uuid-1"
        assert inv.access_level == "guest"
        mock_auth.request.assert_called_once_with(
            "post",
            "invitations/",
            json={
                "name": "Alice",
                "inviteId": "",
                "token": "",
                "deviceId": "__wifi_uuid__",
                "accessLevel": "guest",
                "state": "",
                "expiresAt": "",
                "created": "",
                "lastUpdated": "",
            },
        )

    def test_invite_user_unauthenticated(self, wifi_lock: Lock) -> None:
        wifi_lock._auth = None
        with pytest.raises(NotAuthenticatedError):
            wifi_lock.invite_user("Alice")

    def test_invite_user_invalid_role(self, wifi_lock: Lock) -> None:
        with pytest.raises(ValueError, match="role"):
            wifi_lock.invite_user("Alice", access_level="owner")

    def test_update_user_role_uses_cache_and_updates_it(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        resp_json = {
            "identityId": "foo-bar-uuid",
            "role": "admin",
            "friendlyName": "Foo Bar",
            "email": "foo@bar.xyz",
        }
        mock_auth.request.return_value = Mock(json=Mock(return_value=resp_json))

        updated = wifi_lock.update_user_role(" foo-bar-uuid ", "ADMIN")
        assert updated.role == "admin"
        assert wifi_lock.users["foo-bar-uuid"] == updated
        mock_auth.request.assert_called_once_with(
            "put",
            "devices/__wifi_uuid__/users/foo-bar-uuid",
            json={
                "identityId": "foo-bar-uuid",
                "role": "admin",
                "friendlyName": "Foo Bar",
                "email": "foo@bar.xyz",
            },
        )

    @pytest.mark.parametrize("bad_id", ["", "   ", ["foo-bar-uuid"]])
    def test_update_user_role_invalid_user_id(
        self, wifi_lock: Lock, bad_id: Any
    ) -> None:
        with pytest.raises(ValueError, match="user_id"):
            wifi_lock.update_user_role(bad_id, "admin")

    def test_update_user_role_uncached_and_explicit_overrides(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        resp_json = {
            "userId": "new-user",
            "accessRole": "guest",
            "name": "Bob",
            "email": "bob@example.com",
        }
        mock_auth.request.return_value = Mock(json=Mock(return_value=resp_json))

        updated = wifi_lock.update_user_role(
            "new-user", "guest", name="Bob", email="bob@example.com"
        )
        assert updated.user_id == "new-user"
        assert updated.role == "guest"
        assert wifi_lock.users["new-user"] == updated
        mock_auth.request.assert_called_once_with(
            "put",
            "devices/__wifi_uuid__/users/new-user",
            json={
                "identityId": "new-user",
                "role": "guest",
                "friendlyName": "Bob",
                "email": "bob@example.com",
            },
        )

    def test_update_user_role_unauthenticated(self, wifi_lock: Lock) -> None:
        wifi_lock._auth = None
        with pytest.raises(NotAuthenticatedError):
            wifi_lock.update_user_role("foo-bar-uuid", "admin")

    def test_malformed_users_without_id_are_skipped(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        data = deepcopy(wifi_lock_json)
        data["users"] = [
            {"email": "no-id@example.com", "friendlyName": "Ghost"},
            {"identityId": "", "email": "empty@example.com"},
            {
                "identityId": "valid-id",
                "email": "valid@example.com",
                "friendlyName": "Valid",
                "role": "guest",
            },
        ]
        lock = Lock.from_json(mock_auth, data)
        assert list(lock.users.keys()) == ["valid-id"]

    def test_update_user_role_rejects_owner_target(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        with pytest.raises(ValueError, match="owner"):
            wifi_lock.update_user_role("user-uuid", "guest")
        mock_auth.request.assert_not_called()

    def test_update_user_role_non_json_response_falls_back(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        mock_auth.request.return_value = Mock(
            json=Mock(side_effect=ValueError("no json"))
        )
        updated = wifi_lock.update_user_role("foo-bar-uuid", "admin")
        assert updated.user_id == "foo-bar-uuid"
        assert updated.role == "admin"
        assert updated.name == "Foo Bar"
        assert wifi_lock.users["foo-bar-uuid"] == updated

    def test_update_user_role_rejects_owner(self, wifi_lock: Lock) -> None:
        with pytest.raises(ValueError, match="role"):
            wifi_lock.update_user_role("foo-bar-uuid", "owner")

    def test_remove_user(self, mock_auth: Mock, wifi_lock: Lock) -> None:
        assert "foo-bar-uuid" in wifi_lock.users
        wifi_lock.remove_user("foo-bar-uuid")
        assert "foo-bar-uuid" not in wifi_lock.users
        mock_auth.request.assert_called_once_with(
            "delete", "devices/__wifi_uuid__/users/foo-bar-uuid"
        )

    def test_remove_user_rejects_owner_target(
        self, mock_auth: Mock, wifi_lock: Lock
    ) -> None:
        with pytest.raises(ValueError, match="owner"):
            wifi_lock.remove_user("user-uuid")
        assert "user-uuid" in wifi_lock.users
        mock_auth.request.assert_not_called()

    def test_remove_user_unauthenticated(self, wifi_lock: Lock) -> None:
        wifi_lock._auth = None
        with pytest.raises(NotAuthenticatedError):
            wifi_lock.remove_user("foo-bar-uuid")

    @pytest.mark.parametrize("bad_id", ["", "   ", None])
    def test_remove_user_invalid_id(self, wifi_lock: Lock, bad_id: Any) -> None:
        with pytest.raises(ValueError, match="user_id"):
            wifi_lock.remove_user(bad_id)


class TestBuiltInAlarm:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (0, False),
            (1, True),
            (False, False),
            (True, True),
            (-1, None),
            (2, None),
            ("1", None),
            (None, None),
        ],
    )
    def test_parse_act_alarm_buzzer_enabled(
        self,
        mock_auth: Mock,
        wifi_lock_json: dict[str, Any],
        raw: Any,
        expected: bool | None,
    ) -> None:
        wifi_lock_json["attributes"]["actAlarmBuzzerEnabled"] = raw
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        assert lock.act_alarm_buzzer_enabled is expected

    def test_parse_act_alarm_buzzer_missing_on_sense(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, ble_lock_json)
        assert lock.act_alarm_buzzer_enabled is None

    def test_set_alarm_mode_encode_activity_with_buzzer(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        updated_json = deepcopy(wifi_lock_json)
        updated_json["attributes"]["alarmSelection"] = 1
        updated_json["attributes"]["alarmSensitivity"] = 2
        updated_json["attributes"]["actAlarmBuzzerEnabled"] = 1
        mock_auth.request.return_value = Mock(json=Mock(return_value=updated_json))

        lock = Lock.from_json(mock_auth, wifi_lock_json)
        lock.set_alarm_mode(AlarmMode.LOCK_UNLOCK, sensitivity=2, buzzer_enabled=True)

        mock_auth.request.assert_called_once_with(
            "put",
            "devices/__wifi_uuid__",
            json={
                "attributes": {
                    "alarmSelection": 1,
                    "alarmSensitivity": 2,
                    "actAlarmBuzzerEnabled": 1,
                }
            },
        )
        assert lock.alarm_mode is AlarmMode.LOCK_UNLOCK
        assert lock.alarm_sensitivity == 2
        assert lock.act_alarm_buzzer_enabled is True

    def test_set_alarm_mode_selene_forced_entry_toggle(
        self, mock_auth: Mock, wifi_lock_json: dict[str, Any]
    ) -> None:
        wifi_lock_json["devicetypeId"] = "sselsecwifi"
        mock_auth.request.return_value = Mock(json=Mock(return_value=wifi_lock_json))
        lock = Lock.from_json(mock_auth, wifi_lock_json)

        lock.set_alarm_mode(AlarmMode.FORCED_ENTRY)
        mock_auth.request.assert_called_with(
            "put",
            "devices/__wifi_uuid__",
            json={
                "attributes": {
                    "alarmSelection": 3,
                    "alarmSensitivity": 3,
                    "actAlarmBuzzerEnabled": 0,
                }
            },
        )

        lock.set_alarm_mode(AlarmMode.DISABLED)
        mock_auth.request.assert_called_with(
            "put",
            "devices/__wifi_uuid__",
            json={
                "attributes": {
                    "alarmSelection": 0,
                    "alarmSensitivity": -1,
                    "actAlarmBuzzerEnabled": 0,
                }
            },
        )

    def test_set_alarm_mode_sense_omits_buzzer(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        mock_auth.request.return_value = Mock(json=Mock(return_value=ble_lock_json))
        lock = Lock.from_json(mock_auth, ble_lock_json)

        lock.set_alarm_mode(AlarmMode.FORCED_ENTRY, sensitivity=4)
        mock_auth.request.assert_called_with(
            "put",
            "devices/__ble_uuid__",
            json={"attributes": {"alarmSelection": 3, "alarmSensitivity": 4}},
        )

        lock.set_alarm_mode(AlarmMode.DISABLED, sensitivity=-1)
        mock_auth.request.assert_called_with(
            "put",
            "devices/__ble_uuid__",
            json={"attributes": {"alarmSelection": 0, "alarmSensitivity": -1}},
        )

    def test_set_alarm_mode_validation(
        self, mock_auth: Mock, wifi_lock: Lock, ble_lock_json: dict[str, Any]
    ) -> None:
        ble_lock = Lock.from_json(mock_auth, ble_lock_json)
        with pytest.raises(TypeError, match="AlarmMode"):
            wifi_lock.set_alarm_mode(1)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="UNKNOWN"):
            wifi_lock.set_alarm_mode(AlarmMode.UNKNOWN)
        with pytest.raises(TypeError, match="buzzer_enabled"):
            wifi_lock.set_alarm_mode(
                AlarmMode.LOCK_UNLOCK,
                buzzer_enabled=1,  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="disabling"):
            wifi_lock.set_alarm_mode(AlarmMode.DISABLED, sensitivity=3)
        with pytest.raises(ValueError, match="between 1 and 5"):
            wifi_lock.set_alarm_mode(AlarmMode.FORCED_ENTRY, sensitivity=0)
        with pytest.raises(ValueError, match="between 1 and 5"):
            wifi_lock.set_alarm_mode(AlarmMode.FORCED_ENTRY, sensitivity=6)
        with pytest.raises(ValueError, match="between 1 and 5"):
            wifi_lock.set_alarm_mode(AlarmMode.FORCED_ENTRY, sensitivity=True)
        with pytest.raises(ValueError, match="Sense"):
            ble_lock.set_alarm_mode(AlarmMode.LOCK_UNLOCK, buzzer_enabled=False)
        with pytest.raises(ValueError, match="LOCK_UNLOCK"):
            wifi_lock.set_alarm_mode(AlarmMode.FORCED_ENTRY, buzzer_enabled=True)
        with pytest.raises(ValueError, match="LOCK_UNLOCK"):
            wifi_lock.set_alarm_mode(AlarmMode.DISABLED, buzzer_enabled=True)
        mock_auth.request.assert_not_called()


class TestLockStateAndLastTalkedTime:
    @pytest.mark.parametrize(
        ("raw_state", "expected_enum", "expected_locked", "expected_jammed"),
        [
            (LockState.UNLOCKED, LockState.UNLOCKED, False, False),
            (LockState.LOCKED, LockState.LOCKED, True, False),
            (LockState.JAMMED, LockState.JAMMED, False, True),
            (LockState.MOTOR_JAMMED, LockState.MOTOR_JAMMED, False, True),
            (LockState.PASSAGE_MODE, LockState.PASSAGE_MODE, False, False),
            (LockState.DEADLOCKED, LockState.DEADLOCKED, True, False),
            (LockState.INVALID, LockState.INVALID, None, None),
            (LockState.UNKNOWN, LockState.UNKNOWN, None, None),
            (99, LockState.UNKNOWN, None, None),
            (None, None, None, None),
        ],
    )
    def test_raw_lock_state_parsing(
        self,
        mock_auth: Mock,
        wifi_lock_json: dict[str, Any],
        raw_state: int | None,
        expected_enum: LockState | None,
        expected_locked: bool | None,
        expected_jammed: bool | None,
    ) -> None:
        if raw_state is None:
            wifi_lock_json["attributes"].pop("lockState", None)
        else:
            wifi_lock_json["attributes"]["lockState"] = int(raw_state)
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        assert lock.lock_state is expected_enum
        assert lock.is_locked is expected_locked
        assert lock.is_jammed is expected_jammed

    @pytest.mark.parametrize(
        ("raw_time", "expected"),
        [
            (
                "2022-12-20T22:46:11Z",
                datetime(2022, 12, 20, 22, 46, 11, tzinfo=UTC),
            ),
            (
                ["2022-12-20T22:46:11Z"],
                datetime(2022, 12, 20, 22, 46, 11, tzinfo=UTC),
            ),
            (
                "2022-12-20T22:46:11",
                datetime(2022, 12, 20, 22, 46, 11, tzinfo=UTC),
            ),
            (
                "2022-12-20T17:46:11-05:00",
                datetime(2022, 12, 20, 22, 46, 11, tzinfo=UTC),
            ),
            ([], None),
            ("", None),
            ("   ", None),
            ("not-a-timestamp", None),
            (12345, None),
            (None, None),
        ],
    )
    def test_last_talked_time_parsing(
        self,
        mock_auth: Mock,
        wifi_lock_json: dict[str, Any],
        raw_time: Any,
        expected: datetime | None,
    ) -> None:
        wifi_lock_json["attributes"]["lastTalkedTime"] = raw_time
        lock = Lock.from_json(mock_auth, wifi_lock_json)
        assert lock.last_talked_time == expected
        if expected is not None:
            assert lock.last_talked_time is not None
            assert lock.last_talked_time.tzinfo is UTC

    def test_ble_lock_fixture_parses_last_talked_time(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        lock = Lock.from_json(mock_auth, ble_lock_json)
        assert lock.last_talked_time == datetime(2022, 12, 20, 22, 46, 11, tzinfo=UTC)

    def test_bridged_changelockstate_updates_lock_state(
        self, mock_auth: Mock, ble_lock_json: dict[str, Any]
    ) -> None:
        mock_auth.request.return_value = Mock(
            json=Mock(return_value={"result": {"state": LockState.DEADLOCKED}})
        )
        lock = Lock.from_json(mock_auth, ble_lock_json)
        lock.lock()
        assert lock.lock_state is LockState.DEADLOCKED
        assert lock.is_locked is True
        assert lock.is_jammed is False
