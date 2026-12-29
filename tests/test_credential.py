from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock, call, create_autospec

import pytest

from pyschlage.code import (
    DaysOfWeek,
    MultiRecurringSchedule,
    RecurringSchedule,
    TemporarySchedule,
)
from pyschlage.credential import (
    Credential,
    CredentialType,
    find_credential_by_id,
    match_credential_for_log,
)
from pyschlage.device import Device
from pyschlage.exceptions import NotAuthenticatedError, UnknownError
from pyschlage.log import LockLog
from pyschlage.notification import Notification


class TestCredential:
    def test_to_from_json(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
    ) -> None:
        cred = Credential(
            _auth=mock_auth,
            _device=wifi_device,
            _json=credential_json,
            name="Front Fob",
            credential="0102030405060708",
            credential_length=16,
            credential_type=CredentialType.KEY_FOB,
            schedule=None,
            notify_on_use=False,
            disabled=False,
            credential_id="a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            device_id=wifi_device.device_id,
        )
        parsed = Credential.from_json(mock_auth, credential_json, wifi_device)
        assert parsed == cred
        assert parsed.to_json() == {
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

    def test_to_json_unauthenticated(self) -> None:
        cred = Credential(
            credential_id="fob-1",
            name="Spare",
            credential="abcd",
            credential_length=None,
            credential_type=None,
            notify_on_use=True,
            disabled=True,
        )
        assert cred.to_json() == {
            "fobId": "fob-1",
            "friendlyName": "Spare",
            "disabled": 1,
            "credential": "abcd",
            "credentialLength": -1,
            "credType": 0,
            "notificationEnabled": True,
            "notificationId": "",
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

    @pytest.mark.parametrize(
        ("raw_type", "expected"),
        [
            (0, CredentialType.KEY_FOB),
            (1, CredentialType.ACCESS_CODE),
            (-1, CredentialType.KEY_FOB),
            (2, 2),
            (99, 99),
            (None, CredentialType.KEY_FOB),
            (True, CredentialType.KEY_FOB),
        ],
    )
    def test_from_json_cred_type(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
        raw_type: Any,
        expected: CredentialType | int,
    ) -> None:
        json = deepcopy(credential_json)
        json["credType"] = raw_type
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.credential_type == expected
        assert type(cred.credential_type) is type(expected)

    @pytest.mark.parametrize(
        ("raw_length", "expected"),
        [
            (16, 16),
            (0, 0),
            (-1, None),
            (-5, None),
            (None, None),
            (True, None),
        ],
    )
    def test_from_json_credential_length(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
        raw_length: Any,
        expected: int | None,
    ) -> None:
        json = deepcopy(credential_json)
        json["credentialLength"] = raw_length
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.credential_length == expected

    @pytest.mark.parametrize(
        ("raw_cred", "expected"),
        [
            ("01020304", "01020304"),
            (123456, "123456"),
            (None, ""),
        ],
    )
    def test_from_json_credential_coercion(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
        raw_cred: Any,
        expected: str,
    ) -> None:
        json = deepcopy(credential_json)
        json["credential"] = raw_cred
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.credential == expected

    def test_from_json_fallbacks_and_minimal(
        self, mock_auth: Mock, wifi_device: Device
    ) -> None:
        cred = Credential.from_json(
            mock_auth,
            {"accesscodeId": "fallback-id", "disabled": True},
            wifi_device,
        )
        assert cred.credential_id == "fallback-id"
        assert cred.name == ""
        assert cred.credential == ""
        assert cred.credential_length is None
        assert cred.credential_type == CredentialType.KEY_FOB
        assert cred.disabled is True
        assert cred.schedule is None

    def test_from_json_malformed_types(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
    ) -> None:
        json = deepcopy(credential_json)
        json["friendlyName"] = None
        json["fobId"] = 5
        json["disabled"] = "0"
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.name == ""
        assert cred.credential_id == ""
        assert cred.disabled is False

        json["disabled"] = 2
        assert Credential.from_json(mock_auth, json, wifi_device).disabled is False

        json["disabled"] = 1
        assert Credential.from_json(mock_auth, json, wifi_device).disabled is True

    @pytest.mark.parametrize(
        "bad_fields",
        [
            {"schedule1": {"daysOfWeek": "7F"}},
            {
                "schedule1": {
                    "daysOfWeek": "ZZ",
                    "startHour": 0,
                    "startMinute": 0,
                    "endHour": 23,
                    "endMinute": 59,
                }
            },
            {"schedule1": "not-a-dict"},
            {"activationSecs": "100"},
            {"activationSecs": True},
            {"expirationSecs": "200"},
            {"activationSecs": 10**20, "expirationSecs": 10**20},
        ],
    )
    def test_from_json_bad_schedule_falls_back_to_none(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
        bad_fields: dict[str, Any],
    ) -> None:
        json = deepcopy(credential_json)
        json.update(bad_fields)
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.schedule is None

    def test_credential_length_sentinel_round_trips_as_minus_one(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
    ) -> None:
        json = deepcopy(credential_json)
        json["credential"] = 123456
        json["credentialLength"] = -1
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.credential == "123456"
        assert cred.credential_length is None
        assert cred.to_json()["credentialLength"] == -1

    def test_from_json_zero_expiration_is_no_schedule(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
    ) -> None:
        json = deepcopy(credential_json)
        json["activationSecs"] = 0
        json["expirationSecs"] = 0
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.schedule is None

    def test_to_from_json_recurring_schedule_zero_padded_hex(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
    ) -> None:
        # Saturday only -> bitmask 0x01 -> must serialize as "01" (2-char uppercase hex).
        sched = RecurringSchedule(
            days_of_week=DaysOfWeek(
                sun=False,
                mon=False,
                tue=False,
                wed=False,
                thu=False,
                fri=False,
                sat=True,
            ),
            start_hour=8,
            start_minute=30,
            end_hour=17,
            end_minute=0,
        )
        json = deepcopy(credential_json)
        json["schedule1"] = {
            "daysOfWeek": "01",
            "startHour": 8,
            "startMinute": 30,
            "endHour": 17,
            "endMinute": 0,
        }
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.schedule == sched
        assert cred.to_json()["schedule1"] == {
            "daysOfWeek": "01",
            "startHour": 8,
            "startMinute": 30,
            "endHour": 17,
            "endMinute": 0,
        }
        assert cred.to_json()["schedule2"] is None

    def test_to_from_json_multi_recurring_schedule(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
    ) -> None:
        sched1 = RecurringSchedule(days_of_week=DaysOfWeek(mon=False))
        sched2 = RecurringSchedule(
            days_of_week=DaysOfWeek(
                sun=False,
                mon=False,
                tue=False,
                wed=False,
                thu=False,
                fri=False,
                sat=True,
            )
        )
        json = deepcopy(credential_json)
        json["schedule1"] = sched1.to_json()
        json["schedule2"] = sched2.to_json()
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.schedule == MultiRecurringSchedule(sched1, sched2)
        to_json = cred.to_json()
        assert to_json["schedule1"]["daysOfWeek"] == "5F"
        assert to_json["schedule2"]["daysOfWeek"] == "01"

    def test_from_json_schedule2_with_default_schedule1(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
    ) -> None:
        sched2 = RecurringSchedule(days_of_week=DaysOfWeek(tue=False))
        json = deepcopy(credential_json)
        json["schedule2"] = sched2.to_json()
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.schedule == MultiRecurringSchedule(RecurringSchedule(), sched2)

    def test_to_json_multi_recurring_schedule_with_only_schedule1(
        self, credential: Credential
    ) -> None:
        sched1 = RecurringSchedule(days_of_week=DaysOfWeek(mon=False))
        credential.schedule = MultiRecurringSchedule(sched1, None)
        to_json = credential.to_json()
        assert to_json["schedule1"]["daysOfWeek"] == "5F"
        assert to_json["schedule2"] is None

    def test_to_from_json_temporary_schedule(
        self,
        mock_auth: Mock,
        credential_json: dict[str, Any],
        wifi_device: Device,
    ) -> None:
        sched = TemporarySchedule(
            start=datetime(2022, 12, 25, 8, 30, 0),
            end=datetime(2022, 12, 25, 9, 0, 0),
        )
        json = deepcopy(credential_json)
        json["activationSecs"] = 1671957000
        json["expirationSecs"] = 1671958800
        cred = Credential.from_json(mock_auth, json, wifi_device)
        assert cred.schedule == sched
        to_json = cred.to_json()
        assert to_json["activationSecs"] == 1671957000
        assert to_json["expirationSecs"] == 1671958800

    def test_save_requires_auth_and_credential_id(
        self, mock_auth: Mock, credential: Credential
    ) -> None:
        with pytest.raises(NotAuthenticatedError):
            Credential().save()

        credential.credential_id = None
        with pytest.raises(ValueError, match="not supported"):
            credential.save()
        mock_auth.request.assert_not_called()

    def test_save_creates_notification(
        self,
        mock_auth: Mock,
        credential: Credential,
        credential_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        credential.name = "Updated Fob"
        credential.notify_on_use = True
        updated_resp = deepcopy(credential_json)
        updated_resp["friendlyName"] = "Updated Fob"
        notif_resp = deepcopy(notification_json)
        notif_resp["notificationId"] = f"<user-id>_{credential.credential_id}"
        notif_resp["filterValue"] = "Updated Fob"
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value=updated_resp)),
            Mock(json=Mock(return_value=notif_resp)),
        ]
        credential.save()
        mock_auth.request.assert_has_calls(
            [
                call(
                    "post",
                    "devices/__wifi_uuid__/commands",
                    json={
                        "data": {
                            "fobId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                            "friendlyName": "Updated Fob",
                            "disabled": 0,
                            "credential": "0102030405060708",
                            "credentialLength": 16,
                            "credType": 0,
                            "notificationEnabled": True,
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
                        },
                        "name": "updatefob",
                    },
                ),
                call(
                    "post",
                    "notifications",
                    params={"deviceId": "__wifi_uuid__"},
                    json={
                        "notificationId": "<user-id>_a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                        "devicetypeId": "be489wifi",
                        "notificationDefinitionId": "onunlockstateaction",
                        "active": True,
                        "filterValue": "Updated Fob",
                    },
                ),
            ]
        )
        assert credential._notification is not None
        assert credential._notification.active is True

    def test_save_updates_existing_notification(
        self,
        mock_auth: Mock,
        wifi_device: Device,
        credential: Credential,
        notification: Notification,
        notification_json: dict[str, Any],
    ) -> None:
        notif_id = f"<user-id>_{credential.credential_id}"
        notification.notification_id = notif_id
        notification.device_type = wifi_device.device_type
        credential._notification = notification
        credential.notify_on_use = False
        notif_resp = deepcopy(notification_json)
        notif_resp["notificationId"] = notif_id
        notif_resp["active"] = False
        mock_auth.request.side_effect = [
            Mock(json=Mock(return_value={})),
            Mock(json=Mock(return_value=notif_resp)),
        ]
        credential.save()
        mock_auth.request.assert_has_calls(
            [
                call(
                    "post",
                    "devices/__wifi_uuid__/commands",
                    json={"data": credential.to_json(), "name": "updatefob"},
                ),
                call(
                    "put",
                    f"notifications/{notif_id}",
                    json={
                        "notificationId": notif_id,
                        "devicetypeId": "be489wifi",
                        "notificationDefinitionId": "onunlockstateaction",
                        "active": False,
                        "filterValue": "Front Fob",
                    },
                ),
            ]
        )
        assert notification.active is False

    def test_delete(self, mock_auth: Mock, credential_json: dict[str, Any]) -> None:
        with pytest.raises(NotAuthenticatedError):
            Credential().delete()

        mock_device = create_autospec(Device, spec_set=True, device_id="__wifi_uuid__")
        cred = Credential.from_json(mock_auth, credential_json, mock_device)
        cred.credential_id = None
        with pytest.raises(ValueError, match="credential_id"):
            cred.delete()

        cred = Credential.from_json(mock_auth, credential_json, mock_device)
        mock_notification = create_autospec(Notification, spec_set=True)
        cred._notification = mock_notification
        cred.delete()
        mock_device.send_command.assert_called_once_with(
            "deletefob", {"fobId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890"}
        )
        mock_notification.delete.assert_called_once_with()
        assert cred._auth is None
        assert cred._json == {}
        assert cred._device is None
        assert cred._notification is None
        assert cred.credential_id is None
        assert cred.disabled is True

    def test_delete_ignores_404_notification(
        self, mock_auth: Mock, credential_json: dict[str, Any]
    ) -> None:
        mock_device = create_autospec(Device, spec_set=True, device_id="__wifi_uuid__")
        cred = Credential.from_json(mock_auth, credential_json, mock_device)
        mock_notification = create_autospec(Notification, spec_set=True)
        mock_notification.delete.side_effect = UnknownError("gone", status_code=404)
        cred._notification = mock_notification
        cred.delete()
        assert cred.credential_id is None

    def test_delete_reraises_non_404_notification_error(
        self, mock_auth: Mock, credential_json: dict[str, Any]
    ) -> None:
        mock_device = create_autospec(Device, spec_set=True, device_id="__wifi_uuid__")
        cred = Credential.from_json(mock_auth, credential_json, mock_device)
        mock_notification = create_autospec(Notification, spec_set=True)
        mock_notification.delete.side_effect = UnknownError("boom", status_code=500)
        cred._notification = mock_notification
        with pytest.raises(UnknownError, match="boom"):
            cred.delete()

    def test_delete_without_notification(
        self, mock_auth: Mock, credential_json: dict[str, Any]
    ) -> None:
        mock_device = create_autospec(Device, spec_set=True, device_id="__wifi_uuid__")
        cred = Credential.from_json(mock_auth, credential_json, mock_device)
        assert cred._notification is None
        cred.delete()
        mock_device.send_command.assert_called_once_with(
            "deletefob", {"fobId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890"}
        )
        assert cred.credential_id is None

    def test_save_command_error(
        self, mock_auth: Mock, credential_json: dict[str, Any]
    ) -> None:
        mock_device = create_autospec(Device, spec_set=True, device_id="__wifi_uuid__")
        mock_device.send_command.return_value = Mock(
            json=Mock(
                return_value={
                    "result": None,
                    "error": {"statusCode": 400, "message": "Invalid fob"},
                }
            )
        )
        cred = Credential.from_json(mock_auth, credential_json, mock_device)
        with pytest.raises(UnknownError, match="Invalid fob") as exc_info:
            cred.save()
        assert exc_info.value.status_code == 400

    def test_delete_command_error(
        self, mock_auth: Mock, credential_json: dict[str, Any]
    ) -> None:
        mock_device = create_autospec(Device, spec_set=True, device_id="__wifi_uuid__")
        mock_device.send_command.return_value = Mock(
            json=Mock(
                return_value={
                    "result": None,
                    "error": {"statusCode": 500, "message": "Delete fob failed"},
                }
            )
        )
        cred = Credential.from_json(mock_auth, credential_json, mock_device)
        with pytest.raises(UnknownError, match="Delete fob failed") as exc_info:
            cred.delete()
        assert exc_info.value.status_code == 500


class TestCredentialMatching:
    def test_find_credential_by_id_case_and_hyphen_insensitive(
        self, credential: Credential
    ) -> None:
        other = Credential(credential_id="dead-beef", name="Other")
        creds = [other, credential]
        assert (
            find_credential_by_id("A1B2C3D4E5F67890ABCDEF1234567890", creds)
            is credential
        )
        assert (
            find_credential_by_id("A1B2C3D4-E5F6-7890-ABCD-EF1234567890", creds)
            is credential
        )
        assert find_credential_by_id("missing", creds) is None
        assert find_credential_by_id(None, creds) is None
        assert find_credential_by_id("deadbeef", []) is None
        assert find_credential_by_id("deadbeef", None) is None

    def test_match_credential_for_log(self, credential: Credential) -> None:
        now = datetime(2023, 3, 1, 17, 26, 47, tzinfo=UTC)
        log = LockLog(
            created_at=now,
            message="Unlocked by key fob",
            event_code=75,
            fob_id="A1B2C3D4E5F67890ABCDEF1234567890",
        )
        assert match_credential_for_log(log, [credential]) is credential

        # Fallback to access_code_id on key fob event when fob_id is None.
        fallback_log = LockLog(
            created_at=now,
            message="Locked by key fob",
            event_code=74,
            access_code_id="A1B2C3D4-E5F6-7890-ABCD-EF1234567890",
        )
        assert match_credential_for_log(fallback_log, [credential]) is credential

        # Non-fob event does NOT fall back to access_code_id.
        keypad_log = LockLog(
            created_at=now,
            message="Unlocked by keypad",
            event_code=2,
            access_code_id="a1b2c3d4-e5f6-7890-abcd-ef1234567890",
        )
        assert match_credential_for_log(keypad_log, [credential]) is None
