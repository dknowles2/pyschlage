"""Asynchronous API for interacting with the Schlage WiFi cloud service."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from http import HTTPStatus
from typing import Any, Self

import aiohttp

from .. import request
from ..auth import Auth
from ..bridge import (
    bridge_owner_user_id,
    is_complete_bridge_json,
    validate_bridge_firmware_url,
    validate_bridge_id,
    validate_bridge_name,
)
from ..credential import DEFAULT_CREDENTIAL_LIMIT, extract_credential_id
from ..device import AlarmMode, AsyncCommandResponse
from ..exceptions import UnknownError
from ..firmware import (
    Firmware,
    firmware_endpoint_for,
    firmware_sni_for,
    parse_firmware_manifest,
    validate_firmware_update_args,
)
from ..invitation import invitation_to_json, parse_accepted_invitation
from ..lock import (
    LockSchedule,
    access_code_limit,
    alarm_mode_attributes,
    check_command_error,
    dual_door_config_to_bitmask,
    is_full_lock_json,
    link_lock_to_bridge_request,
    schedule_lock_to_json,
    unlink_lock_from_bridge_request,
    validate_lock_name,
)
from ..log import LockLog
from ..notification import ON_UNLOCK_ACTION, id_for_access_code
from ..request import (
    ADD_ACCESS_CODE,
    DELETE_ACCESS_CODE,
    DELETE_ALL_FOBS,
    DELETE_FOB,
    UPDATE_ACCESS_CODE,
    UPDATE_FOB,
)
from ..user import User, lock_user_to_json
from .backend import CloudBackend, LockBackend, Setting
from .bridge import Bridge
from .code import AccessCode, NewAccessCode
from .credential import Credential
from .invitation import Invitation
from .lock import Lock
from .notification import Notification
from .transport import _DEFAULT_TIMEOUT, AiohttpTransport, Transport


def _device_id(lock: Lock | str) -> str:
    return lock if isinstance(lock, str) else lock.device_id


def _bridge_id(bridge: Bridge | str) -> str:
    return validate_bridge_id(bridge if isinstance(bridge, str) else bridge.device_id)


class Schlage:
    """Asynchronous API for interacting with the Schlage WiFi cloud service.

    State is returned as frozen snapshots. A method that changes a lock
    returns an updated :class:`pyschlage.aio.Lock`. It does not change the
    lock that you gave it. The values in a snapshot, such as its users,
    schedules and lock state metadata, are usual objects that you can change.
    Do not change them.
    """

    def __init__(
        self,
        transport: Transport,
        user_id: str,
        *,
        backend: LockBackend | None = None,
        _owned_session: aiohttp.ClientSession | None = None,
    ) -> None:
        """Instantiates a Schlage API object.

        Usually, use :func:`pyschlage.aio.connect` or :meth:`authenticate`.
        This constructor is for tests and custom transports.

        :param transport: Transport used to send requests.
        :type transport: pyschlage.aio.Transport
        :param user_id: The unique id of the authenticated user.
        :type user_id: str
        :param backend: How to connect to a lock to change it. The default
            is the cloud service.
        :type backend: pyschlage.aio.LockBackend or None
        """
        self._transport = transport
        self._user_id = user_id
        self._backend = backend or CloudBackend(transport, user_id)
        self._owned_session = _owned_session

    @classmethod
    async def authenticate(
        cls,
        username: str,
        password: str,
        *,
        session: aiohttp.ClientSession | None = None,
        timeout: aiohttp.ClientTimeout | None = _DEFAULT_TIMEOUT,
    ) -> Schlage:
        """Authenticates and returns a ready-to-use API object.

        :param username: The username associated with the Schlage account.
        :type username: str
        :param password: The password for the account.
        :type password: str
        :param session: An aiohttp session to send requests with. If you do
            not give one, a new session is made, and :meth:`close` closes it.
        :type session: aiohttp.ClientSession or None
        :param timeout: The timeout for each request. ``None`` uses the
            session's own.
        :type timeout: aiohttp.ClientTimeout or None
        :rtype: pyschlage.aio.Schlage
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        owned_session = None
        if session is None:
            owned_session = session = aiohttp.ClientSession()
        try:
            # The Cognito client reads botocore service data from disk when
            # it is made. Do this in a thread so it does not block the event
            # loop.
            auth = await asyncio.to_thread(Auth, username, password)
            transport = AiohttpTransport(auth, session, timeout=timeout)
            user_id = await cls._fetch_user_id(transport)
        except BaseException:
            if owned_session is not None:
                await owned_session.close()
            raise
        return cls(transport, user_id, _owned_session=owned_session)

    @classmethod
    async def from_transport(cls, transport: Transport) -> Schlage:
        """Returns an API object that uses a transport that is already set up.

        :param transport: Transport used to send requests.
        :type transport: pyschlage.aio.Transport
        :rtype: pyschlage.aio.Schlage
        """
        return cls(transport, await cls._fetch_user_id(transport))

    @staticmethod
    async def _fetch_user_id(transport: Transport) -> str:
        resp = await transport.send(request.get_current_user())
        return resp["identityId"]

    @property
    def user_id(self) -> str:
        """The unique id of the authenticated user."""
        return self._user_id

    async def close(self) -> None:
        """Closes the aiohttp session, if this object made it."""
        if self._owned_session is not None:
            await self._owned_session.close()
            self._owned_session = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # -- Locks and users ---------------------------------------------------

    async def get_locks(self) -> list[Lock]:
        """Retrieves all locks associated with this account.

        :rtype: list[pyschlage.aio.Lock]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(request.get_locks())
        return [Lock.from_json(lock_json) for lock_json in resp]

    async def get_lock(self, lock: Lock | str) -> Lock:
        """Fetches the current state of a single lock.

        To keep the record of who last changed the lock, give the previous
        snapshot, not a device id. On some reads, the service does not send
        this record. Only a snapshot has the previous value to keep.

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(request.get_lock(_device_id(lock)))
        if isinstance(lock, Lock):
            return lock.refreshed(resp)
        return Lock.from_json(resp)

    async def get_users(self) -> list[User]:
        """Retrieves all users associated with this account's locks.

        :rtype: list[pyschlage.user.User]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(request.get_users())
        return [User.from_json(user_json) for user_json in resp]

    # -- Bridges -----------------------------------------------------------

    async def get_bridges(self) -> list[Bridge]:
        """Retrieves all Sense WiFi Bridges (``br400``) associated with this account.

        :rtype: list[pyschlage.aio.Bridge]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(request.get_bridges())
        return [Bridge.from_json(bridge_json) for bridge_json in resp]

    async def get_bridge(self, bridge: Bridge | str) -> Bridge:
        """Fetches the current state of a single Sense WiFi Bridge.

        :param bridge: The bridge, or its device ID.
        :type bridge: pyschlage.aio.Bridge or str
        :rtype: pyschlage.aio.Bridge
        :raise ValueError: When the bridge device ID is blank.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(request.get_bridge(_bridge_id(bridge)))
        return Bridge.from_json(resp)

    async def set_bridge_name(self, bridge: Bridge | str, name: str) -> Bridge:
        """Renames a Sense WiFi Bridge via ``PUT devices/{id}``.

        :param bridge: The bridge snapshot, or its device ID.
        :type bridge: pyschlage.aio.Bridge or str
        :param name: The new display name for the bridge (non-blank).
        :type name: str
        :rtype: pyschlage.aio.Bridge
        :raise ValueError: When the bridge device ID or ``name`` is blank.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        target_id = _bridge_id(bridge)
        normalized_name = validate_bridge_name(name)
        resp = await self._transport.send(
            request.put_bridge_name(target_id, normalized_name)
        )
        if is_complete_bridge_json(resp):
            return Bridge.from_json(resp)
        if isinstance(bridge, Bridge):
            return replace(bridge, name=normalized_name)
        return await self.get_bridge(target_id)

    async def update_bridge_firmware(
        self, bridge: Bridge | str, firmware_url: str
    ) -> None:
        """Initiates a firmware update on a Sense WiFi Bridge via ``fwupdatebridge``.

        Sends ``POST devices/{id}/commands`` with ``name: "fwupdatebridge"``
        and ``data: {"firmwareVersionURL": firmware_url, "userId": ...}``.

        :param bridge: The bridge snapshot, or its device ID.
        :type bridge: pyschlage.aio.Bridge or str
        :param firmware_url: Download URL from :attr:`Firmware.url
            <pyschlage.firmware.Firmware.url>`.
        :type firmware_url: str
        :raise TypeError: When ``firmware_url`` is not a string.
        :raise ValueError: When the bridge device ID or ``firmware_url`` is blank.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        target_id = _bridge_id(bridge)
        normalized_url = validate_bridge_firmware_url(firmware_url)
        user_id = bridge_owner_user_id(
            bridge.users if isinstance(bridge, Bridge) else None, self._user_id
        )
        resp = await self._transport.send(
            request.update_bridge_firmware(
                target_id, user_id=user_id, firmware_url=normalized_url
            )
        )
        check_command_error(resp, "Failed to update bridge firmware")

    # -- Sharing and invitations -------------------------------------------

    async def get_invitations(
        self, device_id: Lock | str | None = None
    ) -> list[Invitation]:
        """Retrieves sharing invitations for this account.

        Calls ``GET invitations/`` (matching the Schlage mobile app). When
        ``device_id`` is provided, filters the returned invitations to that
        lock.

        :param device_id: Optional lock or device ID to filter invitations by.
        :type device_id: pyschlage.aio.Lock or str or None
        :rtype: list[pyschlage.aio.Invitation]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(request.get_invitations())
        invitations = [Invitation.from_json(inv_json) for inv_json in resp]
        if device_id is not None:
            target_id = _device_id(device_id)
            return [inv for inv in invitations if inv.device_id == target_id]
        return invitations

    async def create_invitation(
        self,
        device_id: Lock | str,
        name: str,
        access_level: str = "guest",
    ) -> Invitation:
        """Creates a lock sharing invitation.

        :param device_id: The lock, or its device ID.
        :type device_id: pyschlage.aio.Lock or str
        :param name: Display name for the invitee (non-blank).
        :type name: str
        :param access_level: Access level to grant (``"admin"`` or ``"guest"``,
            case-insensitive). Defaults to ``"guest"``.
        :type access_level: str
        :rtype: pyschlage.aio.Invitation
        :raise ValueError: When ``device_id`` or ``name`` is blank, or
            ``access_level`` is not ``"admin"`` or ``"guest"``.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        body = invitation_to_json(
            name=name, device_id=_device_id(device_id), access_level=access_level
        )
        resp = await self._transport.send(request.create_invitation(body))
        return Invitation.from_json(resp)

    async def delete_invitation(self, invite_id: Invitation | str) -> None:
        """Revokes and deletes a lock sharing invitation.

        :param invite_id: The invitation snapshot or its ``invite_id``.
        :type invite_id: pyschlage.aio.Invitation or str
        :raise ValueError: When the invitation ID is blank or missing.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        target_id = (
            invite_id.invite_id if isinstance(invite_id, Invitation) else invite_id
        )
        if not isinstance(target_id, str) or not target_id.strip():
            raise ValueError("invite_id must be a non-empty string")
        await self._transport.send(request.delete_invitation(target_id.strip()))

    async def accept_invitation(self, token: str) -> Lock:
        """Accepts a lock sharing invitation using its invitation token.

        Sends ``POST devices`` with ``{"invitationToken": token}`` and returns
        the newly added :class:`~pyschlage.aio.Lock`. If the response omits
        full device attributes, fetches the lock with :meth:`get_lock`.

        :param token: Invitation token received from the lock owner.
        :type token: str
        :rtype: pyschlage.aio.Lock
        :raise ValueError: When ``token`` is blank.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors or an
            unexpected response body.
        """
        if not isinstance(token, str) or not token.strip():
            raise ValueError("token must be a non-empty string")
        body = await self._transport.send(request.accept_invitation(token.strip()))
        device_id, is_complete = parse_accepted_invitation(body)
        if not is_complete:
            return await self.get_lock(device_id)
        return Lock.from_json(body)

    async def update_lock_user(
        self,
        device_id: Lock | str,
        user_id: str,
        role: str,
        *,
        name: str | None = None,
        email: str | None = None,
    ) -> User:
        """Updates a user's role on a lock.

        The cloud ``PUT`` body carries ``friendlyName`` and ``email`` alongside
        ``role``. When ``device_id`` is a string (or the user is not present in
        the :class:`~pyschlage.aio.Lock` snapshot's ``users``) and ``name`` /
        ``email`` are omitted, empty strings are sent, which may overwrite
        stored user metadata on the server. Pass a :class:`~pyschlage.aio.Lock`
        snapshot or explicit ``name`` and ``email``.

        :param device_id: The lock, or its device ID.
        :type device_id: pyschlage.aio.Lock or str
        :param user_id: Unique identifier of the user to update.
        :type user_id: str
        :param role: New role for the user (``"admin"`` or ``"guest"``,
            case-insensitive). ``"owner"`` is not permitted.
        :type role: str
        :param name: Optional friendly name to send in the request body. When
            omitted and a :class:`~pyschlage.aio.Lock` snapshot is given, falls
            back to the cached user's name.
        :type name: str or None
        :param email: Optional email to send in the request body. When omitted
            and a :class:`~pyschlage.aio.Lock` snapshot is given, falls back to
            the cached user's email.
        :type email: str or None
        :rtype: pyschlage.user.User
        :raise ValueError: When ``device_id`` or ``user_id`` is blank,
            ``role`` is not ``"admin"`` or ``"guest"``, or the snapshot's
            cached target user is the lock owner.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        target_device_id = _device_id(device_id)
        if not isinstance(target_device_id, str) or not target_device_id.strip():
            raise ValueError("device_id must be a non-empty string")
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        normalized_user_id = user_id.strip()
        existing = (
            device_id.users.get(normalized_user_id)
            if isinstance(device_id, Lock)
            else None
        )
        if existing is not None and (existing.role or "").strip().lower() == "owner":
            raise ValueError("Cannot update the role of the lock owner.")
        resolved_name = (
            name if name is not None else (existing.name if existing else None)
        )
        resolved_email = (
            email if email is not None else (existing.email if existing else "")
        )
        body = lock_user_to_json(
            user_id=normalized_user_id,
            role=role,
            name=resolved_name,
            email=resolved_email,
        )
        resp = await self._transport.send(
            request.update_lock_user(target_device_id.strip(), normalized_user_id, body)
        )
        return User.from_json(resp if isinstance(resp, dict) else body)

    async def remove_lock_user(self, device_id: Lock | str, user_id: str) -> None:
        """Removes a user's access from a lock.

        :param device_id: The lock, or its device ID.
        :type device_id: pyschlage.aio.Lock or str
        :param user_id: Unique identifier of the user to remove.
        :type user_id: str
        :raise ValueError: When ``device_id`` or ``user_id`` is blank, or the
            snapshot's cached target user is the lock owner.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        target_device_id = _device_id(device_id)
        if not isinstance(target_device_id, str) or not target_device_id.strip():
            raise ValueError("device_id must be a non-empty string")
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        normalized_user_id = user_id.strip()
        existing = (
            device_id.users.get(normalized_user_id)
            if isinstance(device_id, Lock)
            else None
        )
        if existing is not None and (existing.role or "").strip().lower() == "owner":
            raise ValueError("Cannot remove the lock owner.")
        await self._transport.send(
            request.remove_lock_user(target_device_id.strip(), normalized_user_id)
        )

    async def mint_cat(self, lock: Lock | str, value: str) -> str:
        """Gets a new Cloud Access Token for a Bluetooth LE session.

        A lock can ask for a new token when a session opens. Bind the lock to
        this method and give the result to :func:`pyschlage.ble.connect`.
        That function then gives the value::

            mint_cat=functools.partial(schlage.mint_cat, lock)

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :param value: The value that the lock sent, as hex.
        :type value: str
        :return: The token, as hex. This is a secret.
        :rtype: str
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(request.mint_cat(_device_id(lock), value))
        return str(resp["CAT"])

    # -- Lock state and settings -------------------------------------------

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
        return await self._backend.set_locked(lock, locked)

    async def set_name(self, lock: Lock, name: str) -> Lock:
        """Renames a lock.

        :param lock: The lock to rename.
        :type lock: pyschlage.aio.Lock
        :param name: The new non-blank name for the lock.
        :type name: str
        :rtype: pyschlage.aio.Lock
        :raise ValueError: When ``name`` is empty or whitespace-only.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        normalized = validate_lock_name(name)
        resp = await self._transport.send(
            request.put_lock_name(lock.device_id, normalized)
        )
        if is_full_lock_json(resp):
            return lock.refreshed(resp)
        return replace(lock, name=normalized)

    async def set_beeper(self, lock: Lock, enabled: bool) -> Lock:
        """Sets the beeper_enabled setting.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param enabled: Whether the keypress beep should be enabled.
        :type enabled: bool
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        return await self._backend.set_setting(
            lock, Setting.BEEPER_ENABLED, int(enabled)
        )

    async def set_lock_and_leave(self, lock: Lock, enabled: bool) -> Lock:
        """Sets the lock_and_leave setting.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param enabled: Whether lock-and-leave should be enabled.
        :type enabled: bool
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        return await self._backend.set_setting(
            lock, Setting.LOCK_AND_LEAVE_ENABLED, int(enabled)
        )

    async def set_auto_lock_time(self, lock: Lock, auto_lock_time: int) -> Lock:
        """Sets the auto_lock_time setting. Setting it to ``0`` turns off the
        auto-lock feature.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param auto_lock_time: Number of seconds without activity before the
            lock locks itself. Must be one of
            :meth:`pyschlage.aio.Lock.auto_lock_times`.
        :type auto_lock_time: int
        :rtype: pyschlage.aio.Lock
        :raise ValueError: When auto_lock_time is not supported by this lock.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        valid_times = lock.auto_lock_times()
        if auto_lock_time not in valid_times:
            raise ValueError(f"auto_lock_time must be one of: {valid_times}")
        return await self._backend.set_setting(
            lock, Setting.AUTO_LOCK_TIME, auto_lock_time
        )

    async def set_alarm_mode(
        self,
        lock: Lock,
        mode: AlarmMode,
        sensitivity: int | None = None,
        buzzer_enabled: bool | None = None,
    ) -> Lock:
        """Sets the built-in alarm mode, sensitivity, and activity buzzer.

        Sends ``PUT devices/{deviceId}`` with ``alarmSelection``,
        ``alarmSensitivity``, and (on non-Sense locks)
        ``actAlarmBuzzerEnabled``, and returns the updated lock snapshot. For
        Selene locks, enable the forced-entry alarm with
        ``mode=AlarmMode.FORCED_ENTRY`` (defaults to sensitivity ``3`` and
        buzzer off) and disable it with ``mode=AlarmMode.DISABLED``.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param mode: The alarm mode to set. Cannot be ``AlarmMode.UNKNOWN``.
        :type mode: pyschlage.device.AlarmMode
        :param sensitivity: Sensitivity level from ``1`` (highest) to ``5``
            (lowest). Defaults to ``3`` for armed modes and sends ``-1`` when
            ``mode`` is ``AlarmMode.DISABLED``.
        :type sensitivity: int | None
        :param buzzer_enabled: Whether the lock beeps when the activity alarm
            triggers. Only valid as ``True`` with ``AlarmMode.LOCK_UNLOCK`` on
            non-Sense locks; must be ``None`` on Schlage Sense (``be479``)
            locks.
        :type buzzer_enabled: bool | None
        :rtype: pyschlage.aio.Lock
        :raise TypeError: When ``mode`` is not an :class:`AlarmMode` or
            ``buzzer_enabled`` is not a ``bool`` or ``None``.
        :raise ValueError: When ``mode`` is ``AlarmMode.UNKNOWN``,
            ``sensitivity`` is out of range, or ``buzzer_enabled`` is invalid
            for this lock or mode.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        attrs = alarm_mode_attributes(
            mode,
            sensitivity=sensitivity,
            buzzer_enabled=buzzer_enabled,
            device_type=lock.device_type,
        )
        resp = await self._transport.send(
            request.put_lock_attributes(lock.device_id, attrs)
        )
        return lock.refreshed(resp)

    async def set_schedules(
        self, lock: Lock, schedules: Sequence[LockSchedule]
    ) -> Lock:
        """Sets the scheduled-locking configuration for a lock.

        Replaces all scheduled-locking slots on the lock, always sending 2
        slots with ``maxSchedules: 2`` as the Schlage mobile app does. Passing
        an empty sequence disables scheduled locking by sending disabled
        placeholder slots. Enabled schedules are placed before disabled
        schedules so that slot 1 is enabled whenever any schedule is enabled.
        Note that the Schlage mobile app always clears disabled slots to no
        days (``"00"``); sending a disabled schedule with days set is
        unverified against lock firmware.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param schedules: The schedules to configure, at most 2 (or
            :attr:`pyschlage.aio.Lock.max_schedules` if smaller).
        :type schedules: Sequence[pyschlage.lock.LockSchedule]
        :rtype: pyschlage.aio.Lock
        :raise TypeError: When ``schedules`` is a string/bytes or an item is
            not a :class:`~pyschlage.lock.LockSchedule` or has invalid field
            types.
        :raise ValueError: When too many schedules are given, a schedule has
            invalid fields, or two enabled schedules have the same time and
            days.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        schedule_lock = schedule_lock_to_json(
            schedules, max_schedules=lock.max_schedules
        )
        resp = await self._transport.send(
            request.put_lock_attributes(lock.device_id, {"scheduleLock": schedule_lock})
        )
        return lock.refreshed(resp)

    async def set_dual_door_config(
        self,
        lock: Lock,
        *,
        unlock_together: bool,
        lock_together: bool,
        deadlock_together: bool,
    ) -> Lock:
        """Sets the dual-door linked-lock synchronization options for a lock.

        Supported on Selene-family locks (Selene Secure always; Selene Entrance
        when :attr:`~pyschlage.aio.Lock.dual_door` ``.paired`` is True). Sends
        ``PUT devices/{deviceId}`` with
        ``{"attributes": {"dualDoorComm": {"config": <bitmask>}}}`` and
        returns the updated lock snapshot.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param unlock_together: Unlock the linked lock when this lock unlocks.
        :type unlock_together: bool
        :param lock_together: Lock the linked lock when this lock locks.
        :type lock_together: bool
        :param deadlock_together: Deadlock the linked lock when this lock
            deadlocks.
        :type deadlock_together: bool
        :rtype: pyschlage.aio.Lock
        :raise TypeError: When any flag is not a ``bool``.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        bitmask = dual_door_config_to_bitmask(
            unlock_together=unlock_together,
            lock_together=lock_together,
            deadlock_together=deadlock_together,
        )
        resp = await self._transport.send(
            request.put_lock_attributes(
                lock.device_id, {"dualDoorComm": {"config": bitmask}}
            )
        )
        return lock.refreshed(resp)

    # -- Sense WiFi Bridge -------------------------------------------------

    async def link_lock_to_bridge(self, bridge_device_id: str, lock: Lock) -> None:
        """Links a Schlage Sense lock to a Sense WiFi Bridge (``br400``).

        Sends a ``linklock`` command to ``POST devices/{bridge_device_id}/commands``.
        Only Schlage Sense (``be479``) locks are supported; this is for Sense <->
        Sense WiFi Bridge pairing, not Selene dual-door linking. Uses the lock
        owner's user ID from :attr:`~pyschlage.aio.Lock.users`, falling back to
        the authenticated user's ID when no owner is present. Does not return a
        refreshed snapshot; call :meth:`get_lock` to observe updated
        :attr:`~pyschlage.aio.Lock.related_devices`.

        :param bridge_device_id: The device ID of the Sense WiFi Bridge.
        :type bridge_device_id: str
        :param lock: The Sense lock to link to the bridge.
        :type lock: pyschlage.aio.Lock
        :raise ValueError: When ``bridge_device_id`` is empty, ``lock`` is not a
            Sense (``be479``) lock, or ``lock`` is missing required fields
            (``device_id``, ``mac_address``, CAT, or SAT).
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        req = link_lock_to_bridge_request(
            bridge_device_id,
            device_id=lock.device_id,
            device_type=lock.device_type,
            mac_address=lock.mac_address,
            cat=lock.cat,
            sat=lock.sat,
            users=lock.users,
            fallback_user_id=self._user_id,
        )
        resp = await self._transport.send(req)
        check_command_error(resp, "Failed to link lock to bridge")

    async def unlink_lock_from_bridge(self, bridge_device_id: str, lock: Lock) -> None:
        """Unlinks a Schlage Sense lock from a Sense WiFi Bridge (``br400``).

        Sends an ``unlinklock`` command to
        ``POST devices/{bridge_device_id}/commands``. Only Schlage Sense
        (``be479``) locks are supported; this is for Sense <-> Sense WiFi Bridge
        unpairing, not Selene dual-door unlinking. Uses the lock owner's user ID
        from :attr:`~pyschlage.aio.Lock.users`, falling back to the
        authenticated user's ID when no owner is present. Does not return a
        refreshed snapshot; call :meth:`get_lock` to observe updated
        :attr:`~pyschlage.aio.Lock.related_devices`.

        :param bridge_device_id: The device ID of the Sense WiFi Bridge.
        :type bridge_device_id: str
        :param lock: The Sense lock to unlink from the bridge.
        :type lock: pyschlage.aio.Lock
        :raise ValueError: When ``bridge_device_id`` is empty, ``lock`` is not a
            Sense (``be479``) lock, or ``lock`` is missing required fields
            (``device_id`` or ``mac_address``).
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        req = unlink_lock_from_bridge_request(
            bridge_device_id,
            device_id=lock.device_id,
            device_type=lock.device_type,
            mac_address=lock.mac_address,
            users=lock.users,
            fallback_user_id=self._user_id,
        )
        resp = await self._transport.send(req)
        check_command_error(resp, "Failed to unlink lock from bridge")

    # -- Logs --------------------------------------------------------------

    async def get_logs(
        self,
        lock: Lock | str,
        *,
        limit: int | None = None,
        sort_desc: bool = False,
    ) -> list[LockLog]:
        """Fetches activity logs for the lock.

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :param limit: The number of log entries to return.
        :type limit: int or None
        :param sort_desc: Whether to sort entries in descending order.
        :type sort_desc: bool
        :rtype: list[pyschlage.log.LockLog]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(
            request.get_logs(_device_id(lock), limit=limit, sort_desc=sort_desc)
        )
        return [LockLog.from_json(log_json) for log_json in resp]

    async def keypad_disabled(self, lock: Lock | str) -> bool:
        """Fetches recent logs and reports whether the keypad is disabled.

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :rtype: bool
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        return Lock.keypad_disabled(await self.get_logs(lock))

    async def clear_logs(self, lock: Lock) -> None:
        """Clears activity logs for the lock.

        WiFi locks send ``DELETE devices/{deviceId}/logs``; non-WiFi (bridged
        Sense) locks send the ``clearhistory`` remote command. Neither endpoint
        has a UI caller in the Schlage Home 8.2.0 app. The ``clearhistory``
        payload is inferred by analogy with ``updatelockdatetime`` (no factory
        method exists in 8.2.0), and bridged-lock log clearing is untested
        against the live service.

        :param lock: The lock whose logs should be cleared.
        :type lock: pyschlage.aio.Lock
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if lock.is_wifi_lock:
            await self._transport.send(request.delete_logs(lock.device_id))
        else:
            resp = await self._transport.send(
                request.clear_history(
                    lock.device_id, cat=lock.cat, user_id=self._user_id
                )
            )
            check_command_error(resp, "Failed to clear logs")

    # -- Maintenance -------------------------------------------------------

    async def update_lock_datetime(self, lock: Lock) -> None:
        """Synchronizes a bridged lock's clock with the cloud/bridge current time.

        Only supported on bridged (non-WiFi) locks such as Schlage Sense.
        WiFi locks synchronize their own clock and do not support the
        ``updatelockdatetime`` command.

        :param lock: The lock whose clock should be synchronized.
        :type lock: pyschlage.aio.Lock
        :raise ValueError: When called on a WiFi lock.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if lock.is_wifi_lock:
            raise ValueError(
                "Updating lock datetime is only supported on bridged (non-WiFi) locks."
            )
        resp = await self._transport.send(
            request.update_lock_datetime(
                lock.device_id, cat=lock.cat, user_id=self._user_id
            )
        )
        check_command_error(resp, "Failed to update lock datetime")

    async def ping_lock(self, lock: Lock | str) -> bool:
        """Pings a lock to check whether it is reachable.

        Sends the ``pinglock`` command (used by the Schlage app for WiFi locks;
        skipped for guest users in the app). Returns ``True`` on HTTP 2xx and
        ``False`` on HTTP 504 (Gateway Timeout); other errors propagate.

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :rtype: bool
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other non-504 HTTP errors.
        """
        try:
            resp = await self._transport.send(request.ping_lock(_device_id(lock)))
            check_command_error(resp, "Failed to ping lock")
        except UnknownError as ex:
            if ex.status_code == HTTPStatus.GATEWAY_TIMEOUT:
                return False
            raise
        return True

    async def ping_bridge(self, bridge_device_id: Bridge | str) -> bool:
        """Pings a Wi-Fi bridge (adapter) to check whether it is reachable.

        Sends the ``pingbridge`` command. Returns ``True`` on HTTP 2xx and
        ``False`` on HTTP 504 (Gateway Timeout); other errors propagate.

        :param bridge_device_id: The Wi-Fi bridge or its device ID.
        :type bridge_device_id: pyschlage.aio.Bridge or str
        :rtype: bool
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other non-504 HTTP errors.
        """
        target_id = (
            bridge_device_id.device_id
            if isinstance(bridge_device_id, Bridge)
            else bridge_device_id
        )
        try:
            resp = await self._transport.send(request.ping_bridge(target_id))
            check_command_error(resp, "Failed to ping bridge")
        except UnknownError as ex:
            if ex.status_code == HTTPStatus.GATEWAY_TIMEOUT:
                return False
            raise
        return True

    # -- Access codes ------------------------------------------------------

    async def get_access_codes(self, lock: Lock) -> list[AccessCode]:
        """Fetches the access codes for a lock.

        :param lock: The lock to fetch codes for.
        :type lock: pyschlage.aio.Lock
        :rtype: list[pyschlage.aio.AccessCode]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        notifications, resp = await asyncio.gather(
            self._get_access_code_notifications(lock.device_id),
            self._transport.send(
                request.get_access_codes(
                    lock.device_id,
                    limit=access_code_limit(lock.device_type, lock.max_user_codes),
                )
            ),
        )
        return [
            AccessCode.from_json(
                code_json,
                device_id=lock.device_id,
                device_type=lock.device_type,
                notification=notifications.get(code_json["accesscodeId"]),
            )
            for code_json in resp
        ]

    async def add_access_code(self, lock: Lock, code: NewAccessCode) -> AccessCode:
        """Adds an access code to the lock.

        :param lock: The lock to add the code to.
        :type lock: pyschlage.aio.Lock
        :param code: The access code to add.
        :type code: pyschlage.aio.NewAccessCode
        :rtype: pyschlage.aio.AccessCode
        :raise pyschlage.exceptions.InvalidCodeError: When the code is not 4 to
            8 digits.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(
            request.send_command(lock.device_id, ADD_ACCESS_CODE, code.to_json())
        )
        check_command_error(resp, "Failed to add access code")
        # The service sends back only the new id. Thus, we make the returned
        # AccessCode from the data that we sent.
        added = AccessCode(
            access_code_id=resp["accesscodeId"],
            device_id=lock.device_id,
            device_type=lock.device_type,
            name=code.name,
            code=code.code,
            schedule=code.schedule,
            notify_on_use=code.notify_on_use,
            disabled=code.disabled,
        )
        return replace(
            added, _notification=await self._save_access_code_notification(added)
        )

    async def update_access_code(self, code: AccessCode) -> AccessCode:
        """Saves changes to an existing access code.

        Use :func:`dataclasses.replace` to make the changed code.

        :param code: The access code to update.
        :type code: pyschlage.aio.AccessCode
        :rtype: pyschlage.aio.AccessCode
        :raise pyschlage.exceptions.InvalidCodeError: When the code is not 4 to
            8 digits.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(
            request.send_command(code.device_id, UPDATE_ACCESS_CODE, code.to_json())
        )
        check_command_error(resp, "Failed to update access code")
        return replace(
            code, _notification=await self._save_access_code_notification(code)
        )

    async def delete_access_code(self, code: AccessCode) -> None:
        """Deletes an access code.

        :param code: The access code to delete.
        :type code: pyschlage.aio.AccessCode
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(
            request.send_command(code.device_id, DELETE_ACCESS_CODE, code.to_json())
        )
        check_command_error(resp, "Failed to delete access code")
        await self._delete_notification_if_present(code._notification)

    async def delete_all_access_codes(self, lock: Lock) -> None:
        """Deletes all access codes from a WiFi lock.

        Only supported on WiFi locks. Non-WiFi (bridged Sense) locks do not
        support the ``deleteallaccesscodes`` remote command.

        :param lock: The lock whose access codes should be deleted.
        :type lock: pyschlage.aio.Lock
        :raise ValueError: When called on a non-WiFi lock.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not lock.is_wifi_lock:
            raise ValueError(
                "Deleting all access codes is only supported on WiFi locks."
            )
        resp = await self._transport.send(
            request.delete_all_access_codes(lock.device_id)
        )
        check_command_error(resp, "Failed to delete all access codes")

    # -- Credentials (key fobs) --------------------------------------------

    async def get_credentials(self, lock: Lock) -> list[Credential]:
        """Fetches the key fob credentials for a lock.

        :param lock: The lock to fetch credentials for.
        :type lock: pyschlage.aio.Lock
        :rtype: list[pyschlage.aio.Credential]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        notifications, resp = await asyncio.gather(
            self._get_access_code_notifications(lock.device_id),
            self._transport.send(
                request.get_credentials(lock.device_id, limit=DEFAULT_CREDENTIAL_LIMIT)
            ),
        )
        return [
            Credential.from_json(
                cred_json,
                device_id=lock.device_id,
                device_type=lock.device_type,
                notification=notifications.get(extract_credential_id(cred_json)),
            )
            for cred_json in resp
        ]

    async def update_credential(self, credential: Credential) -> Credential:
        """Saves changes to an existing key fob credential.

        Use :func:`dataclasses.replace` to make the changed credential.
        Adding new credentials over the cloud API is not supported.

        :param credential: The credential to update.
        :type credential: pyschlage.aio.Credential
        :rtype: pyschlage.aio.Credential
        :raise ValueError: When ``credential.credential_id`` is empty.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not credential.credential_id:
            raise ValueError(
                "Adding new credentials over the cloud API is not supported; "
                "credential_id must be set."
            )
        resp = await self._transport.send(
            request.send_command(
                credential.device_id,
                UPDATE_FOB,
                credential.to_json(user_id=self._user_id),
            )
        )
        check_command_error(resp, "Failed to update credential")
        credential_id = credential.credential_id
        if isinstance(resp, dict):
            resp_fob_id = resp.get("fobId")
            if isinstance(resp_fob_id, str) and resp_fob_id:
                credential_id = resp_fob_id
        return replace(
            credential,
            credential_id=credential_id,
            _notification=await self._save_unlock_notification(
                item_id=credential_id,
                device_id=credential.device_id,
                device_type=credential.device_type,
                name=credential.name,
                notify_on_use=credential.notify_on_use,
                existing=credential._notification,
            ),
        )

    async def delete_credential(self, credential: Credential) -> None:
        """Deletes a key fob credential.

        :param credential: The credential to delete.
        :type credential: pyschlage.aio.Credential
        :raise ValueError: When ``credential.credential_id`` is empty.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not credential.credential_id:
            raise ValueError("Cannot delete a credential without a credential_id.")
        resp = await self._transport.send(
            request.send_command(
                credential.device_id, DELETE_FOB, {"fobId": credential.credential_id}
            )
        )
        check_command_error(resp, "Failed to delete credential")
        await self._delete_notification_if_present(credential._notification)

    async def delete_all_credentials(self, lock: Lock | str) -> None:
        """Deletes all key fob credentials from a lock.

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(
            request.send_command(_device_id(lock), DELETE_ALL_FOBS, {"fobId": ""})
        )
        check_command_error(resp, "Failed to delete all credentials")

    # -- Asynchronous commands and firmware --------------------------------

    async def send_async_command(
        self,
        lock: Lock | str,
        command: str,
        data: dict[str, Any] | None = None,
    ) -> AsyncCommandResponse:
        """Sends an asynchronous command to a device.

        Callers should check :attr:`AsyncCommandResponse.command_id` (and
        :attr:`~AsyncCommandResponse.error_status_code`) to confirm that the
        command was accepted.

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :param command: The remote command name.
        :type command: str
        :param data: Optional command payload dictionary.
        :type data: dict[str, Any] | None
        :rtype: pyschlage.device.AsyncCommandResponse
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = await self._transport.send(
            request.send_async_command(_device_id(lock), command, data)
        )
        return AsyncCommandResponse.from_json(resp)

    async def get_command_status(
        self, lock: Lock | str, command_id: str
    ) -> dict[str, Any]:
        """Queries a remote command by ID via ``POST devices/{id}/commands/{commandId}``.

        Note: This endpoint is declared in the Schlage Home 8.2.0 app (with no
        request body) but has zero callers in the app and returns a
        ``RemoteCommand`` dict rather than a status enum. The mobile app tracks
        asynchronous command completion via MQTT/WebSocket push updates and a
        fallback ``GET devices/{id}`` refresh instead.

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :param command_id: The command identifier to query.
        :type command_id: str
        :rtype: dict[str, Any]
        :raise ValueError: When ``command_id`` is empty or whitespace-only.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not isinstance(command_id, str) or not command_id.strip():
            raise ValueError("command_id must be a non-empty string")
        resp = await self._transport.send(
            request.get_command_status(_device_id(lock), command_id.strip())
        )
        return resp if isinstance(resp, dict) else {}

    async def get_available_firmware(self, lock: Lock | Bridge) -> list[Firmware]:
        """Fetches available firmware releases for a lock or bridge from the manifest service.

        :param lock: The lock or bridge to look up firmware for.
        :type lock: pyschlage.aio.Lock or pyschlage.aio.Bridge
        :rtype: list[pyschlage.firmware.Firmware]
        :raise ValueError: When ``lock.device_type`` is not a recognized device type.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        lock_type = firmware_endpoint_for(lock.device_type)
        sni = firmware_sni_for(lock.device_type, lock.firmware_version)
        resp = await self._transport.send(
            request.get_available_firmware(lock_type, sni=sni)
        )
        return parse_firmware_manifest(resp)

    async def update_lock_firmware(
        self,
        lock: Lock | str,
        firmware_url: str,
        *,
        delay_update: bool = False,
    ) -> AsyncCommandResponse:
        """Initiates a WiFi firmware update on a lock.

        Sends an asynchronous ``updatelockfirmware`` command. Check
        :attr:`Lock.supported_features <pyschlage.aio.Lock.supported_features>`
        ``.wifi_update_command`` to verify that the lock advertises support for
        WiFi firmware updates, and check
        :attr:`AsyncCommandResponse.command_id` (and
        :attr:`~AsyncCommandResponse.error_status_code`) on the returned
        response to confirm acceptance.

        :param lock: The lock, or its device id.
        :type lock: pyschlage.aio.Lock or str
        :param firmware_url: Download URL from :attr:`Firmware.url
            <pyschlage.firmware.Firmware.url>`.
        :type firmware_url: str
        :param delay_update: If ``True``, sends ``delayUpdate: 1`` to defer the
            update; if ``False`` (default), sends ``delayUpdate: 0`` to apply
            immediately.
        :type delay_update: bool
        :rtype: pyschlage.device.AsyncCommandResponse
        :raise TypeError: When ``firmware_url`` is not a string or
            ``delay_update`` is not a ``bool``.
        :raise ValueError: When ``firmware_url`` is empty or whitespace-only.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        validate_firmware_update_args(firmware_url, delay_update)
        resp = await self._transport.send(
            request.update_lock_firmware(
                _device_id(lock),
                user_id=self._user_id,
                firmware_url=firmware_url,
                delay_update=delay_update,
            )
        )
        return AsyncCommandResponse.from_json(resp)

    # -- Internals ---------------------------------------------------------

    async def _delete_notification_if_present(
        self, notification: Notification | None
    ) -> None:
        if notification is not None:
            try:
                await self._transport.send(
                    request.delete_notification(notification.notification_id)
                )
            except UnknownError as ex:
                # The notification was already deleted, which is the result
                # that we want. If we raise here, we report a failure for a
                # code/credential that we deleted.
                if ex.status_code != HTTPStatus.NOT_FOUND:
                    raise

    async def _get_access_code_notifications(
        self, device_id: str
    ) -> dict[str, Notification]:
        """Returns on-unlock notifications for this user, keyed by access code or fob id.

        An access code or credential and the notification sent when it is used
        are separate resources. Only the id of the notification connects them.
        """
        resp = await self._transport.send(request.get_notifications(device_id))
        prefix = id_for_access_code(self._user_id, "")
        notifications = {}
        for notification_json in resp:
            notification = Notification.from_json(notification_json)
            if notification.notification_type != ON_UNLOCK_ACTION:
                continue
            if not notification.notification_id.startswith(prefix):
                continue
            access_code_id = notification.notification_id.removeprefix(prefix)
            notifications[access_code_id] = notification
        return notifications

    async def _save_access_code_notification(self, code: AccessCode) -> Notification:
        """Creates or updates the notification for an access code.

        Returns the notification as the service saved it. The code must keep
        this notification, so that a later update or delete can find it.
        """
        return await self._save_unlock_notification(
            item_id=code.access_code_id,
            device_id=code.device_id,
            device_type=code.device_type,
            name=code.name,
            notify_on_use=code.notify_on_use,
            existing=code._notification,
        )

    async def _save_unlock_notification(
        self,
        *,
        item_id: str,
        device_id: str,
        device_type: str,
        name: str,
        notify_on_use: bool,
        existing: Notification | None,
    ) -> Notification:
        """Creates or updates the on-unlock notification for a code or credential."""
        notification = Notification(
            notification_id=id_for_access_code(self._user_id, item_id),
            user_id=self._user_id,
            device_id=device_id,
            device_type=device_type,
            notification_type=ON_UNLOCK_ACTION,
            active=notify_on_use,
            filter_value=name,
        )
        if existing is not None and existing.created_at is not None:
            try:
                resp = await self._transport.send(
                    request.update_notification(
                        notification.notification_id, notification.to_json()
                    )
                )
                return _saved(notification, resp)
            except UnknownError as ex:
                # The service does not have it now, so make it again.
                if ex.status_code != HTTPStatus.NOT_FOUND:
                    raise
        return _saved(notification, await self._create_notification(notification))

    async def _create_notification(self, notification: Notification) -> Any:
        create = request.create_notification(
            notification.device_id, notification.to_json()
        )
        try:
            return await self._transport.send(create)
        except UnknownError as ex:
            # An old copy already has this id. Replace it.
            if ex.status_code != HTTPStatus.CONFLICT:
                raise
            await self._transport.send(
                request.delete_notification(notification.notification_id)
            )
            return await self._transport.send(create)


def _saved(sent: Notification, resp: Any) -> Notification:
    """Returns the notification that the service saved, from its reply.

    The reply has the creation time. A later save uses this time to update
    the notification and not make a new one. If the reply is not a
    notification, this function returns the notification that was sent.
    """
    if isinstance(resp, dict):
        return Notification.from_json(resp)
    return sent


@asynccontextmanager
async def connect(
    username: str,
    password: str,
    *,
    session: aiohttp.ClientSession | None = None,
    timeout: aiohttp.ClientTimeout | None = _DEFAULT_TIMEOUT,
) -> AsyncIterator[Schlage]:
    """Authenticates and yields a :class:`Schlage` client, closing it on exit.

    .. code-block:: python

        async with pyschlage.aio.connect("username", "password") as schlage:
            locks = await schlage.get_locks()

    :param username: The username associated with the Schlage account.
    :type username: str
    :param password: The password for the account.
    :type password: str
    :param session: An aiohttp session to send requests with. If you do not
        give one, a new session is made and closed on exit.
    :type session: aiohttp.ClientSession or None
    :param timeout: The timeout for each request. ``None`` uses the session's
        own.
    :type timeout: aiohttp.ClientTimeout or None
    :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
    :raise pyschlage.exceptions.UnknownError: On other errors.
    """
    client = await Schlage.authenticate(
        username, password, session=session, timeout=timeout
    )
    try:
        yield client
    finally:
        await client.close()
