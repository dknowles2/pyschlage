"""Tests for the immutable snapshot models."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from pyschlage.aio.code import AccessCode, NewAccessCode
from pyschlage.aio.credential import Credential
from pyschlage.aio.lock import Lock
from pyschlage.aio.notification import Notification
from pyschlage.code import DaysOfWeek, RecurringSchedule, TemporarySchedule
from pyschlage.credential import CredentialType
from pyschlage.lock import AUTO_LOCK_TIMES, LockSchedule
from pyschlage.log import KEYPAD_DISABLED_INVALID_CODE, LockLog
from pyschlage.notification import ON_UNLOCK_ACTION


class TestLock:
    def test_from_json(self, wifi_lock_json: dict[str, Any]) -> None:
        lock = Lock.from_json(wifi_lock_json)
        assert lock.device_id == "__wifi_uuid__"
        assert lock.device_type == "be489wifi"
        assert lock.name == "Door Lock"
        assert lock.model_name == "__model_name__"
        assert lock.battery_level == 95
        assert lock.is_locked
        assert not lock.is_jammed
        assert lock.beeper_enabled
        assert lock.lock_and_leave_enabled
        assert lock.mac_address == "AA:BB:CC:00:11:22"
        assert lock.timezone == timezone(timedelta(hours=-5))
        assert lock.cat == "01234"
        assert lock.sat == "98765"
        assert "01234" not in repr(lock)
        assert "98765" not in repr(lock)
        assert set(lock.users) == {"user-uuid", "foo-bar-uuid"}

    def test_sat_falls_back_to_the_top_level(
        self, wifi_lock_json: dict[str, Any]
    ) -> None:
        # The app reads the BLE session tokens from the attributes map. The
        # same document also has them at the top level.
        del wifi_lock_json["attributes"]["SAT"]
        assert Lock.from_json(wifi_lock_json)._sat == "98765"

    def test_sat_is_absent_for_locks_that_do_not_report_it(
        self, wifi_lock_json: dict[str, Any]
    ) -> None:
        del wifi_lock_json["attributes"]["SAT"]
        del wifi_lock_json["SAT"]
        assert Lock.from_json(wifi_lock_json)._sat == ""

    def test_is_immutable(self, wifi_lock_json: dict[str, Any]) -> None:
        lock = Lock.from_json(wifi_lock_json)
        with pytest.raises(FrozenInstanceError):
            lock.is_locked = False  # type: ignore[misc]

    def test_compares_on_state(self, wifi_lock_json: dict[str, Any]) -> None:
        lock = Lock.from_json(wifi_lock_json)
        assert lock == Lock.from_json(wifi_lock_json)
        assert lock != replace(lock, is_locked=False)

    def test_raw_json_is_not_compared(self, wifi_lock_json: dict[str, Any]) -> None:
        # Two snapshots with the same state are equal, also when their source
        # payloads are different. Thus, callers can skip work that is not
        # necessary.
        lock = Lock.from_json(wifi_lock_json)
        other_json = dict(wifi_lock_json, lastUpdated="2024-01-01T00:00:00.000Z")
        assert lock == Lock.from_json(other_json)

    def test_is_wifi_lock(
        self, wifi_lock_json: dict[str, Any], ble_lock_json: dict[str, Any]
    ) -> None:
        assert Lock.from_json(wifi_lock_json).is_wifi_lock
        assert not Lock.from_json(ble_lock_json).is_wifi_lock

    @pytest.mark.parametrize(
        "device_type, expected",
        [
            ("be489wifi", (0, 15, 30, 60, 120, 240, 360, 600)),
            ("be499wifi", (0, 15, 30, 60, 120, 240, 300)),
            ("fe789wifi", (0, 5, 15, 30, 60, 120, 240, 360, 600)),
            ("be479", (0, 15, 30, 60, 120, 240)),
            ("be889wifi", (0, 30, 60, 120, 300, 600, 900, 1800)),
            ("unknownwifi", AUTO_LOCK_TIMES),
        ],
    )
    def test_auto_lock_times(
        self,
        wifi_lock_json: dict[str, Any],
        device_type: str,
        expected: tuple[int, ...],
    ) -> None:
        wifi_lock_json["devicetypeId"] = device_type
        assert Lock.from_json(wifi_lock_json).auto_lock_times() == expected

    def test_unavailable_lock(self, wifi_lock_unavailable_json: dict[str, Any]) -> None:
        lock = Lock.from_json(wifi_lock_unavailable_json)
        assert lock.is_locked is None
        assert lock.is_jammed is None
        assert lock.battery_level is None
        assert lock.firmware_version is None
        assert lock.timezone is None

    @pytest.mark.parametrize(
        ("raw_tz", "want_tz"),
        [
            (0, UTC),
            (-20, timezone(timedelta(hours=-5))),
            (-20.0, timezone(timedelta(hours=-5))),
            (22, timezone(timedelta(hours=5, minutes=30))),
            (23, timezone(timedelta(hours=5, minutes=45))),
            (-999, None),
            (-60, None),
            (-20.5, None),
            (True, None),
        ],
    )
    def test_timezone(
        self,
        wifi_lock_json: dict[str, Any],
        raw_tz: Any,
        want_tz: timezone | None,
    ) -> None:
        wifi_lock_json["attributes"]["timezone"] = raw_tz
        assert Lock.from_json(wifi_lock_json).timezone == want_tz

    def test_timezone_suppressed_for_sense_and_bridged(
        self,
        wifi_lock_json: dict[str, Any],
        ble_lock_json: dict[str, Any],
    ) -> None:
        assert Lock.from_json(ble_lock_json).timezone is None

        ble_lock_json["relatedDevices"] = []
        ble_lock_json["attributes"]["timezone"] = -20
        assert Lock.from_json(ble_lock_json).timezone is None

        wifi_lock_json["relatedDevices"] = [{"deviceId": "__bridge_uuid__"}]
        wifi_lock_json["attributes"]["timezone"] = -20
        assert Lock.from_json(wifi_lock_json).timezone is None

        wifi_lock_json["relatedDevices"] = [{}]
        lock = Lock.from_json(wifi_lock_json)
        assert lock.related_devices == []
        assert lock.timezone is None

    def test_get_diagnostics(self, wifi_lock_json: dict[str, Any]) -> None:
        diagnostics = Lock.from_json(wifi_lock_json).get_diagnostics()
        assert diagnostics["name"] == "Door Lock"
        assert diagnostics["deviceId"] == "<REDACTED>"

    def test_last_changed_by(self, wifi_lock_json: dict[str, Any]) -> None:
        wifi_lock_json["attributes"]["lockStateMetadata"] = {
            "actionType": "thumbTurn",
            "UUID": None,
            "name": None,
        }
        assert Lock.from_json(wifi_lock_json).last_changed_by() == "thumbturn"

    def test_last_changed_by_without_metadata(
        self, wifi_lock_json: dict[str, Any]
    ) -> None:
        del wifi_lock_json["attributes"]["lockStateMetadata"]
        assert Lock.from_json(wifi_lock_json).last_changed_by() is None

    def test_keypad_disabled(self, lock_log: LockLog) -> None:
        assert not Lock.keypad_disabled([])
        assert not Lock.keypad_disabled([lock_log])
        disabled = replace(lock_log, event_code=KEYPAD_DISABLED_INVALID_CODE)
        assert Lock.keypad_disabled([disabled])

    def test_schedules_and_supports_scheduled_locking(
        self, wifi_lock_json: dict[str, Any]
    ) -> None:
        wifi_lock_json["attributes"]["maxSchedule"] = "2"
        wifi_lock_json["attributes"]["supportedFeatures"] = {"scheduledLocking": 1}
        wifi_lock_json["attributes"]["scheduleParams"] = [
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
        lock = Lock.from_json(wifi_lock_json)
        assert lock.max_schedules == 2
        assert lock.schedules == [LockSchedule()]
        assert lock.supports_scheduled_locking is True

        encode_plus_old = replace(
            lock, device_type="be499wifi", firmware_version="3.1.0"
        )
        assert encode_plus_old.supports_scheduled_locking is False
        encode_plus_new = replace(
            lock, device_type="be499wifi", firmware_version="4.0.0"
        )
        assert encode_plus_new.supports_scheduled_locking is True


class TestNotification:
    def test_to_from_json(self, notification_json: dict[str, Any]) -> None:
        notification = Notification.from_json(notification_json)
        assert notification.notification_id == "<user-id>___access_code_uuid__"
        assert notification.user_id == "<user-id>"
        assert notification.device_id == "__wifi_uuid__"
        assert notification.notification_type == ON_UNLOCK_ACTION
        assert notification.active
        assert notification.filter_value == "Access code name"
        assert notification.created_at == datetime(
            2023, 3, 1, 17, 26, 47, 366000, tzinfo=UTC
        )
        assert notification.to_json() == {
            "notificationId": "<user-id>___access_code_uuid__",
            "devicetypeId": None,
            "notificationDefinitionId": ON_UNLOCK_ACTION,
            "active": True,
            "filterValue": "Access code name",
        }

    def test_to_json_without_filter_value(
        self, notification_json: dict[str, Any]
    ) -> None:
        del notification_json["filterValue"]
        assert "filterValue" not in Notification.from_json(notification_json).to_json()

    def test_sub_type_and_elapsed_time_minutes(
        self, notification_json: dict[str, Any]
    ) -> None:
        payload = {
            **notification_json,
            "notificationDefinitionId": "batterylifewarning",
            "subType": "early",
            "elapsedTimeMinutes": 15,
        }
        notification = Notification.from_json(payload)
        assert notification.notification_type == "batterylifewarning"
        assert notification.sub_type == "early"
        assert notification.elapsed_time_minutes == 15
        to_json = notification.to_json()
        assert to_json["subType"] == "early"
        assert to_json["elapsedTimeMinutes"] == 15


class TestAccessCode:
    def test_from_json(self, access_code_json: dict[str, Any]) -> None:
        code = AccessCode.from_json(
            access_code_json, device_id="__wifi_uuid__", device_type="be489wifi"
        )
        assert code.access_code_id == "__access_code_uuid__"
        assert code.device_id == "__wifi_uuid__"
        assert code.device_type == "be489wifi"
        assert code.name == "Access code name"
        assert code.code == "0123"
        assert code.schedule is None
        assert not code.notify_on_use
        assert not code.disabled
        assert code.source is None

    @pytest.mark.parametrize(
        ("raw_source", "want_source"),
        [
            (0, 0),
            (1, 1),
            (2, 2),
            (2.0, 2),
            (None, None),
            (True, None),
            (2.5, None),
            ("2", None),
        ],
    )
    def test_from_json_source(
        self, access_code_json: dict[str, Any], raw_source: Any, want_source: int | None
    ) -> None:
        access_code_json["accessCodeSource"] = raw_source
        code = AccessCode.from_json(
            access_code_json, device_id="__wifi_uuid__", device_type="be489wifi"
        )
        assert code.source == want_source
        assert "accessCodeSource" not in code.to_json()

    def test_notify_on_use_follows_the_notification(
        self, access_code_json: dict[str, Any], notification_json: dict[str, Any]
    ) -> None:
        notification = Notification.from_json(notification_json)
        code = AccessCode.from_json(
            access_code_json,
            device_id="__wifi_uuid__",
            device_type="be489wifi",
            notification=notification,
        )
        assert code.notify_on_use
        assert code._notification is notification

    def test_to_json_round_trip(self, access_code_json: dict[str, Any]) -> None:
        code = AccessCode.from_json(
            access_code_json, device_id="__wifi_uuid__", device_type="be489wifi"
        )
        assert code.to_json() == {
            "friendlyName": "Access code name",
            "accessCode": 123,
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
            "accesscodeId": "__access_code_uuid__",
        }

    def test_recurring_schedule(self, access_code_json: dict[str, Any]) -> None:
        access_code_json["schedule1"]["daysOfWeek"] = "5F"
        code = AccessCode.from_json(
            access_code_json, device_id="__wifi_uuid__", device_type="be489wifi"
        )
        assert code.schedule == RecurringSchedule(
            days_of_week=DaysOfWeek.from_str("5F")
        )
        assert code.to_json()["schedule1"]["daysOfWeek"] == "5F"

    def test_temporary_schedule(self, access_code_json: dict[str, Any]) -> None:
        access_code_json["activationSecs"] = 1000
        access_code_json["expirationSecs"] = 2000
        code = AccessCode.from_json(
            access_code_json, device_id="__wifi_uuid__", device_type="be489wifi"
        )
        # These are local clock times of the lock, not instants. The seconds
        # in the payload come from the clock fields of the lock, counted from
        # the epoch.
        assert code.schedule == TemporarySchedule(
            start=datetime(1970, 1, 1, 0, 16, 40),
            end=datetime(1970, 1, 1, 0, 33, 20),
        )
        assert code.to_json()["activationSecs"] == 1000
        assert code.to_json()["expirationSecs"] == 2000

    def test_is_immutable(self, access_code_json: dict[str, Any]) -> None:
        code = AccessCode.from_json(
            access_code_json, device_id="__wifi_uuid__", device_type="be489wifi"
        )
        with pytest.raises(FrozenInstanceError):
            code.name = "nope"  # type: ignore[misc]
        assert replace(code, name="renamed").name == "renamed"


class TestNewAccessCode:
    def test_to_json(self) -> None:
        code = NewAccessCode(name="New code", code="1234", notify_on_use=True)
        assert code.to_json() == {
            "friendlyName": "New code",
            "accessCode": 1234,
            "accessCodeLength": 4,
            "notificationEnabled": 1,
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
        }
        # A new code has no id yet, so no id is sent.
        assert "accesscodeId" not in code.to_json()


class TestCredential:
    def test_from_and_to_json(self, credential_json: dict[str, Any]) -> None:
        cred = Credential.from_json(
            credential_json, device_id="__wifi_uuid__", device_type="gselentwifi"
        )
        assert cred.credential_id == "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        assert cred.device_id == "__wifi_uuid__"
        assert cred.device_type == "gselentwifi"
        assert cred.name == "Front Fob"
        assert cred.credential == "0102030405060708"
        assert cred.credential_length == 16
        assert cred.credential_type == CredentialType.KEY_FOB
        assert cred.disabled is False
        assert cred.notify_on_use is False
        assert cred.to_json(user_id="<user-id>") == {
            "fobId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "friendlyName": "Front Fob",
            "disabled": 0,
            "credential": "0102030405060708",
            "credentialLength": 16,
            "credType": 0,
            "notificationEnabled": False,
            "notificationId": "<user-id>_a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "activationSecs": 0,
            "expirationSecs": 4294967295,
            "schedule1": {
                "daysOfWeek": "7F",
                "startHour": 0,
                "startMinute": 0,
                "endHour": 23,
                "endMinute": 59,
            },
            "schedule2": None,
        }

    def test_is_immutable(self, credential_json: dict[str, Any]) -> None:
        cred = Credential.from_json(
            credential_json, device_id="__wifi_uuid__", device_type="gselentwifi"
        )
        with pytest.raises(FrozenInstanceError):
            cred.name = "nope"  # type: ignore[misc]
        assert replace(cred, name="renamed").name == "renamed"

    def test_lock_supports_credentials_and_log_attribution(
        self, wifi_lock_json: dict[str, Any], credential_json: dict[str, Any]
    ) -> None:
        assert Lock.from_json(wifi_lock_json).supports_credentials is False
        wifi_lock_json["devicetypeId"] = "sselsecwifi"
        assert Lock.from_json(wifi_lock_json).supports_credentials is True

        cred = Credential.from_json(
            credential_json, device_id="__wifi_uuid__", device_type="sselsecwifi"
        )
        log = LockLog(
            created_at=datetime(2023, 3, 1, 17, 26, 47, tzinfo=UTC),
            message="Unlocked by key fob",
            event_code=75,
            fob_id="A1B2C3D4E5F67890ABCDEF1234567890",
        )
        assert Lock.credential_for_log(log, [cred]) is cred

    def test_related_devices_and_dual_door_fields(
        self, ble_lock_json: dict[str, Any], wifi_lock_json: dict[str, Any]
    ) -> None:
        from pyschlage.aio import DualDoorConfig, RelatedDevice

        ble_lock = Lock.from_json(ble_lock_json)
        assert ble_lock.related_devices == [RelatedDevice(device_id="__bridge_uuid__")]
        assert ble_lock.dual_door is None

        wifi_lock_json["attributes"]["dualDoorComm"] = {
            "pairingStatus": True,
            "linkedDevMacAddr": "11:22:33:44:55:66",
            "config": 6,
        }
        wifi_lock = Lock.from_json(wifi_lock_json)
        assert wifi_lock.related_devices == []
        assert wifi_lock.dual_door == DualDoorConfig(
            paired=True,
            linked_device_mac_address="11:22:33:44:55:66",
            unlock_together=False,
            lock_together=True,
            deadlock_together=True,
        )

    def test_lock_state_and_last_talked_time(
        self, ble_lock_json: dict[str, Any], wifi_lock_json: dict[str, Any]
    ) -> None:
        from pyschlage.device import LockState

        ble_lock = Lock.from_json(ble_lock_json)
        assert ble_lock.lock_state is LockState.LOCKED
        assert ble_lock.last_talked_time == datetime(
            2022, 12, 20, 22, 46, 11, tzinfo=UTC
        )

        wifi_lock_json["attributes"]["lockState"] = int(LockState.PASSAGE_MODE)
        wifi_lock_json["attributes"]["lastTalkedTime"] = ["2024-06-01T08:00:00Z"]
        wifi_lock = Lock.from_json(wifi_lock_json)
        assert wifi_lock.lock_state is LockState.PASSAGE_MODE
        assert wifi_lock.is_locked is False
        assert wifi_lock.last_talked_time == datetime(2024, 6, 1, 8, 0, 0, tzinfo=UTC)
