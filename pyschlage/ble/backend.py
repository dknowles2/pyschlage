"""Reaching a lock over Bluetooth LE.

:class:`GattChannel` carries uWeave records over the lock's two
characteristics, framing them on the way out and reassembling them on the way
in. :class:`BleBackend` is a :class:`pyschlage.aio.LockBackend` on top of an
open :class:`pyschlage.ble.session.Session`, so a caller that holds one can
operate a lock without the cloud service in the path.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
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
from ..aio.lock import Lock
from ..device import AlarmMode, BatteryState, DoorState, OperatingMode
from ..exceptions import BleSessionError
from ..lock import lock_state_booleans
from . import framing, uweave
from .session import CatMinter, Session

UWEAVE_SERVICE = "883f45ec-14cb-46aa-9864-9a4e782b33d0"
"""The uWeave GATT service."""

RX_DATA = "26002998-e001-4812-8c08-5cd2afda0830"
"""Characteristic the lock sends records on, as indications."""

TX_DATA = "ff530c78-cd50-4bb9-bbd4-0712f32b3796"
"""Characteristic the app writes records to."""

_READ_TIMEOUT = 30.0

# How often a wait for a record checks that the lock is still there. Polling
# works for a client the caller connected, which is too late to give a
# disconnection callback.
_LINK_CHECK_INTERVAL = 0.25

# Which attribute of the lock config trait each setting is written to, and the
# type the matching field on a snapshot holds.
_BLE_ATTRIBUTES = {
    Setting.BEEPER_ENABLED: (uweave.BEEPER_ENABLED[1], bool),
    Setting.LOCK_AND_LEAVE_ENABLED: (uweave.LOCK_AND_LEAVE_ENABLED[1], bool),
    Setting.AUTO_LOCK_TIME: (uweave.AUTO_LOCK_TIME[1], int),
}


# Report keys that map onto a snapshot's enum fields. Confirmed against a
# BE489WB, which reported battery state 0, alarm 0 and operating mode 1, and
# no door state at all, having no sensor.
_REPORT_ENUMS: tuple[tuple[int, str, type[IntEnum]], ...] = (
    (uweave.REPORT_BATTERY_STATE, "battery_low_state", BatteryState),
    (uweave.REPORT_ALARM_SELECTION, "alarm_mode", AlarmMode),
    (uweave.REPORT_OPERATING_MODE, "operating_mode", OperatingMode),
    (uweave.REPORT_DOOR_STATE, "door_state", DoorState),
)


def merge_lock_state(lock: Lock, report: Any) -> Lock:
    """Merges a lock-state report into a snapshot.

    A report carries only what the lock knows about itself, so the rest of the
    snapshot -- its name, its users, everything the cloud service holds -- is
    carried over unchanged.

    A report may omit any key -- each of the app's own getters falls back to a
    null when its key is absent, and a lock with no door sensor sends no door
    state at all -- so every key is checked rather than assumed. Keys with no
    field on a :class:`pyschlage.aio.Lock` are dropped, several of which a
    real lock sends and nothing has identified.

    The lock state is read as a value, not as the ordinal the write side sends.
    The two agree for every state that is ever written.

    :param lock: The snapshot to merge into.
    :type lock: pyschlage.aio.Lock
    :param report: The lock-state report, as the lock sent it.
    :rtype: pyschlage.aio.Lock
    """
    if not isinstance(report, dict):
        return lock

    changes: dict[str, Any] = {}
    if uweave.REPORT_LOCK_STATE in report:
        is_locked, is_jammed = lock_state_booleans(report[uweave.REPORT_LOCK_STATE])
        changes["is_locked"] = is_locked
        changes["is_jammed"] = is_jammed
    if uweave.REPORT_BATTERY_LEVEL in report:
        changes["battery_level"] = report[uweave.REPORT_BATTERY_LEVEL]
    for key, name, enum in _REPORT_ENUMS:
        if key in report:
            changes[name] = enum(report[key])
    return replace(lock, **changes) if changes else lock


class GattChannel:
    """A :class:`pyschlage.ble.session.RecordChannel` over a lock's GATT.

    Create one around a connected :class:`bleak.BleakClient`, call
    :meth:`start` to subscribe, and :meth:`stop` when finished.
    """

    def __init__(self, client: BleakClient, *, timeout: float = _READ_TIMEOUT) -> None:
        """Initializes a GattChannel.

        :param client: A connected bleak client for the lock.
        :type client: bleak.BleakClient
        :param timeout: Seconds to wait for a record before giving up.
        :type timeout: float
        """
        self._client = client
        self._timeout = timeout
        self._packetizer = framing.Packetizer()
        self._reassembler = framing.Reassembler()
        self._records: asyncio.Queue[bytes | Exception] = asyncio.Queue()

    async def start(self) -> None:
        """Subscribes to the records the lock sends.

        The characteristic only supports indications, and bleak subscribes with
        whichever of notifications and indications it advertises.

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
        # Raising here would only be swallowed by bleak, so hand the problem to
        # whoever is waiting on a record instead.
        try:
            record = self._reassembler.feed(bytes(data))
        except ValueError as ex:
            self._records.put_nowait(ex)
            return
        if record is not None:
            self._records.put_nowait(record)

    async def write_connection_request(self, body: bytes) -> None:
        """Writes an app-initiated connection request, unfragmented.

        :param body: The request body.
        :type body: bytes
        :raise pyschlage.exceptions.BleSessionError: When the write fails.
        """
        await self._write(self._packetizer.connection_request(body))

    async def write(self, record: bytes) -> None:
        """Writes a record, split across as many packets as it needs.

        :param record: The record to write.
        :type record: bytes
        :raise pyschlage.exceptions.BleSessionError: When the write fails.
        """
        for packet in self._packetizer.split(record):
            await self._write(packet)

    async def _write(self, packet: bytes) -> None:
        # An acknowledged write, as the app uses. Records above 1024 bytes are
        # additionally blocked by the app, which only matters for firmware
        # images and is not done here.
        try:
            await self._client.write_gatt_char(TX_DATA, packet, response=True)
        except BleakError as ex:
            raise BleSessionError(f"could not write to the lock: {ex}") from ex

    async def read(self) -> bytes:
        """Reads the next record the lock sends.

        :rtype: bytes
        :raise pyschlage.exceptions.BleSessionError: When no record arrives in
            time, when the lock disconnects, or when it sends a packet that
            cannot be reassembled.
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
    """A :class:`pyschlage.aio.LockBackend` that reaches a lock over its radio.

    Only what the lock itself can carry out lives here. Everything the cloud
    service holds -- access codes, logs, users, notifications -- stays with
    :class:`pyschlage.aio.Schlage`.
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

    async def set_locked(self, lock: Lock, locked: bool) -> Lock:
        """Locks or unlocks the device.

        :param lock: The lock to operate.
        :type lock: pyschlage.aio.Lock
        :param locked: True to lock, False to unlock.
        :type locked: bool
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.BleSessionError: When the session is not open.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        report = await self._session.set_locked(locked, self._user_id)
        return merge_lock_state(lock, report)

    async def get_state(self, lock: Lock) -> Lock:
        """Reads the lock's current state over the radio.

        Only what the lock knows about itself is refreshed; everything the
        cloud service holds is carried over from the snapshot given.

        This is deliberately not part of :class:`pyschlage.aio.LockBackend`.
        Reading state from the cloud is
        :meth:`pyschlage.aio.Schlage.get_lock`, and how a caller should choose
        between the two is not settled.

        :param lock: The snapshot to refresh.
        :type lock: pyschlage.aio.Lock
        :rtype: pyschlage.aio.Lock
        :raise pyschlage.exceptions.BleSessionError: When the session is not open.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        return merge_lock_state(lock, await self._session.read_lock_state())

    async def set_setting(self, lock: Lock, setting: Setting, value: int) -> Lock:
        """Writes one of the lock's settings.

        The lock does not report the setting back, so the returned snapshot
        carries what was asked for rather than what the lock stored.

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
        # A bool passes for an int but encodes as CBOR true or false, where the
        # lock expects an integer.
        value = int(value)
        await self._session.write_trait(
            uweave.TRAIT_LOCK_CONFIG, attribute, value, self._user_id
        )
        return replace(lock, **{setting.value: field_type(value)})


ALLEGION_COMPANY_ID = 0x013B
"""Company id the locks advertise their manufacturer data under."""

# The MAC sits at a fixed offset in that payload, whatever else it holds.
_ADVERTISED_MAC = slice(7, 13)

_ADVERTISED_NAME_PREFIX = "SCHLAGE"
_SERIAL_IN_NAME = 8


def advertised_mac(advertisement: Any) -> str | None:
    """Returns the MAC a lock advertises, formatted as the cloud reports it.

    :param advertisement: A bleak ``AdvertisementData``.
    :rtype: str or None
    """
    payload = (advertisement.manufacturer_data or {}).get(ALLEGION_COMPANY_ID)
    if payload is None or len(payload) < _ADVERTISED_MAC.stop:
        return None
    return bytes(payload[_ADVERTISED_MAC]).hex(":").upper()


def advertised_name(lock: Lock) -> str | None:
    """Returns the name a lock advertises itself under, if it can be derived.

    A lock advertises ``SCHLAGE`` followed by the last eight hex digits of its
    serial number, which the cloud reports. Observed on a BE489WB and a
    BE499WB2, and specified nowhere -- the app never matches on a name, so
    this has no second source and a model that names itself differently would
    break it silently. :attr:`pyschlage.aio.Lock.device_uid` is the mechanism
    with a source; prefer it.

    The name is upper-cased. The cloud reports the serial's hex in lower case
    and the lock advertises it in upper, so comparing the two as they come
    never matches.

    :param lock: The lock to name.
    :type lock: pyschlage.aio.Lock
    :rtype: str or None
    """
    serial = lock.serial_number
    if not serial or len(serial) < _SERIAL_IN_NAME:
        return None
    return f"{_ADVERTISED_NAME_PREFIX}{serial[-_SERIAL_IN_NAME:]}".upper()


def _same_address(left: str | None, right: str | None) -> bool:
    """Compares two addresses that may be spelled three different ways.

    One address reaches this library in three formats, so folding case and
    dropping separators is load-bearing rather than defensive:

    ===============  ====================  ========================
    ``macAddress``   ``F0:42:8B:10:71:B1`` colons, upper case
    ``deviceUid``    ``e92a3877019d``      bare hex, lower case
    advertisement    ``E9:2A:38:77:01:9D`` colons, upper case
    ===============  ====================  ========================

    ``deviceUid`` has no separators because the cloud stores the scanner's own
    formatting of the advertisement bytes, a zero-padded hex digit pair per
    byte with nothing between them. Comparing any two of these as they arrive
    would not match.
    """
    if not left or not right:
        return False
    strip = str.maketrans("", "", ":-. ")
    return left.lower().translate(strip) == right.lower().translate(strip)


def matches(lock: Lock, device: BLEDevice, advertisement: Any) -> bool:
    """Whether an advertisement is this lock's.

    Three identifiers, in the order the evidence supports. ``macAddress`` is
    what the app matches on first, and it is right wherever a lock advertises
    the address the cloud knows -- a BE489WB does. An Encode Plus does not: it
    advertises its Bluetooth radio's address, which the cloud reports
    separately as ``deviceUid``, and the app falls back to comparing that for
    exactly that family. The serial-derived name is last because it is an
    observation with no second source, unlike the other two.

    Nothing matches on a name alone being Schlage-ish: two locks both
    advertise as ``SCHLAGE...``, and connecting to the wrong one produces a
    handshake that passes its first step and then dies, which reads exactly
    like a protocol bug.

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
    """Scans for anything advertising as an Allegion device.

    The scan is deliberately unfiltered. Filtering on the uWeave service finds
    nothing: an advertisement has 31 bytes to spend and the locks do not spend
    them naming a service they hold, and bleak discards any advertisement
    carrying no service UUIDs once a filter is set.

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
    """Scans for one lock and returns its device, or None if it is not there.

    This returns as soon as the lock is seen.

    A lock that is asleep does not advertise; a keypad press wakes it.

    :param lock: The lock to look for.
    :type lock: pyschlage.aio.Lock
    :param timeout: Seconds to scan for before giving up.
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

    The session is torn down on exit, and the radio link dropped if this
    opened it. A client passed in must already be connected, and is left
    connected for its owner to close.

    :param device: The lock, its address, or a connected client for it.
    :type device: bleak.backends.device.BLEDevice or bleak.BleakClient or str
    :param sat: The lock's SAT macaroon, as the hex the cloud service reports
        in :attr:`pyschlage.aio.Lock.sat` or as the bytes it decodes to.
    :type sat: str or bytes
    :param cat: The lock's Cloud Access Token, in the same form, from
        :attr:`pyschlage.aio.Lock.cat`.
    :type cat: str or bytes
    :param user_id: The account making the changes, which the lock records.
    :type user_id: str
    :param mint_cat: Mints a fresh Cloud Access Token, for the case where the
        lock asks for one. :meth:`pyschlage.aio.Schlage.mint_cat` does this
        once the lock is bound to it.
    :type mint_cat: collections.abc.Callable or None
    :param auth_mode: Where the tokens came from.
    :type auth_mode: pyschlage.ble.AuthMode
    :param timeout: Seconds to wait for each record.
    :type timeout: float
    :raise pyschlage.exceptions.BleSessionError: When the handshake fails.
    :raise pyschlage.exceptions.UWeaveError: When the lock rejects the session.
    :raise TypeError: When the device is None, as :func:`find_lock` returns for
        a lock it did not see.
    """
    # Not a check for BleakClient: Home Assistant replaces that class at
    # runtime, so a good client need not be an instance of the one held here.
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
            # A lock that rejects the session drops the link, and unsubscribing
            # from a characteristic on a connection that has gone away raises.
            # Letting that through would replace the handshake failure with a
            # complaint about service discovery, which is how a real diagnosis
            # gets lost. The link is closing regardless.
            with suppress(Exception):
                await channel.stop()
