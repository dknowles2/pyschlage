"""Connection to a lock over Bluetooth LE.

:class:`GattChannel` sends and receives uWeave records through the two
characteristics of the lock. It splits outgoing records into packets and
assembles incoming packets into records. :class:`BleBackend` is a
:class:`pyschlage.aio.LockBackend` that uses an open
:class:`pyschlage.ble.session.Session`. With it, you can operate a lock
without the cloud service.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
    nullcontext,
    suppress,
)
from dataclasses import replace
from enum import IntEnum
from typing import Any

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError

from ..aio.backend import Setting
from ..aio.code import AccessCode, NewAccessCode
from ..aio.lock import Lock
from ..device import AlarmMode, BatteryState, DoorState, LockState, OperatingMode
from ..exceptions import BleSessionError, UWeaveError
from ..lock import DualDoorConfig, lock_state_booleans
from . import framing, uweave
from ._access_codes import SenseAccessCodes
from .session import CatMinter, Session

UWEAVE_SERVICE = "883f45ec-14cb-46aa-9864-9a4e782b33d0"
"""The uWeave GATT service."""

RX_DATA = "26002998-e001-4812-8c08-5cd2afda0830"
"""Characteristic that the lock uses to send records, as indications."""

TX_DATA = "ff530c78-cd50-4bb9-bbd4-0712f32b3796"
"""Characteristic that the app writes records to."""

_READ_TIMEOUT = 30.0

# How often to check that the lock is still connected while we wait for a
# record. We poll because the caller can connect the client. In that case we
# cannot give a disconnect callback when the client is made.
_LINK_CHECK_INTERVAL = 0.25

# For each setting: the attribute of the lock config trait that it is written
# to, and the type of the related field on a snapshot.
_BLE_ATTRIBUTES: dict[Setting, tuple[int, Callable[[int], Any]]] = {
    Setting.BEEPER_ENABLED: (uweave.BEEPER_ENABLED[1], bool),
    Setting.LOCK_AND_LEAVE_ENABLED: (uweave.LOCK_AND_LEAVE_ENABLED[1], bool),
    Setting.AUTO_LOCK_TIME: (uweave.AUTO_LOCK_TIME[1], int),
    Setting.ALARM_SELECTION: (uweave.ALARM_SELECTION[1], AlarmMode),
    Setting.ALARM_SENSITIVITY: (uweave.ALARM_SENSITIVITY[1], int),
}


# Report keys that map to enum fields of a snapshot. Tested on a BE489WB. It
# sent battery state 0, alarm 0 and operating mode 1. It has no door sensor,
# so it sent no door state.
_REPORT_ENUMS: tuple[tuple[int, str, type[IntEnum]], ...] = (
    (uweave.REPORT_BATTERY_STATE, "battery_low_state", BatteryState),
    (uweave.REPORT_ALARM_SELECTION, "alarm_mode", AlarmMode),
    (uweave.REPORT_OPERATING_MODE, "operating_mode", OperatingMode),
    (uweave.REPORT_DOOR_STATE, "door_state", DoorState),
)


def _merge_dual_door(
    existing: DualDoorConfig | None, report: dict[Any, Any]
) -> DualDoorConfig | None:
    """Merges dual-door keys (128-130) from a BLE lock-state report."""
    changes: dict[str, Any] = {}
    if uweave.REPORT_DUAL_DOOR_PAIRING in report:
        raw_paired = report[uweave.REPORT_DUAL_DOOR_PAIRING]
        if type(raw_paired) is bool or (
            type(raw_paired) is int and raw_paired in (0, 1)
        ):
            changes["paired"] = bool(raw_paired)
    if uweave.REPORT_DUAL_DOOR_MAC in report:
        raw_mac = report[uweave.REPORT_DUAL_DOOR_MAC]
        if isinstance(raw_mac, (bytes, bytearray)):
            changes["linked_device_mac_address"] = (
                bytes(raw_mac).hex(":").upper() or None
            )
        elif isinstance(raw_mac, str):
            changes["linked_device_mac_address"] = raw_mac or None
        elif raw_mac is None:
            changes["linked_device_mac_address"] = None
    if uweave.REPORT_DUAL_DOOR_CONFIG in report:
        raw_config = report[uweave.REPORT_DUAL_DOOR_CONFIG]
        if type(raw_config) is int:
            config = max(raw_config, 0)
            changes["unlock_together"] = bool(config & 1)
            changes["lock_together"] = bool(config & 2)
            changes["deadlock_together"] = bool(config & 4)
    if not changes:
        return existing
    base = existing if existing is not None else DualDoorConfig()
    return replace(base, **changes)


def merge_lock_state(lock: Lock, report: Any) -> Lock:
    """Merges a lock-state report into a snapshot.

    A report holds only data that the lock knows about itself. The other
    fields of the snapshot do not change. These include the name, the users,
    and all other data from the cloud service.

    A report can leave out any key. The app returns null for each missing key,
    and a lock with no door sensor sends no door state. Thus, this function
    checks each key. It ignores keys that have no field on
    :class:`pyschlage.aio.Lock`. Real locks send some of these keys, and we do
    not know what they mean.

    This function reads the lock state as a value, not as the ordinal that a
    write sends. The two are the same for each state that is written.

    :param lock: The snapshot to merge into.
    :type lock: pyschlage.aio.Lock
    :param report: The lock-state report, as the lock sent it.
    :rtype: pyschlage.aio.Lock
    """
    if not isinstance(report, dict):
        return lock

    changes: dict[str, Any] = {}
    if uweave.REPORT_LOCK_STATE in report:
        raw_state = report[uweave.REPORT_LOCK_STATE]
        is_locked, is_jammed = lock_state_booleans(raw_state)
        changes["is_locked"] = is_locked
        changes["is_jammed"] = is_jammed
        changes["lock_state"] = None if raw_state is None else LockState(raw_state)
    if uweave.REPORT_BATTERY_LEVEL in report:
        changes["battery_level"] = report[uweave.REPORT_BATTERY_LEVEL]
    for key, name, enum in _REPORT_ENUMS:
        if key in report:
            changes[name] = enum(report[key])
    dual_door = _merge_dual_door(lock.dual_door, report)
    if dual_door != lock.dual_door:
        changes["dual_door"] = dual_door
    return replace(lock, **changes) if changes else lock


class GattChannel:
    """A :class:`pyschlage.ble.session.RecordChannel` over a lock's GATT.

    Make one with a connected :class:`bleak.BleakClient`. Call :meth:`start`
    to subscribe. Call :meth:`stop` when you are done.
    """

    def __init__(self, client: BleakClient, *, timeout: float = _READ_TIMEOUT) -> None:
        """Initializes a GattChannel.

        :param client: A connected bleak client for the lock.
        :type client: bleak.BleakClient
        :param timeout: Seconds to wait for a record before an error.
        :type timeout: float
        """
        self._client = client
        self._timeout = timeout
        self._packetizer = framing.Packetizer()
        self._reassembler = framing.Reassembler()
        self._records: asyncio.Queue[bytes | Exception] = asyncio.Queue()

    async def start(self) -> None:
        """Subscribes to the records that the lock sends.

        The characteristic supports only indications. bleak subscribes with
        notifications or indications, as the characteristic advertises.

        :raise pyschlage.exceptions.BleSessionError: When subscribing fails.
        """
        try:
            await self._client.start_notify(RX_DATA, self._on_packet)
        except BleakError as ex:
            raise BleSessionError(f"could not subscribe to the lock: {ex}") from ex

    async def stop(self) -> None:
        """Unsubscribes."""
        await self._client.stop_notify(RX_DATA)

    def _on_packet(
        self, _characteristic: BleakGATTCharacteristic, data: bytearray
    ) -> None:
        # bleak ignores errors raised here. Thus, put the error in the queue,
        # so the caller that waits for a record gets it.
        try:
            record = self._reassembler.feed(bytes(data))
        except ValueError as ex:
            self._records.put_nowait(ex)
            return
        if record is not None:
            self._records.put_nowait(record)

    async def write_connection_request(self, body: bytes) -> None:
        """Writes an app-initiated connection request as one packet.

        :param body: The request body.
        :type body: bytes
        :raise pyschlage.exceptions.BleSessionError: When the write fails.
        """
        await self._write(self._packetizer.connection_request(body))

    async def write(self, record: bytes) -> None:
        """Writes a record, split into the necessary number of packets.

        :param record: The record to write.
        :type record: bytes
        :raise pyschlage.exceptions.BleSessionError: When the write fails.
        """
        for packet in self._packetizer.split(record):
            await self._write(packet)

    async def _write(self, packet: bytes) -> None:
        # Use an acknowledged write, as the app does. The app also splits
        # records larger than 1024 bytes into blocks. This is necessary only
        # for firmware images, so we do not do it.
        try:
            await self._client.write_gatt_char(TX_DATA, packet, response=True)
        except (BleakError, TimeoutError) as ex:
            # An ESPHome proxy raises TimeoutError, which has no message.
            reason = str(ex) or type(ex).__name__
            raise BleSessionError(f"could not write to the lock: {reason}") from ex

    async def read(self) -> bytes:
        """Reads the next record that the lock sends.

        :rtype: bytes
        :raise pyschlage.exceptions.BleSessionError: When no record arrives
            before the timeout, the lock disconnects, or the lock sends a
            packet that cannot be assembled into a record.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        while True:
            wait = min(_LINK_CHECK_INTERVAL, deadline - loop.time())
            try:
                record = await asyncio.wait_for(self._records.get(), wait)
                break
            except TimeoutError as ex:
                if not self._client.is_connected:
                    raise BleSessionError("the lock disconnected") from ex
                if loop.time() >= deadline:
                    raise BleSessionError(
                        f"no record from the lock within {self._timeout}s"
                    ) from ex
        if isinstance(record, Exception):
            raise BleSessionError(str(record)) from record
        return record


class BleBackend:
    """A :class:`pyschlage.aio.LockBackend` that connects to a lock over
    Bluetooth.

    This class has only the operations that the lock itself can do. The cloud
    service keeps logs, users and notifications. Use
    :class:`pyschlage.aio.Schlage` for those.

    The access code methods support only a Sense BE479. They ask the lock for
    its model first and refuse all others. Use the cloud service for the access
    codes of other models.

    A session can send only 255 records. A read of the access codes uses one
    record for each code. To add or delete a code, the backend reads all codes
    two times. Thus, open a new session regularly.
    """

    def __init__(self, session: Session, user_id: str) -> None:
        """Initializes a BleBackend.

        :param session: An open session with the lock.
        :type session: pyschlage.ble.session.Session
        :param user_id: The account making the changes, which the lock records.
        :type user_id: str
        """
        self._session = session
        self._user_id = user_id
        self._access_codes = SenseAccessCodes(session)

    async def set_locked(self, lock: Lock, locked: bool) -> Lock:
        """Locks or unlocks the device.

        If the lock accepts the command but the bolt position cannot be read,
        both is_locked and is_jammed are None.

        :param lock: The lock to operate.
        :type lock: pyschlage.aio.Lock
        :param locked: True to lock, False to unlock.
        :type locked: bool
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.BleSessionError: When the session is not open.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        report = await self._session.set_locked(locked, self._user_id)
        snapshot = merge_lock_state(lock, report)
        if isinstance(report, dict) and uweave.REPORT_LOCK_STATE in report:
            return snapshot

        # A Sense BE479 can acknowledge the command without reporting the
        # bolt position. Neither pre-command flag describes the result.
        snapshot = replace(snapshot, is_locked=None, is_jammed=None, lock_state=None)
        try:
            return await self.get_state(snapshot)
        except (BleSessionError, UWeaveError):
            return snapshot

    async def get_state(self, lock: Lock) -> Lock:
        """Reads the current state of the lock over Bluetooth.

        Only the data that the lock knows about itself changes. The data from
        the cloud service stays as it is in the given snapshot.

        This method is intentionally not part of
        :class:`pyschlage.aio.LockBackend`. To read the state from the cloud,
        use :meth:`pyschlage.aio.Schlage.get_lock`. We have not decided how a
        caller should choose between the two.

        :param lock: The snapshot to refresh.
        :type lock: pyschlage.aio.Lock
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.BleSessionError: When the session is not open.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        return merge_lock_state(lock, await self._session.read_lock_state())

    async def set_setting(self, lock: Lock, setting: Setting, value: int) -> Lock:
        """Writes one of the lock's settings.

        The lock does not send back the setting. Thus, the returned snapshot
        holds the value that you sent, not the value that the lock stored.

        :param lock: The lock to modify.
        :type lock: pyschlage.aio.Lock
        :param setting: Which setting to write.
        :type setting: pyschlage.aio.Setting
        :param value: The value to write.
        :type value: int
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.BleSessionError: When the session is not open.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        attribute, field_type = _BLE_ATTRIBUTES[setting]
        # A bool is an int in Python, but CBOR encodes it as true or false.
        # The lock expects an integer.
        value = int(value)
        await self._session.write_trait(
            uweave.TRAIT_LOCK_CONFIG, attribute, value, self._user_id
        )
        return replace(lock, **{setting.value: field_type(value)})

    async def get_access_codes(self, lock: Lock) -> list[AccessCode]:
        """Reads the access codes that the lock stores.

        The lock does not store
        :attr:`~pyschlage.aio.AccessCode.notify_on_use`, so it is always False.

        :param lock: The lock to read codes from.
        :type lock: pyschlage.aio.Lock
        :rtype: list[pyschlage.aio.AccessCode]
        :raise pyschlage.exceptions.BleSessionError: When the session is not
            open, the lock is not a BE479, or a record is not valid.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        return await self._access_codes.get_all(lock.device_id)

    async def add_access_code(self, lock: Lock, code: NewAccessCode) -> AccessCode:
        """Adds an access code, then reads the codes again to confirm it.

        After :class:`~pyschlage.exceptions.BleSessionError` or
        :class:`~pyschlage.exceptions.UWeaveError`, or if this call is
        cancelled, the lock can have the new code. Open a new session and call
        :meth:`get_access_codes` to see.

        The lock does not store
        :attr:`~pyschlage.aio.NewAccessCode.notify_on_use`, so this method
        ignores it.

        :param lock: The lock to add the code to.
        :type lock: pyschlage.aio.Lock
        :param code: The access code to add.
        :type code: pyschlage.aio.NewAccessCode
        :rtype: pyschlage.aio.AccessCode
        :raise pyschlage.exceptions.InvalidCodeError: When the code is not
            digits only, does not have the number of digits that the lock
            uses, or has the same digits as another code. Also when the
            name is longer than 48 bytes in UTF-8, the schedule is a
            :class:`~pyschlage.code.TemporarySchedule`, or the schedule has a
            time that does not exist.
        :raise pyschlage.exceptions.BleSessionError: When the session is not
            open or the connection fails, the lock is not a BE479, or the lock
            accepted the code but it could not be confirmed.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        return await self._access_codes.add(lock.device_id, code)

    async def delete_access_code(self, code: AccessCode) -> None:
        """Deletes an access code, then reads the codes again to confirm it.

        This method finds the code by its ID. If the connected lock does not
        have the code, this method does nothing. Thus, make sure that the code
        is from this lock.

        After :class:`~pyschlage.exceptions.BleSessionError` or
        :class:`~pyschlage.exceptions.UWeaveError`, or if this call is
        cancelled, the code can still work. Open a new session and call
        :meth:`get_access_codes` to see.

        :param code: The access code to delete.
        :type code: pyschlage.aio.AccessCode
        :raise pyschlage.exceptions.InvalidCodeError: When the code does not
            have a valid ID.
        :raise pyschlage.exceptions.BleSessionError: When the session is not
            open or the connection fails, the lock is not a BE479, another
            code has the same digits, or the lock accepted the command but it
            could not be confirmed.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        await self._access_codes.delete(code)


ALLEGION_COMPANY_ID = 0x013B
"""Company id of the manufacturer data that the locks advertise."""

# The MAC is always at this offset in that payload.
_ADVERTISED_MAC = slice(7, 13)

_ADVERTISED_NAME_PREFIX = "SCHLAGE"
_SERIAL_IN_NAME = 8


def advertised_mac(advertisement: Any) -> str | None:
    """Returns the MAC that a lock advertises, in the cloud format.

    :param advertisement: A bleak ``AdvertisementData``.
    :rtype: str or None
    """
    payload = (advertisement.manufacturer_data or {}).get(ALLEGION_COMPANY_ID)
    if payload is None or len(payload) < _ADVERTISED_MAC.stop:
        return None
    return bytes(payload[_ADVERTISED_MAC]).hex(":").upper()


def advertised_name(lock: Lock) -> str | None:
    """Returns the name that a lock advertises, if we can make it.

    A lock advertises ``SCHLAGE`` and then the last eight hex digits of its
    serial number. The cloud reports the serial number. We saw this on a
    BE489WB and a BE499WB2, but no document specifies it. The app does not
    match on a name, so no second source confirms it. If a model uses a
    different name, this match fails without an error. A source confirms
    :attr:`pyschlage.aio.Lock.device_uid`, so use that if possible.

    The name is in upper case. The cloud reports the serial number in lower
    case, and the lock advertises it in upper case. Thus, the two do not match
    unless you change the case.

    :param lock: The lock to name.
    :type lock: pyschlage.aio.Lock
    :rtype: str or None
    """
    serial = lock.serial_number
    if not serial or len(serial) < _SERIAL_IN_NAME:
        return None
    return f"{_ADVERTISED_NAME_PREFIX}{serial[-_SERIAL_IN_NAME:]}".upper()


def _same_address(left: str | None, right: str | None) -> bool:
    """Compares two addresses that can be in three different formats.

    This library gets addresses in three formats. Thus, this function must
    ignore case and remove separators, or the addresses do not match:

    ===============  ====================  ========================
    ``macAddress``   ``F0:42:8B:10:71:B1`` colons, upper case
    ``deviceUid``    ``e92a3877019d``      bare hex, lower case
    advertisement    ``E9:2A:38:77:01:9D`` colons, upper case
    ===============  ====================  ========================

    ``deviceUid`` has no separators because the cloud stores the advertisement
    bytes as the app formats them: two hex digits for each byte, with no
    characters between them. Two of these formats do not match without this
    function.
    """
    if not left or not right:
        return False
    strip = str.maketrans("", "", ":-. ")
    return left.lower().translate(strip) == right.lower().translate(strip)


def matches(lock: Lock, device: BLEDevice, advertisement: Any) -> bool:
    """Tells if an advertisement comes from this lock.

    This function tries three identifiers, most reliable first.

    1. ``macAddress``. The app tries this first. It is correct when a lock
       advertises the address that the cloud knows. A BE489WB does this.
    2. ``deviceUid``. An Encode Plus advertises the address of its Bluetooth
       radio, which the cloud reports separately as ``deviceUid``. The app
       uses this only for that family.
    3. The name made from the serial number. This is last because we only
       saw it. No second source confirms it.

    This function does not match a lock only because its name looks like a
    Schlage name. All the locks we saw advertise ``SCHLAGE...``. If you connect to the
    wrong lock, the first step of the handshake passes and then the
    connection stops. This looks the same as a protocol bug.

    :param lock: The lock to look for.
    :type lock: pyschlage.aio.Lock
    :param device: A scanned device.
    :type device: bleak.backends.device.BLEDevice
    :param advertisement: Its ``AdvertisementData``.
    :rtype: bool
    """
    advertised = advertised_mac(advertisement)
    for known in (lock.mac_address, lock.device_uid):
        if _same_address(device.address, known) or _same_address(advertised, known):
            return True
    wanted = advertised_name(lock)
    if wanted is None:
        return False
    seen: str | None = advertisement.local_name or device.name
    return seen is not None and seen.strip().upper() == wanted


async def discover(timeout: float = 10.0) -> dict[str, tuple[BLEDevice, Any]]:
    """Scans for all devices that advertise as Allegion devices.

    The scan intentionally has no service filter. A filter on the uWeave
    service finds nothing. An advertisement has only 31 bytes, and the locks
    do not use them for service UUIDs. When a filter is set, bleak discards
    all advertisements that have no service UUIDs.

    :param timeout: Seconds to scan for.
    :type timeout: float
    :return: The devices found, with their advertisements, keyed by address.
    :rtype: dict[str, tuple[bleak.backends.device.BLEDevice, Any]]
    """
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    return {
        address: (device, advertisement)
        for address, (device, advertisement) in found.items()
        if ALLEGION_COMPANY_ID in (advertisement.manufacturer_data or {})
    }


async def find_lock(lock: Lock, *, timeout: float = 10.0) -> BLEDevice | None:
    """Scans for one lock and returns its device, or None if it is not found.

    This function returns immediately when it finds the lock.

    A lock that is asleep does not advertise. Push a key on the keypad to
    wake it.

    :param lock: The lock to look for.
    :type lock: pyschlage.aio.Lock
    :param timeout: Seconds to scan before the function stops.
    :type timeout: float
    :rtype: bleak.backends.device.BLEDevice or None
    """
    return await BleakScanner.find_device_by_filter(
        lambda device, advertisement: matches(lock, device, advertisement),
        timeout=timeout,
    )


@asynccontextmanager
async def connect(
    device: BLEDevice | BleakClient | str,
    *,
    sat: str | bytes,
    cat: str | bytes,
    user_id: str,
    mint_cat: CatMinter | None = None,
    auth_mode: uweave.AuthMode = uweave.AuthMode.TOKEN,
    timeout: float = _READ_TIMEOUT,
) -> AsyncIterator[BleBackend]:
    """Connects to a lock, opens a session and yields a backend for it.

    On exit, this function closes the session. If this function opened the
    Bluetooth connection, it also closes the connection. If you give a
    client, it must be connected already. This function does not disconnect
    it, so you must close it.

    :param device: The lock, its address, or a connected client for it.
    :type device: bleak.backends.device.BLEDevice or bleak.BleakClient or str
    :param sat: The SAT macaroon of the lock, as the hex string from
        :attr:`pyschlage.aio.Lock.sat` or as the decoded bytes.
    :type sat: str or bytes
    :param cat: The Cloud Access Token of the lock, in the same form, from
        :attr:`pyschlage.aio.Lock.cat`.
    :type cat: str or bytes
    :param user_id: The account making the changes, which the lock records.
    :type user_id: str
    :param mint_cat: Gets a new Cloud Access Token if the lock asks for one.
        :meth:`pyschlage.aio.Schlage.mint_cat` does this if you bind the lock
        to it.
    :type mint_cat: collections.abc.Callable or None
    :param auth_mode: Where the tokens came from.
    :type auth_mode: pyschlage.ble.AuthMode
    :param timeout: Seconds to wait for each record.
    :type timeout: float
    :raise pyschlage.exceptions.BleSessionError: When the handshake fails.
    :raise pyschlage.exceptions.UWeaveError: When the lock rejects the session.
    :raise TypeError: When the device is None. :func:`find_lock` returns None
        when it does not find the lock.
    """
    # Do not check for BleakClient. Home Assistant replaces that class at
    # runtime, so a valid client is possibly not an instance of our class.
    if device is None:
        raise TypeError("device is None; find_lock() returns that for an unseen lock")
    connection: AbstractAsyncContextManager[BleakClient] = (
        BleakClient(device)
        if isinstance(device, (BLEDevice, str))
        else nullcontext(device)
    )
    async with connection as client:
        channel = GattChannel(client, timeout=timeout)
        await channel.start()
        try:
            session = Session(channel, mint_cat)
            await session.open(sat, cat, auth_mode=auth_mode)
            yield BleBackend(session, user_id)
        finally:
            # A lock that rejects the session disconnects. Unsubscribing on a
            # closed connection raises an error. If we let that error through,
            # it replaces the handshake error with an error about service
            # discovery, and the real cause is lost. The connection closes in
            # all cases.
            with suppress(Exception):
                await channel.stop()
