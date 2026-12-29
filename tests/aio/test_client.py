"""Tests for the asynchronous API client."""

from copy import deepcopy
from dataclasses import replace
import threading
from typing import Any
from unittest import mock

import aiohttp
import pytest

from pyschlage import request
from pyschlage.aio.bridge import Bridge
from pyschlage.aio.client import Schlage, connect
from pyschlage.aio.code import AccessCode, NewAccessCode
from pyschlage.aio.credential import Credential
from pyschlage.aio.invitation import Invitation
from pyschlage.aio.lock import Lock
from pyschlage.aio.notification import Notification
from pyschlage.device import AlarmMode
from pyschlage.exceptions import NotAuthorizedError, UnknownError
from pyschlage.lock import LockSchedule, LockStateMetadata
from pyschlage.log import KEYPAD_DISABLED_INVALID_CODE
from pyschlage.notification import ON_BATTERY_LOW, ON_UNLOCK_ACTION
from pyschlage.request import Request

USER_ID = "<user-id>"


class FakeTransport:
    """A Transport that records requests and serves canned responses."""

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.responses: list[Any] = []

    def returns(self, *responses: Any) -> None:
        self.responses = list(responses)

    async def send(self, req: Request) -> Any:
        self.requests.append(req)
        response = self.responses.pop(0) if self.responses else None
        if isinstance(response, Exception):
            raise response
        return response

    @property
    def request(self) -> Request:
        assert len(self.requests) == 1
        return self.requests[0]


@pytest.fixture
def transport() -> FakeTransport:
    return FakeTransport()


@pytest.fixture
def schlage(transport: FakeTransport) -> Schlage:
    return Schlage(transport, USER_ID)


@pytest.fixture
def wifi_lock_snapshot(wifi_lock_json: dict[str, Any]) -> Lock:
    return Lock.from_json(wifi_lock_json)


@pytest.fixture
def ble_lock_snapshot(ble_lock_json: dict[str, Any]) -> Lock:
    return Lock.from_json(ble_lock_json)


@pytest.fixture
def access_code_snapshot(access_code_json: dict[str, Any]) -> AccessCode:
    return AccessCode.from_json(
        access_code_json, device_id="__wifi_uuid__", device_type="be489wifi"
    )


class TestConstruction:
    async def test_from_transport(self, transport: FakeTransport) -> None:
        transport.returns({"identityId": USER_ID})
        schlage = await Schlage.from_transport(transport)
        assert schlage.user_id == USER_ID
        assert transport.request == request.get_current_user()

    async def test_authenticate_with_given_session(
        self, transport: FakeTransport
    ) -> None:
        transport.returns({"identityId": USER_ID})
        session = mock.AsyncMock()
        with (
            mock.patch("pyschlage.aio.client.Auth"),
            mock.patch("pyschlage.aio.client.AiohttpTransport", return_value=transport),
        ):
            schlage = await Schlage.authenticate("user", "pass", session=session)
        assert schlage.user_id == USER_ID
        # We did not make the session, so closing the client does not close it.
        await schlage.close()
        session.close.assert_not_called()

    async def test_authenticate_builds_auth_off_the_event_loop(
        self, transport: FakeTransport
    ) -> None:
        # The Cognito client of Auth reads botocore data files when it is made.
        threads = []

        def fake_auth(*args: Any) -> mock.Mock:
            threads.append(threading.current_thread())
            return mock.Mock()

        transport.returns({"identityId": USER_ID})
        with (
            mock.patch("pyschlage.aio.client.Auth", side_effect=fake_auth),
            mock.patch("pyschlage.aio.client.AiohttpTransport", return_value=transport),
        ):
            await Schlage.authenticate("user", "pass", session=mock.AsyncMock())
        assert threads
        assert threads[0] is not threading.main_thread()

    async def test_authenticate_owns_the_session_it_creates(
        self, transport: FakeTransport
    ) -> None:
        transport.returns({"identityId": USER_ID})
        session = mock.AsyncMock()
        with (
            mock.patch("pyschlage.aio.client.Auth"),
            mock.patch("pyschlage.aio.client.AiohttpTransport", return_value=transport),
            mock.patch("aiohttp.ClientSession", return_value=session),
        ):
            schlage = await Schlage.authenticate("user", "pass")
        await schlage.close()
        session.close.assert_awaited_once()
        # A second close is safe.
        await schlage.close()
        session.close.assert_awaited_once()

    async def test_authenticate_closes_its_session_on_failure(self) -> None:
        session = mock.AsyncMock()
        with (
            mock.patch("pyschlage.aio.client.Auth"),
            mock.patch("pyschlage.aio.client.AiohttpTransport"),
            mock.patch("aiohttp.ClientSession", return_value=session),
            mock.patch.object(
                Schlage, "_fetch_user_id", side_effect=RuntimeError("boom")
            ),
            pytest.raises(RuntimeError),
        ):
            await Schlage.authenticate("user", "pass")
        session.close.assert_awaited_once()

    async def test_authenticate_leaves_a_given_session_open_on_failure(self) -> None:
        session = mock.AsyncMock()
        with (
            mock.patch("pyschlage.aio.client.Auth"),
            mock.patch("pyschlage.aio.client.AiohttpTransport"),
            mock.patch.object(
                Schlage, "_fetch_user_id", side_effect=RuntimeError("boom")
            ),
            pytest.raises(RuntimeError),
        ):
            await Schlage.authenticate("user", "pass", session=session)
        session.close.assert_not_called()

    async def test_async_context_manager(self, transport: FakeTransport) -> None:
        session = mock.AsyncMock()
        async with Schlage(transport, USER_ID, _owned_session=session) as schlage:
            assert schlage.user_id == USER_ID
        session.close.assert_awaited_once()

    @pytest.mark.parametrize("timeout", [None, aiohttp.ClientTimeout(total=5)])
    async def test_connect_passes_its_timeout_to_the_transport(
        self, transport: FakeTransport, timeout: aiohttp.ClientTimeout | None
    ) -> None:
        transport.returns({"identityId": USER_ID})
        with (
            mock.patch("pyschlage.aio.client.Auth"),
            mock.patch(
                "pyschlage.aio.client.AiohttpTransport", return_value=transport
            ) as transport_cls,
        ):
            async with connect(
                "user", "pass", session=mock.AsyncMock(), timeout=timeout
            ):
                pass
        assert transport_cls.call_args.kwargs["timeout"] is timeout

    async def test_authenticate_keeps_the_default_timeout(
        self, transport: FakeTransport
    ) -> None:
        transport.returns({"identityId": USER_ID})
        with (
            mock.patch("pyschlage.aio.client.Auth"),
            mock.patch(
                "pyschlage.aio.client.AiohttpTransport", return_value=transport
            ) as transport_cls,
        ):
            await Schlage.authenticate("user", "pass", session=mock.AsyncMock())
        assert transport_cls.call_args.kwargs["timeout"] == aiohttp.ClientTimeout(
            total=60
        )

    async def test_connect(self, transport: FakeTransport) -> None:
        transport.returns({"identityId": USER_ID})
        session = mock.AsyncMock()
        with (
            mock.patch("pyschlage.aio.client.Auth"),
            mock.patch("pyschlage.aio.client.AiohttpTransport", return_value=transport),
            mock.patch("aiohttp.ClientSession", return_value=session),
        ):
            async with connect("user", "pass") as schlage:
                assert schlage.user_id == USER_ID
        session.close.assert_awaited_once()


class TestLocks:
    async def test_get_locks(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
    ) -> None:
        transport.returns([wifi_lock_json])
        locks = await schlage.get_locks()
        assert locks == [Lock.from_json(wifi_lock_json)]
        assert transport.request == request.get_locks()

    async def test_get_lock(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
    ) -> None:
        transport.returns(wifi_lock_json)
        lock = await schlage.get_lock("__wifi_uuid__")
        assert lock.device_id == "__wifi_uuid__"
        assert transport.request == request.get_lock("__wifi_uuid__")

    async def test_get_lock_accepts_a_snapshot(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(wifi_lock_json)
        await schlage.get_lock(wifi_lock_snapshot)
        assert transport.request == request.get_lock("__wifi_uuid__")

    async def test_get_lock_keeps_who_changed_it_across_a_poll(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        before = wifi_lock_snapshot.lock_state_metadata
        assert before is not None and before.action_type != "deepQuery"
        wifi_lock_json["attributes"]["lockStateMetadata"] = {
            "actionType": "deepQuery",
            "UUID": None,
            "name": None,
        }
        transport.returns(wifi_lock_json)
        lock = await schlage.get_lock(wifi_lock_snapshot)
        assert lock.lock_state_metadata == before
        assert lock.last_changed_by() == wifi_lock_snapshot.last_changed_by()

    async def test_get_lock_by_id_takes_the_poll_as_reported(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
    ) -> None:
        # With only an id, there is no previous state to keep.
        wifi_lock_json["attributes"]["lockStateMetadata"] = {
            "actionType": "deepQuery",
            "UUID": None,
            "name": None,
        }
        transport.returns(wifi_lock_json)
        lock = await schlage.get_lock("__wifi_uuid__")
        assert lock.lock_state_metadata == LockStateMetadata(
            action_type="deepQuery", uuid=None, name=None
        )
        assert lock.last_changed_by() is None

    async def test_settings_write_keeps_who_changed_it_across_a_poll(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        before = wifi_lock_snapshot.lock_state_metadata
        wifi_lock_json["attributes"]["lockStateMetadata"] = {
            "actionType": "deepQuery",
            "UUID": None,
            "name": None,
        }
        transport.returns(wifi_lock_json)
        lock = await schlage.set_beeper(wifi_lock_snapshot, True)
        assert lock.lock_state_metadata == before

    async def test_get_users(
        self, schlage: Schlage, transport: FakeTransport, lock_users_json: list[dict]
    ) -> None:
        transport.returns(lock_users_json)
        users = await schlage.get_users()
        assert [u.user_id for u in users] == ["user-uuid", "foo-bar-uuid"]
        assert transport.request == request.get_users()


class TestMintCat:
    async def test_mint_cat(
        self, schlage: Schlage, transport: FakeTransport, wifi_lock_snapshot: Lock
    ) -> None:
        transport.returns({"CAT": "cafe"})
        assert await schlage.mint_cat(wifi_lock_snapshot, "0a1b2c") == "cafe"
        assert transport.request == request.mint_cat(
            wifi_lock_snapshot.device_id, "0a1b2c"
        )


class TestLockState:
    async def test_set_locked_wifi(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        wifi_lock_json["attributes"]["lockState"] = 0
        transport.returns(wifi_lock_json)
        lock = await schlage.set_locked(wifi_lock_snapshot, False)
        assert lock.is_locked is False
        assert transport.request == request.put_lock_attributes(
            "__wifi_uuid__", {"lockState": 0}
        )

    async def test_set_locked_bridge(
        self, schlage: Schlage, transport: FakeTransport, ble_lock_snapshot: Lock
    ) -> None:
        transport.returns(
            {"result": {"state": 0, "batteryLevel": 40, "alarmSelection": 0}}
        )
        lock = await schlage.set_locked(ble_lock_snapshot, False)
        # The snapshot has the state that the lock reported, not the requested state.
        assert lock.is_locked is False
        assert lock.is_jammed is False
        assert lock.battery_level == 40
        assert lock.alarm_mode == AlarmMode.DISABLED
        assert transport.request == request.change_lock_state(
            "__ble_uuid__", cat="abcdef", user_id=USER_ID, lock_state=0
        )

    async def test_set_locked_bridge_keeps_what_the_reply_omits(
        self, schlage: Schlage, transport: FakeTransport, ble_lock_snapshot: Lock
    ) -> None:
        transport.returns({"result": {}})
        lock = await schlage.set_locked(ble_lock_snapshot, False)
        assert lock == ble_lock_snapshot

    async def test_set_locked_bridge_failure_raises(
        self, schlage: Schlage, transport: FakeTransport, ble_lock_snapshot: Lock
    ) -> None:
        transport.returns(
            {"result": None, "error": {"message": "lock offline", "statusCode": 504}}
        )
        with pytest.raises(UnknownError, match="lock offline") as excinfo:
            await schlage.set_locked(ble_lock_snapshot, False)
        assert excinfo.value.status_code == 504

    @pytest.mark.parametrize("name", ["", "   ", "\t\n", None])
    async def test_set_name_rejects_blank(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        name: Any,
    ) -> None:
        with pytest.raises(ValueError, match="non-empty string"):
            await schlage.set_name(wifi_lock_snapshot, name)
        assert transport.requests == []

    async def test_set_name_full_response(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        updated_json = {**wifi_lock_json, "name": "Front Door"}
        transport.returns(updated_json)
        updated = await schlage.set_name(wifi_lock_snapshot, "  Front Door  ")
        assert transport.request == request.put_lock_name("__wifi_uuid__", "Front Door")
        assert updated.name == "Front Door"

    async def test_set_name_sparse_response_and_sense(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        ble_lock_snapshot: Lock,
    ) -> None:
        transport.returns({})
        updated = await schlage.set_name(ble_lock_snapshot, "Side Door")
        assert transport.request == request.put_lock_name("__ble_uuid__", "Side Door")
        assert updated.name == "Side Door"

    async def test_set_beeper(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(wifi_lock_json)
        await schlage.set_beeper(wifi_lock_snapshot, False)
        assert transport.request == request.put_lock_attributes(
            "__wifi_uuid__", {"beeperEnabled": 0}
        )

    async def test_set_lock_and_leave(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(wifi_lock_json)
        await schlage.set_lock_and_leave(wifi_lock_snapshot, True)
        assert transport.request == request.put_lock_attributes(
            "__wifi_uuid__", {"lockAndLeaveEnabled": 1}
        )

    async def test_set_auto_lock_time(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(wifi_lock_json)
        await schlage.set_auto_lock_time(wifi_lock_snapshot, 15)
        assert transport.request == request.put_lock_attributes(
            "__wifi_uuid__", {"autoLockTime": 15}
        )

    async def test_set_auto_lock_time_rejects_other_values(
        self, schlage: Schlage, transport: FakeTransport, wifi_lock_snapshot: Lock
    ) -> None:
        with pytest.raises(ValueError):
            await schlage.set_auto_lock_time(wifi_lock_snapshot, 17)
        assert transport.requests == []

    async def test_set_auto_lock_time_is_validated_per_model(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        # 300 seconds is an Encode Plus delay. Other models accept it, but an
        # Encode does not.
        with pytest.raises(ValueError, match="auto_lock_time must be one of"):
            await schlage.set_auto_lock_time(wifi_lock_snapshot, 300)
        assert transport.requests == []

        encode_plus = replace(wifi_lock_snapshot, device_type="be499wifi")
        transport.returns(wifi_lock_json)
        await schlage.set_auto_lock_time(encode_plus, 300)
        assert transport.request == request.put_lock_attributes(
            "__wifi_uuid__", {"autoLockTime": 300}
        )

    async def test_set_schedules(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        sched = LockSchedule(start_hour=21, start_minute=15)
        wifi_lock_json["attributes"]["scheduleParams"] = [
            {
                "scheduleNum": 1,
                "startHour": 21,
                "startMinute": 15,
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
        transport.returns(wifi_lock_json)
        updated = await schlage.set_schedules(wifi_lock_snapshot, [sched])
        assert updated.schedules == [sched]
        assert transport.request == request.put_lock_attributes(
            "__wifi_uuid__",
            {
                "scheduleLock": {
                    "maxSchedules": 2,
                    "scheduleParams": [
                        {
                            "scheduleNum": 1,
                            "startHour": 21,
                            "startMinute": 15,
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
                    ],
                }
            },
        )

    async def test_set_schedules_rejects_invalid_without_sending(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        sched = LockSchedule()
        with pytest.raises(ValueError, match="Duplicate enabled"):
            await schlage.set_schedules(wifi_lock_snapshot, [sched, LockSchedule()])
        assert transport.requests == []


class TestLogs:
    async def test_get_logs(
        self, schlage: Schlage, transport: FakeTransport, log_json: dict[str, Any]
    ) -> None:
        transport.returns([log_json])
        logs = await schlage.get_logs("__wifi_uuid__", limit=10, sort_desc=True)
        assert len(logs) == 1
        assert transport.request == request.get_logs(
            "__wifi_uuid__", limit=10, sort_desc=True
        )

    async def test_keypad_disabled(
        self, schlage: Schlage, transport: FakeTransport, log_json: dict[str, Any]
    ) -> None:
        transport.returns([log_json])
        assert not await schlage.keypad_disabled("__wifi_uuid__")

        log_json["message"]["eventCode"] = KEYPAD_DISABLED_INVALID_CODE
        transport.returns([log_json])
        assert await schlage.keypad_disabled("__wifi_uuid__")


class TestAccessCodes:
    async def test_get_access_codes(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        transport.returns([notification_json], [access_code_json])
        codes = await schlage.get_access_codes(wifi_lock_snapshot)
        assert len(codes) == 1
        assert codes[0].access_code_id == "__access_code_uuid__"
        assert codes[0].device_type == "be489wifi"
        assert codes[0].notify_on_use
        assert transport.requests == [
            request.get_notifications("__wifi_uuid__"),
            request.get_access_codes("__wifi_uuid__", limit=100),
        ]

    async def test_get_access_codes_asks_for_the_lock_s_capacity(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        lock = replace(wifi_lock_snapshot, max_user_codes=30)
        transport.returns([], [])
        await schlage.get_access_codes(lock)
        assert transport.requests[1] == request.get_access_codes(
            "__wifi_uuid__", limit=30
        )

    async def test_get_access_codes_ignores_other_notifications(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        wrong_type = dict(notification_json, notificationDefinitionId=ON_BATTERY_LOW)
        wrong_user = dict(
            notification_json, notificationId="other-user___access_code_uuid__"
        )
        transport.returns([wrong_type, wrong_user], [access_code_json])
        codes = await schlage.get_access_codes(wifi_lock_snapshot)
        assert not codes[0].notify_on_use

    async def test_add_access_code(
        self, schlage: Schlage, transport: FakeTransport, wifi_lock_snapshot: Lock
    ) -> None:
        transport.returns({"accesscodeId": "__new_code__"}, None)
        new_code = NewAccessCode(name="New code", code="1234", notify_on_use=True)
        added = await schlage.add_access_code(wifi_lock_snapshot, new_code)

        assert added.access_code_id == "__new_code__"
        assert added.device_id == "__wifi_uuid__"
        assert added.device_type == "be489wifi"
        assert added.name == "New code"
        assert added.notify_on_use

        command, notification = transport.requests
        assert command == request.send_command(
            "__wifi_uuid__", request.ADD_ACCESS_CODE, new_code.to_json()
        )
        # A new code from the service has no notification yet. Thus, the client
        # makes a notification and does not update one.
        assert notification.method == "post"
        assert notification.json == {
            "notificationId": f"{USER_ID}___new_code__",
            "devicetypeId": "be489wifi",
            "notificationDefinitionId": ON_UNLOCK_ACTION,
            "active": True,
            "filterValue": "New code",
        }

    async def test_update_access_code(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_snapshot: AccessCode,
    ) -> None:
        renamed = replace(access_code_snapshot, name="Renamed")
        assert await schlage.update_access_code(renamed) == renamed

        command, notification = transport.requests
        assert command == request.send_command(
            "__wifi_uuid__", request.UPDATE_ACCESS_CODE, renamed.to_json()
        )
        assert notification.json is not None
        assert notification.json["filterValue"] == "Renamed"

    async def test_added_code_deletes_the_notification_it_created(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        notification_json: dict[str, Any],
    ) -> None:
        saved = dict(notification_json, notificationId=f"{USER_ID}___new_code__")
        transport.returns({"accesscodeId": "__new_code__"}, saved)
        new_code = NewAccessCode(name="New code", code="1234", notify_on_use=True)
        added = await schlage.add_access_code(wifi_lock_snapshot, new_code)

        transport.requests.clear()
        await schlage.delete_access_code(added)
        assert transport.requests[1] == request.delete_notification(
            f"{USER_ID}___new_code__"
        )

    async def test_updated_code_keeps_the_notification_it_created(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_snapshot: AccessCode,
        notification_json: dict[str, Any],
    ) -> None:
        # If a code has no notification, its first update makes one.
        transport.returns(None, notification_json)
        updated = await schlage.update_access_code(access_code_snapshot)
        assert transport.requests[1].method == "post"

        # That notification exists now. Thus, the next update changes it and
        # does not make it again, because the service would refuse that.
        transport.requests.clear()
        transport.returns(None, notification_json)
        await schlage.update_access_code(replace(updated, name="Renamed"))
        assert transport.requests[1].method == "put"

    async def test_update_access_code_updates_an_existing_notification(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        code = AccessCode.from_json(
            access_code_json,
            device_id="__wifi_uuid__",
            device_type="be489wifi",
            notification=Notification.from_json(notification_json),
        )
        await schlage.update_access_code(code)
        assert transport.requests[1].method == "put"

    async def test_notification_update_falls_back_to_create_on_404(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        code = AccessCode.from_json(
            access_code_json,
            device_id="__wifi_uuid__",
            device_type="be489wifi",
            notification=Notification.from_json(notification_json),
        )
        transport.returns(None, UnknownError("gone", status_code=404), None)
        await schlage.update_access_code(code)
        _, update, create = transport.requests
        assert update.method == "put"
        assert update.path == "notifications/<user-id>___access_code_uuid__"
        assert create.method == "post"
        assert create.path == "notifications"

    async def test_notification_create_replaces_a_stale_copy_on_409(
        self, schlage: Schlage, transport: FakeTransport, wifi_lock_snapshot: Lock
    ) -> None:
        transport.returns(
            {"accesscodeId": "__new_code__"},
            UnknownError("exists", status_code=409),
            None,
            None,
        )
        new_code = NewAccessCode(name="New code", code="1234", notify_on_use=True)
        await schlage.add_access_code(wifi_lock_snapshot, new_code)
        _, first, delete, second = transport.requests
        assert first.method == second.method == "post"
        assert first == second
        assert delete == request.delete_notification(f"{USER_ID}___new_code__")

    @pytest.mark.parametrize("status_code", [409, 500])
    async def test_notification_update_reraises_other_errors(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
        status_code: int,
    ) -> None:
        code = AccessCode.from_json(
            access_code_json,
            device_id="__wifi_uuid__",
            device_type="be489wifi",
            notification=Notification.from_json(notification_json),
        )
        transport.returns(None, UnknownError("boom", status_code=status_code))
        with pytest.raises(UnknownError, match="boom"):
            await schlage.update_access_code(code)
        assert len(transport.requests) == 2

    @pytest.mark.parametrize("status_code", [404, 500])
    async def test_notification_create_reraises_other_errors(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        status_code: int,
    ) -> None:
        transport.returns(
            {"accesscodeId": "__new_code__"},
            UnknownError("boom", status_code=status_code),
        )
        new_code = NewAccessCode(name="New code", code="1234", notify_on_use=True)
        with pytest.raises(UnknownError, match="boom"):
            await schlage.add_access_code(wifi_lock_snapshot, new_code)
        assert len(transport.requests) == 2

    async def test_delete_access_code(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_snapshot: AccessCode,
    ) -> None:
        await schlage.delete_access_code(access_code_snapshot)
        assert transport.requests == [
            request.send_command(
                "__wifi_uuid__",
                request.DELETE_ACCESS_CODE,
                access_code_snapshot.to_json(),
            )
        ]

    async def test_delete_access_code_deletes_its_notification(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        code = AccessCode.from_json(
            access_code_json,
            device_id="__wifi_uuid__",
            device_type="be489wifi",
            notification=Notification.from_json(notification_json),
        )
        await schlage.delete_access_code(code)
        assert transport.requests[1] == request.delete_notification(
            "<user-id>___access_code_uuid__"
        )

    async def test_delete_access_code_ignores_a_notification_already_gone(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        code = AccessCode.from_json(
            access_code_json,
            device_id="__wifi_uuid__",
            device_type="be489wifi",
            notification=Notification.from_json(notification_json),
        )
        transport.returns(None, UnknownError("gone", status_code=404))
        await schlage.delete_access_code(code)
        assert len(transport.requests) == 2

    async def test_delete_access_code_reraises_other_notification_errors(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        access_code_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        code = AccessCode.from_json(
            access_code_json,
            device_id="__wifi_uuid__",
            device_type="be489wifi",
            notification=Notification.from_json(notification_json),
        )
        transport.returns(None, UnknownError("boom", status_code=500))
        with pytest.raises(UnknownError, match="boom"):
            await schlage.delete_access_code(code)


class TestCredentials:
    async def test_get_credentials(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        credential_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        fob_id = credential_json["fobId"]
        fob_notif = dict(notification_json, notificationId=f"{USER_ID}_{fob_id}")
        transport.returns([fob_notif], [credential_json])
        creds = await schlage.get_credentials(wifi_lock_snapshot)
        assert len(creds) == 1
        assert creds[0].credential_id == fob_id
        assert creds[0].name == "Front Fob"
        assert creds[0].notify_on_use is True
        assert transport.requests == [
            request.get_notifications("__wifi_uuid__"),
            request.get_credentials("__wifi_uuid__", limit=250),
        ]

    async def test_update_credential_creates_notification(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        credential_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        cred = Credential.from_json(
            credential_json, device_id="__wifi_uuid__", device_type="gselentwifi"
        )
        updated = replace(cred, name="Renamed Fob", notify_on_use=True)
        updated_resp = dict(credential_json, fobId="server-returned-fob-id")
        notif_resp = dict(
            notification_json,
            notificationId=f"{USER_ID}_server-returned-fob-id",
            filterValue="Renamed Fob",
        )
        transport.returns(updated_resp, notif_resp)
        saved = await schlage.update_credential(updated)
        assert saved.name == "Renamed Fob"
        assert saved.credential_id == "server-returned-fob-id"
        assert saved._notification is not None
        assert saved._notification.filter_value == "Renamed Fob"
        assert transport.requests == [
            request.send_command(
                "__wifi_uuid__",
                request.UPDATE_FOB,
                updated.to_json(user_id=USER_ID),
            ),
            request.create_notification(
                "__wifi_uuid__",
                {
                    "notificationId": f"{USER_ID}_server-returned-fob-id",
                    "devicetypeId": "gselentwifi",
                    "notificationDefinitionId": ON_UNLOCK_ACTION,
                    "active": True,
                    "filterValue": "Renamed Fob",
                },
            ),
        ]

    async def test_update_credential_updates_existing_notification(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        credential_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        notif_id = f"{USER_ID}_{credential_json['fobId']}"
        notif = Notification.from_json(dict(notification_json, notificationId=notif_id))
        cred = Credential.from_json(
            credential_json,
            device_id="__wifi_uuid__",
            device_type="gselentwifi",
            notification=notif,
        )
        updated = replace(cred, notify_on_use=False)
        transport.returns(
            credential_json,
            dict(notification_json, notificationId=notif_id, active=False),
        )
        saved = await schlage.update_credential(updated)
        assert saved._notification is not None
        assert saved._notification.active is False
        assert transport.requests[1] == request.update_notification(
            notif_id,
            {
                "notificationId": notif_id,
                "devicetypeId": "gselentwifi",
                "notificationDefinitionId": ON_UNLOCK_ACTION,
                "active": False,
                "filterValue": "Front Fob",
            },
        )

    async def test_update_credential_requires_credential_id(
        self, schlage: Schlage, transport: FakeTransport
    ) -> None:
        cred = Credential(
            credential_id="", device_id="__wifi_uuid__", device_type="gselentwifi"
        )
        with pytest.raises(ValueError, match="not supported"):
            await schlage.update_credential(cred)
        assert transport.requests == []

    async def test_delete_credential(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        credential_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        notif_id = f"{USER_ID}_{credential_json['fobId']}"
        cred = Credential.from_json(
            credential_json,
            device_id="__wifi_uuid__",
            device_type="gselentwifi",
            notification=Notification.from_json(
                dict(notification_json, notificationId=notif_id)
            ),
        )
        await schlage.delete_credential(cred)
        assert transport.requests == [
            request.send_command(
                "__wifi_uuid__",
                request.DELETE_FOB,
                {"fobId": credential_json["fobId"]},
            ),
            request.delete_notification(notif_id),
        ]

    async def test_delete_credential_without_notification(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        credential_json: dict[str, Any],
    ) -> None:
        cred = Credential.from_json(
            credential_json, device_id="__wifi_uuid__", device_type="gselentwifi"
        )
        await schlage.delete_credential(cred)
        assert transport.requests == [
            request.send_command(
                "__wifi_uuid__",
                request.DELETE_FOB,
                {"fobId": credential_json["fobId"]},
            )
        ]

    async def test_delete_credential_ignores_404_notification(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        credential_json: dict[str, Any],
        notification_json: dict[str, Any],
    ) -> None:
        notif_id = f"{USER_ID}_{credential_json['fobId']}"
        cred = Credential.from_json(
            credential_json,
            device_id="__wifi_uuid__",
            device_type="gselentwifi",
            notification=Notification.from_json(
                dict(notification_json, notificationId=notif_id)
            ),
        )
        transport.returns(None, UnknownError("gone", status_code=404))
        await schlage.delete_credential(cred)
        assert len(transport.requests) == 2

    async def test_delete_credential_requires_credential_id(
        self, schlage: Schlage, transport: FakeTransport
    ) -> None:
        cred = Credential(
            credential_id="", device_id="__wifi_uuid__", device_type="gselentwifi"
        )
        with pytest.raises(ValueError, match="credential_id"):
            await schlage.delete_credential(cred)
        assert transport.requests == []

    async def test_delete_all_credentials(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        await schlage.delete_all_credentials(wifi_lock_snapshot)
        await schlage.delete_all_credentials("__other_uuid__")
        assert transport.requests == [
            request.send_command(
                "__wifi_uuid__", request.DELETE_ALL_FOBS, {"fobId": ""}
            ),
            request.send_command(
                "__other_uuid__", request.DELETE_ALL_FOBS, {"fobId": ""}
            ),
        ]

    async def test_delete_all_access_codes_wifi(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        await schlage.delete_all_access_codes(wifi_lock_snapshot)
        assert transport.request == request.delete_all_access_codes("__wifi_uuid__")

    async def test_delete_all_access_codes_sense_raises(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        ble_lock_snapshot: Lock,
    ) -> None:
        with pytest.raises(ValueError, match="WiFi locks"):
            await schlage.delete_all_access_codes(ble_lock_snapshot)
        assert transport.requests == []

    async def test_delete_all_access_codes_command_error(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.responses.append(
            {"error": {"statusCode": 500, "message": "Device offline"}}
        )
        with pytest.raises(UnknownError, match="Device offline") as exc_info:
            await schlage.delete_all_access_codes(wifi_lock_snapshot)
        assert exc_info.value.status_code == 500


class TestMaintenance:
    async def test_clear_logs_wifi(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        await schlage.clear_logs(wifi_lock_snapshot)
        assert transport.request == request.delete_logs("__wifi_uuid__")

    async def test_clear_logs_sense(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        ble_lock_snapshot: Lock,
    ) -> None:
        await schlage.clear_logs(ble_lock_snapshot)
        assert transport.request == request.clear_history(
            "__ble_uuid__", cat="abcdef", user_id=USER_ID
        )

    async def test_update_lock_datetime_sense(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        ble_lock_snapshot: Lock,
    ) -> None:
        await schlage.update_lock_datetime(ble_lock_snapshot)
        assert transport.request == request.update_lock_datetime(
            "__ble_uuid__", cat="abcdef", user_id=USER_ID
        )

    async def test_update_lock_datetime_wifi_raises(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        with pytest.raises(ValueError, match="bridged"):
            await schlage.update_lock_datetime(wifi_lock_snapshot)
        assert transport.requests == []

    async def test_ping_lock_reachable(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        assert await schlage.ping_lock(wifi_lock_snapshot) is True
        assert await schlage.ping_lock("__other_uuid__") is True
        assert transport.requests == [
            request.ping_lock("__wifi_uuid__"),
            request.ping_lock("__other_uuid__"),
        ]

    async def test_ping_lock_timeout_returns_false(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(UnknownError("Gateway Timeout", status_code=504))
        assert await schlage.ping_lock(wifi_lock_snapshot) is False

    @pytest.mark.parametrize("status_code", [401, 403, 500, None])
    async def test_ping_lock_propagates_non_504_unknown_error(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        status_code: int | None,
    ) -> None:
        transport.returns(UnknownError("boom", status_code=status_code))
        with pytest.raises(UnknownError, match="boom"):
            await schlage.ping_lock(wifi_lock_snapshot)

    async def test_ping_lock_propagates_not_authorized(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(NotAuthorizedError("denied"))
        with pytest.raises(NotAuthorizedError, match="denied"):
            await schlage.ping_lock(wifi_lock_snapshot)

    async def test_ping_bridge_reachable(
        self,
        schlage: Schlage,
        transport: FakeTransport,
    ) -> None:
        assert await schlage.ping_bridge("__bridge_uuid__") is True
        assert transport.request == request.ping_bridge("__bridge_uuid__")

    async def test_ping_bridge_timeout_returns_false(
        self,
        schlage: Schlage,
        transport: FakeTransport,
    ) -> None:
        transport.returns(UnknownError("Gateway Timeout", status_code=504))
        assert await schlage.ping_bridge("__bridge_uuid__") is False

    @pytest.mark.parametrize("status_code", [401, 403, 500, None])
    async def test_ping_bridge_propagates_non_504_unknown_error(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        status_code: int | None,
    ) -> None:
        transport.returns(UnknownError("boom", status_code=status_code))
        with pytest.raises(UnknownError, match="boom"):
            await schlage.ping_bridge("__bridge_uuid__")

    async def test_ping_bridge_propagates_not_authorized(
        self,
        schlage: Schlage,
        transport: FakeTransport,
    ) -> None:
        transport.returns(NotAuthorizedError("denied"))
        with pytest.raises(NotAuthorizedError, match="denied"):
            await schlage.ping_bridge("__bridge_uuid__")

    async def test_clear_logs_sense_command_error(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        ble_lock_snapshot: Lock,
    ) -> None:
        transport.returns(
            {"result": None, "error": {"statusCode": 500, "message": "Clear failed"}}
        )
        with pytest.raises(UnknownError, match="Clear failed") as exc:
            await schlage.clear_logs(ble_lock_snapshot)
        assert exc.value.status_code == 500

    async def test_update_lock_datetime_command_error(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        ble_lock_snapshot: Lock,
    ) -> None:
        transport.returns(
            {"result": None, "error": {"statusCode": 503, "message": "Bridge busy"}}
        )
        with pytest.raises(UnknownError, match="Bridge busy") as exc:
            await schlage.update_lock_datetime(ble_lock_snapshot)
        assert exc.value.status_code == 503

    async def test_ping_lock_command_error_504_returns_false(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(
            {"result": None, "error": {"statusCode": 504, "message": "Timeout"}}
        )
        assert await schlage.ping_lock(wifi_lock_snapshot) is False

    async def test_ping_lock_command_error_non_504_raises(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(
            {"result": None, "error": {"statusCode": 500, "message": "Ping failed"}}
        )
        with pytest.raises(UnknownError, match="Ping failed") as exc:
            await schlage.ping_lock(wifi_lock_snapshot)
        assert exc.value.status_code == 500

    async def test_ping_bridge_command_error_504_returns_false(
        self,
        schlage: Schlage,
        transport: FakeTransport,
    ) -> None:
        transport.returns(
            {"result": None, "error": {"statusCode": 504, "message": "Timeout"}}
        )
        assert await schlage.ping_bridge("__bridge_uuid__") is False

    async def test_ping_bridge_command_error_non_504_raises(
        self,
        schlage: Schlage,
        transport: FakeTransport,
    ) -> None:
        transport.returns(
            {"result": None, "error": {"statusCode": 500, "message": "Bridge error"}}
        )
        with pytest.raises(UnknownError, match="Bridge error") as exc:
            await schlage.ping_bridge("__bridge_uuid__")
        assert exc.value.status_code == 500

    async def test_access_code_command_errors(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        access_code_json: dict[str, Any],
    ) -> None:
        err = {"result": None, "error": {"statusCode": 409, "message": "Duplicate"}}
        code = AccessCode.from_json(
            access_code_json,
            device_id=wifi_lock_snapshot.device_id,
            device_type=wifi_lock_snapshot.device_type,
        )

        transport.returns(err)
        with pytest.raises(UnknownError, match="Duplicate") as exc:
            await schlage.add_access_code(
                wifi_lock_snapshot, NewAccessCode(name="Guest", code="1234")
            )
        assert exc.value.status_code == 409

        transport.returns(err)
        with pytest.raises(UnknownError, match="Duplicate"):
            await schlage.update_access_code(code)

        transport.returns(err)
        with pytest.raises(UnknownError, match="Duplicate"):
            await schlage.delete_access_code(code)

    async def test_credential_command_errors(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        credential_json: dict[str, Any],
    ) -> None:
        err = {"result": None, "error": {"statusCode": 500, "message": "Fob error"}}
        cred = Credential.from_json(
            credential_json,
            device_id=wifi_lock_snapshot.device_id,
            device_type=wifi_lock_snapshot.device_type,
        )

        transport.returns(err)
        with pytest.raises(UnknownError, match="Fob error") as exc:
            await schlage.update_credential(cred)
        assert exc.value.status_code == 500

        transport.returns(err)
        with pytest.raises(UnknownError, match="Fob error"):
            await schlage.delete_credential(cred)

        transport.returns(err)
        with pytest.raises(UnknownError, match="Fob error"):
            await schlage.delete_all_credentials(wifi_lock_snapshot)


class TestDualDoorAndBridge:
    async def test_set_dual_door_config(
        self,
        transport: FakeTransport,
        schlage: Schlage,
        wifi_lock_json: dict[str, Any],
    ) -> None:
        from pyschlage.aio import DualDoorConfig

        lock = Lock.from_json(wifi_lock_json)
        updated_json = {
            **wifi_lock_json,
            "attributes": {
                **wifi_lock_json["attributes"],
                "dualDoorComm": {
                    "pairingStatus": True,
                    "linkedDevMacAddr": "AA:BB:CC:DD:EE:FF",
                    "config": 5,
                },
            },
        }
        transport.returns(updated_json)

        updated = await schlage.set_dual_door_config(
            lock, unlock_together=True, lock_together=False, deadlock_together=True
        )

        assert transport.requests == [
            request.put_lock_attributes(
                "__wifi_uuid__", {"dualDoorComm": {"config": 5}}
            )
        ]
        assert updated.dual_door == DualDoorConfig(
            paired=True,
            linked_device_mac_address="AA:BB:CC:DD:EE:FF",
            unlock_together=True,
            lock_together=False,
            deadlock_together=True,
        )
        assert lock.dual_door is None

    async def test_set_dual_door_config_rejects_non_bool(
        self,
        transport: FakeTransport,
        schlage: Schlage,
        wifi_lock_json: dict[str, Any],
    ) -> None:
        lock = Lock.from_json(wifi_lock_json)

        with pytest.raises(TypeError, match="must be a bool"):
            await schlage.set_dual_door_config(
                lock,
                unlock_together=1,  # type: ignore[arg-type]
                lock_together=False,
                deadlock_together=False,
            )
        assert transport.requests == []

    async def test_link_lock_to_bridge(
        self,
        transport: FakeTransport,
        schlage: Schlage,
        ble_lock_json: dict[str, Any],
    ) -> None:
        lock = Lock.from_json(ble_lock_json)
        transport.returns({"result": {"status": "ok"}})

        await schlage.link_lock_to_bridge("__bridge_uuid__", lock)

        assert transport.requests == [
            request.link_lock(
                "__bridge_uuid__",
                device_id="__ble_uuid__",
                device_type="be479",
                mac_address="EA:10:CA:87:19:F6",
                cat="abcdef",
                sat="ghijkl",
                user_id="user-uuid",
            )
        ]

    async def test_link_lock_to_bridge_error_response(
        self,
        transport: FakeTransport,
        schlage: Schlage,
        ble_lock_json: dict[str, Any],
    ) -> None:
        lock = Lock.from_json(ble_lock_json)
        transport.returns({"error": {"statusCode": 400, "message": "Invalid bridge"}})

        with pytest.raises(UnknownError, match="Invalid bridge") as exc:
            await schlage.link_lock_to_bridge("__bridge_uuid__", lock)
        assert exc.value.status_code == 400

    async def test_unlink_lock_from_bridge(
        self,
        transport: FakeTransport,
        schlage: Schlage,
        ble_lock_json: dict[str, Any],
    ) -> None:
        ble_lock_json["users"] = []
        lock = Lock.from_json(ble_lock_json)
        transport.returns({"result": {}})

        await schlage.unlink_lock_from_bridge("__bridge_uuid__", lock)

        assert transport.requests == [
            request.unlink_lock(
                "__bridge_uuid__",
                device_id="__ble_uuid__",
                device_type="be479",
                mac_address="EA:10:CA:87:19:F6",
                user_id=USER_ID,
            )
        ]


class TestAsyncCommandsAndFirmware:
    async def test_send_async_command(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(
            {
                "id": "cmd-1",
                "deviceId": "__wifi_uuid__",
                "name": "pinglock",
                "userId": USER_ID,
            },
            {"id": "cmd-2"},
        )
        resp1 = await schlage.send_async_command(wifi_lock_snapshot, "pinglock")
        resp2 = await schlage.send_async_command("__other_uuid__", "custom", {"a": 1})
        assert resp1.command_id == "cmd-1"
        assert resp1.device_id == "__wifi_uuid__"
        assert resp2.command_id == "cmd-2"
        assert transport.requests == [
            request.send_async_command("__wifi_uuid__", "pinglock"),
            request.send_async_command("__other_uuid__", "custom", {"a": 1}),
        ]

    async def test_get_command_status(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        expected = {"commandId": "cmd-1", "deviceId": "__wifi_uuid__", "name": "x"}
        transport.returns(expected, expected, None)
        assert (
            await schlage.get_command_status(wifi_lock_snapshot, " cmd-1 ") == expected
        )
        assert await schlage.get_command_status("__other_uuid__", "cmd-1") == expected
        assert await schlage.get_command_status("__other_uuid__", "cmd-2") == {}
        assert transport.requests == [
            request.get_command_status("__wifi_uuid__", "cmd-1"),
            request.get_command_status("__other_uuid__", "cmd-1"),
            request.get_command_status("__other_uuid__", "cmd-2"),
        ]

    @pytest.mark.parametrize("command_id", ["", "   ", None, 123])
    async def test_get_command_status_invalid_id(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        command_id: Any,
    ) -> None:
        with pytest.raises(ValueError, match="command_id"):
            await schlage.get_command_status("__wifi_uuid__", command_id)
        assert transport.requests == []

    async def test_get_available_firmware(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        old_lock = replace(
            wifi_lock_snapshot, device_type="be489wifi", firmware_version="9.0.0"
        )
        new_lock = replace(
            wifi_lock_snapshot,
            device_type="be489wifi",
            firmware_version="11.00.000000",
        )
        transport.returns(
            [
                {
                    "version": "11.00.000000",
                    "name": "v11",
                    "description": "notes",
                    "deviceType": "be489wifi",
                    "isPublic": True,
                    "extendedVersion": "O",
                    "links": [{"rel": "self", "href": "https://example.test/v11"}],
                }
            ],
            [],
        )
        firmwares = await schlage.get_available_firmware(old_lock)
        assert len(firmwares) == 1
        assert firmwares[0].version == "11.00.000000"
        assert firmwares[0].url == "https://example.test/v11"
        assert await schlage.get_available_firmware(new_lock) == []
        assert transport.requests == [
            request.get_available_firmware("be489wifi", sni=0),
            request.get_available_firmware("be489wifi", sni=1),
        ]

    @pytest.mark.parametrize(
        ("delay_update", "expected_delay"), [(False, 0), (True, 1)]
    )
    async def test_update_lock_firmware(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        delay_update: bool,
        expected_delay: int,
    ) -> None:
        transport.returns({"id": "fw-1", "name": "updatelockfirmware"})
        resp = await schlage.update_lock_firmware(
            wifi_lock_snapshot,
            "https://example.test/fw.bin",
            delay_update=delay_update,
        )
        assert resp.command_id == "fw-1"
        assert transport.request == request.Request(
            "post",
            "devices/__wifi_uuid__/commands",
            params={"async": "true"},
            json={
                "data": {
                    "userId": USER_ID,
                    "firmwareVersionURL": "https://example.test/fw.bin",
                    "delayUpdate": expected_delay,
                },
                "name": "updatelockfirmware",
            },
        )

    async def test_update_lock_firmware_validation(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        with pytest.raises(ValueError, match="firmware_url"):
            await schlage.update_lock_firmware(wifi_lock_snapshot, "")
        with pytest.raises(TypeError, match="delay_update"):
            await schlage.update_lock_firmware(
                wifi_lock_snapshot,
                "https://example.test/fw.bin",
                delay_update=1,  # type: ignore[arg-type]
            )
        assert transport.requests == []


class TestSharingAndUsers:
    def test_lock_role_snapshot(self, wifi_lock_snapshot: Lock) -> None:
        assert wifi_lock_snapshot.role == "owner"

    async def test_get_invitations(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        invitation_json: dict[str, Any],
    ) -> None:
        other = dict(invitation_json, inviteId="invite-other", deviceId="__other__")
        transport.returns(
            [invitation_json, other],
            [invitation_json, other],
            [invitation_json, other],
        )

        all_invites = await schlage.get_invitations()
        assert len(all_invites) == 2

        by_str = await schlage.get_invitations(device_id="__wifi_uuid__")
        assert len(by_str) == 1
        assert by_str[0].invite_id == "invite-uuid-1"

        by_lock = await schlage.get_invitations(wifi_lock_snapshot)
        assert len(by_lock) == 1
        assert by_lock[0].invite_id == "invite-uuid-1"

        assert transport.requests == [
            request.get_invitations(),
            request.get_invitations(),
            request.get_invitations(),
        ]

    async def test_create_invitation(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
        invitation_json: dict[str, Any],
    ) -> None:
        transport.returns(invitation_json, invitation_json)

        inv1 = await schlage.create_invitation(wifi_lock_snapshot, "Alice")
        inv2 = await schlage.create_invitation(
            "__wifi_uuid__", "Alice", access_level="ADMIN"
        )
        assert inv1.invite_id == "invite-uuid-1"
        assert inv2.invite_id == "invite-uuid-1"
        assert transport.requests == [
            request.create_invitation(
                {
                    "name": "Alice",
                    "inviteId": "",
                    "token": "",
                    "deviceId": "__wifi_uuid__",
                    "accessLevel": "guest",
                    "state": "",
                    "expiresAt": "",
                    "created": "",
                    "lastUpdated": "",
                }
            ),
            request.create_invitation(
                {
                    "name": "Alice",
                    "inviteId": "",
                    "token": "",
                    "deviceId": "__wifi_uuid__",
                    "accessLevel": "admin",
                    "state": "",
                    "expiresAt": "",
                    "created": "",
                    "lastUpdated": "",
                }
            ),
        ]

    async def test_delete_invitation(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        invitation_json: dict[str, Any],
    ) -> None:
        inv = Invitation.from_json(invitation_json)
        await schlage.delete_invitation("invite-uuid-1")
        await schlage.delete_invitation(inv)
        assert transport.requests == [
            request.delete_invitation("invite-uuid-1"),
            request.delete_invitation("invite-uuid-1"),
        ]

    @pytest.mark.parametrize("bad", ["", "   ", Invitation(invite_id=None)])
    async def test_delete_invitation_invalid(
        self, schlage: Schlage, transport: FakeTransport, bad: Any
    ) -> None:
        with pytest.raises(ValueError, match="invite_id"):
            await schlage.delete_invitation(bad)
        assert transport.requests == []

    async def test_accept_invitation(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        lock_json: dict[str, Any],
    ) -> None:
        transport.returns(lock_json)
        lock = await schlage.accept_invitation("  secret-invite-token  ")
        assert isinstance(lock, Lock)
        assert lock.device_id == lock_json["deviceId"]
        assert lock.name == lock_json["name"]
        assert transport.requests == [request.accept_invitation("secret-invite-token")]

    @pytest.mark.parametrize("bad_token", ["", "   ", None, 123])
    async def test_accept_invitation_invalid(
        self, schlage: Schlage, transport: FakeTransport, bad_token: Any
    ) -> None:
        with pytest.raises(ValueError, match="token"):
            await schlage.accept_invitation(bad_token)
        assert transport.requests == []

    async def test_accept_invitation_sparse_response_fetches_lock(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        lock_json: dict[str, Any],
    ) -> None:
        transport.returns({"deviceId": "__wifi_uuid__"}, lock_json)
        lock = await schlage.accept_invitation("secret-invite-token")
        assert isinstance(lock, Lock)
        assert lock.device_id == "__wifi_uuid__"
        assert lock.name == lock_json["name"]
        assert transport.requests == [
            request.accept_invitation("secret-invite-token"),
            request.get_lock("__wifi_uuid__"),
        ]

    @pytest.mark.parametrize("bad_body", [None, "ok", [], {}, {"deviceId": "   "}])
    async def test_accept_invitation_unexpected_response(
        self, schlage: Schlage, transport: FakeTransport, bad_body: Any
    ) -> None:
        transport.returns(bad_body)
        with pytest.raises(
            UnknownError, match="Unexpected response accepting invitation"
        ):
            await schlage.accept_invitation("secret-invite-token")


class TestBridges:
    async def test_get_bridges(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        bridge_json: dict[str, Any],
    ) -> None:
        transport.returns([bridge_json])
        bridges = await schlage.get_bridges()
        assert len(bridges) == 1
        assert isinstance(bridges[0], Bridge)
        assert bridges[0].device_id == "__bridge_uuid__"
        assert bridges[0].name == "Hallway Bridge"
        assert transport.requests == [request.get_bridges()]

    async def test_get_bridge(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        bridge_json: dict[str, Any],
    ) -> None:
        snap = Bridge.from_json(bridge_json)
        transport.returns(bridge_json, bridge_json)
        b1 = await schlage.get_bridge("__bridge_uuid__")
        b2 = await schlage.get_bridge(snap)
        assert b1 == snap
        assert b2 == snap
        assert transport.requests == [
            request.get_bridge("__bridge_uuid__"),
            request.get_bridge("__bridge_uuid__"),
        ]

    async def test_set_bridge_name_full_response(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        bridge_json: dict[str, Any],
    ) -> None:
        updated = dict(bridge_json, name="Garage Bridge")
        transport.returns(updated)
        result = await schlage.set_bridge_name("__bridge_uuid__", "  Garage Bridge  ")
        assert result.name == "Garage Bridge"
        assert transport.requests == [
            request.put_bridge_name("__bridge_uuid__", "Garage Bridge")
        ]

    async def test_set_bridge_name_sparse_response_with_snapshot(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        bridge_json: dict[str, Any],
    ) -> None:
        snap = Bridge.from_json(bridge_json)
        transport.returns({"deviceId": "__bridge_uuid__", "name": "Garage Bridge"})
        result = await schlage.set_bridge_name(snap, "Garage Bridge")
        assert result.name == "Garage Bridge"
        assert result.device_id == "__bridge_uuid__"
        assert result.firmware_version == "01.02.03"
        assert result.serial_number == "BR400-SN-1"
        assert "user-uuid" in result.users
        assert transport.requests == [
            request.put_bridge_name("__bridge_uuid__", "Garage Bridge")
        ]

    async def test_set_bridge_name_sparse_response_with_id_fetches(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        bridge_json: dict[str, Any],
    ) -> None:
        updated = dict(bridge_json, name="Garage Bridge")
        transport.returns({}, updated)
        result = await schlage.set_bridge_name("__bridge_uuid__", "Garage Bridge")
        assert result.name == "Garage Bridge"
        assert transport.requests == [
            request.put_bridge_name("__bridge_uuid__", "Garage Bridge"),
            request.get_bridge("__bridge_uuid__"),
        ]

    async def test_set_bridge_name_validation(
        self, schlage: Schlage, transport: FakeTransport
    ) -> None:
        with pytest.raises(ValueError, match="bridge_device_id"):
            await schlage.set_bridge_name("   ", "Garage")
        with pytest.raises(ValueError, match="name"):
            await schlage.set_bridge_name("__bridge_uuid__", "   ")
        assert transport.requests == []

    async def test_update_bridge_firmware(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        bridge_json: dict[str, Any],
    ) -> None:
        snap = Bridge.from_json(bridge_json)
        transport.returns({"result": {}}, {"result": {}})
        await schlage.update_bridge_firmware(snap, " https://example.test/br400.bin ")
        await schlage.update_bridge_firmware(
            "__bridge_uuid__", "https://example.test/br400.bin"
        )
        assert transport.requests == [
            request.update_bridge_firmware(
                "__bridge_uuid__",
                user_id="user-uuid",
                firmware_url="https://example.test/br400.bin",
            ),
            request.update_bridge_firmware(
                "__bridge_uuid__",
                user_id="<user-id>",
                firmware_url="https://example.test/br400.bin",
            ),
        ]

    async def test_update_bridge_firmware_command_error(
        self, schlage: Schlage, transport: FakeTransport
    ) -> None:
        transport.returns({"error": {"statusCode": 400, "message": "bad url"}})
        with pytest.raises(UnknownError, match="bad url"):
            await schlage.update_bridge_firmware(
                "__bridge_uuid__", "https://example.test/br400.bin"
            )

    async def test_ping_bridge_with_snapshot(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        bridge_json: dict[str, Any],
    ) -> None:
        snap = Bridge.from_json(bridge_json)
        transport.returns({})
        assert await schlage.ping_bridge(snap) is True
        assert transport.requests == [request.ping_bridge("__bridge_uuid__")]

    async def test_get_available_firmware_for_bridge(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        bridge_json: dict[str, Any],
    ) -> None:
        snap = Bridge.from_json(bridge_json)
        transport.returns(
            [
                {
                    "version": "01.03.00",
                    "deviceType": "sensegateway",
                    "links": [{"rel": "self", "href": "https://example.test/br.bin"}],
                }
            ]
        )
        releases = await schlage.get_available_firmware(snap)
        assert len(releases) == 1
        assert releases[0].version == "01.03.00"
        assert transport.requests == [
            request.get_available_firmware("sensegateway", sni=1)
        ]

    async def test_update_lock_user(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        resp_json = {
            "identityId": "foo-bar-uuid",
            "role": "admin",
            "friendlyName": "Foo Bar",
            "email": "foo@bar.xyz",
        }
        transport.returns(resp_json, resp_json)

        updated1 = await schlage.update_lock_user(
            wifi_lock_snapshot, " foo-bar-uuid ", "admin"
        )
        updated2 = await schlage.update_lock_user(
            "__wifi_uuid__",
            "foo-bar-uuid",
            "guest",
            name="Override",
            email="override@example.com",
        )
        assert updated1.role == "admin"
        assert updated2.user_id == "foo-bar-uuid"
        assert transport.requests == [
            request.update_lock_user(
                "__wifi_uuid__",
                "foo-bar-uuid",
                {
                    "identityId": "foo-bar-uuid",
                    "role": "admin",
                    "friendlyName": "Foo Bar",
                    "email": "foo@bar.xyz",
                },
            ),
            request.update_lock_user(
                "__wifi_uuid__",
                "foo-bar-uuid",
                {
                    "identityId": "foo-bar-uuid",
                    "role": "guest",
                    "friendlyName": "Override",
                    "email": "override@example.com",
                },
            ),
        ]

    @pytest.mark.parametrize(
        ("device_id", "user_id", "role"),
        [
            ("", "foo-bar-uuid", "admin"),
            ("   ", "foo-bar-uuid", "admin"),
            ("__wifi_uuid__", "", "admin"),
            ("__wifi_uuid__", ["foo-bar-uuid"], "admin"),
            ("__wifi_uuid__", "foo-bar-uuid", "owner"),
        ],
    )
    async def test_update_lock_user_invalid(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        device_id: str,
        user_id: str,
        role: str,
    ) -> None:
        with pytest.raises(ValueError):
            await schlage.update_lock_user(device_id, user_id, role)
        assert transport.requests == []

    async def test_update_lock_user_non_dict_response_falls_back(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        transport.returns(None)
        updated = await schlage.update_lock_user(
            wifi_lock_snapshot, "foo-bar-uuid", "admin"
        )
        assert updated.user_id == "foo-bar-uuid"
        assert updated.role == "admin"
        assert updated.name == "Foo Bar"

    async def test_update_lock_user_rejects_owner_target(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        with pytest.raises(ValueError, match="owner"):
            await schlage.update_lock_user(wifi_lock_snapshot, "user-uuid", "guest")
        assert transport.requests == []

    async def test_remove_lock_user(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        await schlage.remove_lock_user(wifi_lock_snapshot, "foo-bar-uuid")
        await schlage.remove_lock_user("__other__", "user-2")
        assert transport.requests == [
            request.remove_lock_user("__wifi_uuid__", "foo-bar-uuid"),
            request.remove_lock_user("__other__", "user-2"),
        ]

    async def test_remove_lock_user_rejects_owner_target(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        with pytest.raises(ValueError, match="owner"):
            await schlage.remove_lock_user(wifi_lock_snapshot, "user-uuid")
        assert transport.requests == []

    @pytest.mark.parametrize(
        ("device_id", "user_id"),
        [
            ("", "foo-bar-uuid"),
            ("   ", "foo-bar-uuid"),
            ("__wifi_uuid__", ""),
            ("__wifi_uuid__", "   "),
        ],
    )
    async def test_remove_lock_user_invalid(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        device_id: str,
        user_id: str,
    ) -> None:
        with pytest.raises(ValueError):
            await schlage.remove_lock_user(device_id, user_id)
        assert transport.requests == []


class TestSetAlarmMode:
    async def test_set_alarm_mode_wifi_with_buzzer(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_json: dict[str, Any],
        wifi_lock_snapshot: Lock,
    ) -> None:
        updated_json = deepcopy(wifi_lock_json)
        updated_json["attributes"]["alarmSelection"] = 1
        updated_json["attributes"]["alarmSensitivity"] = 4
        updated_json["attributes"]["actAlarmBuzzerEnabled"] = 1
        transport.returns(updated_json)

        got = await schlage.set_alarm_mode(
            wifi_lock_snapshot,
            AlarmMode.LOCK_UNLOCK,
            sensitivity=4,
            buzzer_enabled=True,
        )
        assert transport.request == request.put_lock_attributes(
            "__wifi_uuid__",
            {
                "alarmSelection": 1,
                "alarmSensitivity": 4,
                "actAlarmBuzzerEnabled": 1,
            },
        )
        assert got.alarm_mode is AlarmMode.LOCK_UNLOCK
        assert got.alarm_sensitivity == 4
        assert got.act_alarm_buzzer_enabled is True

    async def test_set_alarm_mode_sense_omits_buzzer(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        ble_lock_json: dict[str, Any],
        ble_lock_snapshot: Lock,
    ) -> None:
        transport.returns(ble_lock_json)
        await schlage.set_alarm_mode(ble_lock_snapshot, AlarmMode.TAMPER, sensitivity=1)
        assert transport.request == request.put_lock_attributes(
            "__ble_uuid__",
            {"alarmSelection": 2, "alarmSensitivity": 1},
        )

    async def test_set_alarm_mode_validation_before_send(
        self,
        schlage: Schlage,
        transport: FakeTransport,
        wifi_lock_snapshot: Lock,
    ) -> None:
        with pytest.raises(ValueError, match="LOCK_UNLOCK"):
            await schlage.set_alarm_mode(
                wifi_lock_snapshot, AlarmMode.FORCED_ENTRY, buzzer_enabled=True
            )
        assert transport.requests == []
