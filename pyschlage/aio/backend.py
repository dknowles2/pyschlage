"""How the library connects to a lock to change it."""

from __future__ import annotations

from dataclasses import replace
from enum import Enum
from typing import Any, Protocol

from .. import request
from ..device import LockState
from ..lock import lock_state_change_fields
from .lock import Lock
from .transport import Transport


class Setting(Enum):
    """A lock setting that you can write over any transport.

    Each backend sends these settings in its own way. The cloud service uses
    a named device attribute. Over Bluetooth LE, the lock uses a numbered
    attribute of a trait.
    """

    BEEPER_ENABLED = "beeper_enabled"
    """Whether the keypress beep is enabled."""

    LOCK_AND_LEAVE_ENABLED = "lock_and_leave_enabled"
    """Whether lock-and-leave (a.k.a. "1-Touch Locking") is enabled."""

    AUTO_LOCK_TIME = "auto_lock_time"
    """Seconds without activity before the lock locks itself."""

    ALARM_SELECTION = "alarm_mode"
    """The event that starts the built-in alarm of the lock."""

    ALARM_SENSITIVITY = "alarm_sensitivity"
    """The sensitivity of the built-in alarm of the lock."""


class LockBackend(Protocol):
    """How the library connects to a lock to change it.

    The library can connect to a lock through the cloud service or directly
    over Bluetooth LE. Both backends take and return snapshots, so the result
    does not show which backend was used.

    This protocol has only the operations that all backends can do. Access
    codes, logs, users and notifications are available only from the cloud,
    so they are on :class:`pyschlage.aio.Schlage`.
    """

    async def set_locked(self, lock: Lock, locked: bool) -> Lock:
        """Locks or unlocks the device.

        :param lock: The lock to operate.
        :type lock: pyschlage.aio.Lock
        :param locked: True to lock, False to unlock.
        :type locked: bool
        :rtype: pyschlage.aio.Lock
        """
        ...  # pragma: no cover

    async def set_setting(self, lock: Lock, setting: Setting, value: int) -> Lock:
        """Writes one of a lock's settings.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param setting: Which setting to write.
        :type setting: pyschlage.aio.Setting
        :param value: The value to write.
        :type value: int
        :rtype: pyschlage.aio.Lock
        """
        ...  # pragma: no cover


# The name of the device attribute for each setting in the cloud JSON.
_CLOUD_ATTRIBUTES = {
    Setting.BEEPER_ENABLED: "beeperEnabled",
    Setting.LOCK_AND_LEAVE_ENABLED: "lockAndLeaveEnabled",
    Setting.AUTO_LOCK_TIME: "autoLockTime",
    Setting.ALARM_SELECTION: "alarmSelection",
    Setting.ALARM_SENSITIVITY: "alarmSensitivity",
}


class CloudBackend:
    """A :class:`LockBackend` that connects to locks through the cloud."""

    def __init__(self, transport: Transport, user_id: str) -> None:
        """Initializes a CloudBackend.

        :param transport: Transport used to send requests.
        :type transport: pyschlage.aio.Transport
        :param user_id: The unique id of the authenticated user. The service
            records this id for a change made through a bridge.
        :type user_id: str
        """
        self._transport = transport
        self._user_id = user_id

    async def set_locked(self, lock: Lock, locked: bool) -> Lock:
        """Locks or unlocks the device.

        :param lock: The lock to operate.
        :type lock: pyschlage.aio.Lock
        :param locked: True to lock, False to unlock.
        :type locked: bool
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        lock_state = int(LockState.LOCKED if locked else LockState.UNLOCKED)
        if lock.is_wifi_lock:
            return await self._put_attributes(lock, {"lockState": lock_state})

        # A lock connected through a bridge needs a command. The reply gives
        # the new state of the lock. Thus, the returned Lock shows the state
        # that the lock reported, not the state that we asked for.
        resp = await self._transport.send(
            request.change_lock_state(
                lock.device_id,
                cat=lock._cat,
                user_id=self._user_id,
                lock_state=lock_state,
            )
        )
        return replace(lock, **lock_state_change_fields(resp))

    async def set_setting(self, lock: Lock, setting: Setting, value: int) -> Lock:
        """Writes one of a lock's settings.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param setting: Which setting to write.
        :type setting: pyschlage.aio.Setting
        :param value: The value to write.
        :type value: int
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        return await self._put_attributes(lock, {_CLOUD_ATTRIBUTES[setting]: value})

    async def _put_attributes(self, lock: Lock, attributes: dict[str, Any]) -> Lock:
        resp = await self._transport.send(
            request.put_lock_attributes(lock.device_id, attributes)
        )
        return lock.refreshed(resp)
