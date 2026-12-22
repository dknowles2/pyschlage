#!/usr/bin/env python3
"""Test the Bluetooth LE protocol on a real lock.

This script runs the protocol one stage at a time. If a stage fails, the
output tells you which stage. It also prints the raw bytes that you need to
find the cause in the stages that most often fail. A BE489WB and a BE499WB2
have both completed all stages.

By default, the script does not change the lock. It reads the identity,
firmware, battery and state of the lock, and writes nothing. To lock and
unlock a real door, use ``--allow-state-change``. The script then sets the
bolt back to the state that it found.

The script does not use the access code trait. We tried method and attribute
ids on that trait to find how to read it. This added a code to two locks and
deleted all codes on one lock. Do not experiment with it on a door.

Usage::

    uv run python scripts/ble_probe.py --list
    uv run python scripts/ble_probe.py --device-id <id>
    uv run python scripts/ble_probe.py --device-id <id> --allow-state-change
    uv run python scripts/ble_probe.py --watch-flag

``--watch-flag`` is different from the other modes. It runs the first
handshake step again and again, and reports if the lock asks for a new CAT. It
does not need an account, tokens or the cloud. It works on a lock that is not
connected to WiFi, and it does not authorize a session.

The script gets credentials from ``--user`` and a prompt, from
``SCHLAGE_USER`` and ``SCHLAGE_PASSWORD``, or from ``~/.schlage``::

    username=someone@example.com
    password=hunter2
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
import getpass
import os
from pathlib import Path
import secrets
import stat
import sys
import time
import traceback
from typing import Any

import aiohttp
from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
import cbor2

from pyschlage import request
from pyschlage.aio import AiohttpTransport, Schlage, Setting, Transport
from pyschlage.aio.lock import Lock
from pyschlage.auth import Auth
from pyschlage.ble import backend, crypto, framing, session, uweave
from pyschlage.exceptions import BleSessionError

# Reads that do not change the lock, as (label, trait, attribute).
_IDENTITY_READS = (
    ("manufacturer", uweave.TRAIT_LOCK_DATA, uweave.MANUFACTURER_NAME),
    ("model", uweave.TRAIT_LOCK_DATA, uweave.MODEL_NAME),
    ("serial", uweave.TRAIT_LOCK_DATA, uweave.SERIAL_NUMBER),
    ("firmware", uweave.TRAIT_LOCK_DATA, uweave.FIRMWARE_VERSION),
    ("battery level", uweave.TRAIT_LOCK_DATA, uweave.BATTERY_LEVEL),
    ("current time", uweave.TRAIT_LOCK_DATA, uweave.CURRENT_TIME),
)

# Setting reads, which use the method of the lock config group.
_SETTING_READS = (
    ("beeper enabled", uweave.BEEPER_ENABLED[0]),
    ("auto-lock time", uweave.AUTO_LOCK_TIME[0]),
    ("lock-and-leave", uweave.LOCK_AND_LEAVE_ENABLED[0]),
    ("access code length", uweave.ACCESS_CODE_LENGTH[0]),
)


DEFAULT_CREDENTIALS = "~/.schlage"


def read_credentials(path: str) -> dict[str, str]:
    """Reads ``key=value`` lines from a credentials file.

    If the file is missing or cannot be read, this returns an empty dict and
    does not fail, because the caller can still ask for the credentials. It
    skips blank lines and ``#`` comments. Keys are not case-sensitive. Only
    the first ``=`` splits a line, so a password can contain ``=``.

    :param path: The path of the file. ``~`` is expanded.
    :type path: str
    :rtype: dict[str, str]
    """
    expanded = Path(path).expanduser()
    try:
        text = expanded.read_text()
    except FileNotFoundError:
        return {}
    except OSError as ex:
        log(f"  WARNING: cannot read {expanded}: {ex}")
        return {}

    mode = expanded.stat().st_mode
    if mode & (stat.S_IRGRP | stat.S_IROTH):
        log(
            f"  WARNING: {expanded} is readable by others "
            f"({stat.filemode(mode)}). chmod 600 it."
        )

    values = {}
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            log(f"  WARNING: {expanded}:{number} has no '=', ignoring it")
            continue
        values[key.strip().lower()] = value.strip()
    return values


@dataclass
class Report:
    """The result of each stage, for a summary at the end."""

    results: list[tuple[str, str, str]] = field(default_factory=list)

    def record(self, stage: str, outcome: str, detail: str = "") -> None:
        self.results.append((stage, outcome, detail))

    @property
    def failed(self) -> bool:
        return any(outcome == "FAIL" for _, outcome, _ in self.results)

    @property
    def opened_a_session(self) -> bool:
        """Whether a device used the protocol.

        A run that stops at the scan proves nothing about the protocol.
        Before this check, the summary said that it did.
        """
        return any(
            stage == "open a session" and outcome == "ok"
            for stage, outcome, _ in self.results
        )

    def summarize(self) -> None:
        print("\n" + "=" * 72)
        print("SUMMARY")
        print("=" * 72)
        width = max(len(stage) for stage, _, _ in self.results)
        for stage, outcome, detail in self.results:
            line = f"  {outcome:5}  {stage:{width}}"
            if detail:
                line += f"  {detail}"
            print(line)
        print()
        if self.failed:
            print("Something failed. The stage above is where to look; the")
            print("output further up has the bytes.")
        elif self.opened_a_session:
            print("Every stage passed, and a session was opened, so the")
            print("protocol works against this lock.")
        else:
            print("Nothing failed, but no session was opened, so this says")
            print("nothing about whether the protocol works. Only the stages")
            print("listed above ran.")


def log(message: str = "") -> None:
    print(message, flush=True)


def stage(name: str) -> None:
    log()
    log("-" * 72)
    log(f"STAGE: {name}")
    log("-" * 72)


def hexdump(label: str, data: bytes) -> None:
    log(f"  {label} ({len(data)} bytes)")
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        hexpart = " ".join(f"{b:02x}" for b in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        log(f"    {offset:04x}  {hexpart:<47}  {text}")


@contextmanager
def attempt(report: Report, name: str) -> Iterator[list[str]]:
    """Runs a stage and records the result. An error does not stop the script."""
    stage(name)
    detail: list[str] = []
    started = time.monotonic()
    try:
        yield detail
    except Exception as ex:
        elapsed = time.monotonic() - started
        log(f"  FAILED after {elapsed:.1f}s: {type(ex).__name__}: {ex}")
        log()
        traceback.print_exc()
        report.record(name, "FAIL", f"{type(ex).__name__}: {ex}")
        raise SystemExit(1) from ex
    report.record(name, "ok", "; ".join(detail))


# -- Cloud ------------------------------------------------------------------


@asynccontextmanager
async def cloud(user: str, password: str) -> Any:
    """Yields an authenticated client and the transport that it uses."""
    async with aiohttp.ClientSession() as http:
        transport = AiohttpTransport(Auth(user, password), http)
        yield await Schlage.from_transport(transport), transport


def describe_lock(lock: Lock) -> str:
    return (
        f"{lock.device_id}  {lock.device_type:12}  {lock.name!r}  "
        f"model={lock.model_name!r}  "
        f"device_uid={lock.device_uid}  "
        f"sat={len(lock._sat)} chars  cat={len(lock._cat)} chars"
    )


def cat_minter(transport: Transport, device_id: str) -> Callable[[str], Awaitable[str]]:
    """Returns a minter that asks the catStar service for a new CAT."""

    async def mint(value: str) -> str:
        log(f"  lock asked for a fresh CAT; posting value={value}")
        response = await transport.send(request.mint_cat(device_id, value))
        log(f"  catStar returned keys {sorted(response)}")
        return str(response["CAT"])

    return mint


# -- Bluetooth --------------------------------------------------------------


def _normalize_address(value: str) -> str:
    """Removes all characters except hex digits from a MAC, to compare formats."""
    return "".join(c for c in value.lower() if c.isalnum())


async def scan(timeout: float) -> list[tuple[BLEDevice, Any]]:
    """Scans with no filter, and reports all devices in range.

    Do not filter on the uWeave service. bleak discards all advertisements
    that have no service UUIDs. An advertisement has only 31 bytes, so a
    device with a service does not always put its UUID there. The filter
    hides the locks that it is for.
    """
    log(f"  scanning {timeout}s, unfiltered")
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    # bleak reports 127 when the platform gives no RSSI. Without this, that
    # device would sort first, as if it were the nearest device.
    pairs = sorted(
        found.values(),
        key=lambda pair: -200 if pair[1].rssi == 127 else pair[1].rssi,
        reverse=True,
    )
    if not pairs:
        log("  nothing at all, not even unrelated devices")
        return pairs

    log(f"  {len(pairs)} devices in range:")
    for device, adv in pairs:
        bits = [f"rssi={adv.rssi}"]
        if adv.local_name:
            bits.append(f"name={adv.local_name!r}")
        if adv.service_uuids:
            bits.append(f"services={adv.service_uuids}")
        if adv.manufacturer_data:
            vendors = ", ".join(
                f"{company:#06x}:{payload.hex()}"
                for company, payload in adv.manufacturer_data.items()
            )
            bits.append(f"manufacturer={{{vendors}}}")
        if adv.service_data:
            bits.append(f"service_data={sorted(adv.service_data)}")
        log(f"    {device.address}  {'  '.join(bits)}")
    return pairs


ALLEGION_COMPANY_ID = 0x013B
"""Company id of the manufacturer data that the locks advertise."""

# The manufacturer data, after the company id is removed. These offsets are
# for advertisement version 1. A later version puts the same data in TLV
# blocks from offset 3. The app reads the version byte first, and then reads
# the data in the correct format. The flat bytes of version 1 can also be
# read as a TLV chain. The version check prevents this error.
#
# The app does not read offsets 5 and 6 or the bytes after the MAC. In four
# scans of one lock, offsets 5-6 were 00:49, 00:49, 00:49, 00:4a. On a
# different lock they were 00:04, 00:05, 00:05. They possibly are a slow
# counter. We only saw this, and this script does not use it. Only the MAC
# did not change.
_ADVERTISEMENT_VERSION = 0
_ADVERTISEMENT_PLATFORM = slice(1, 3)
_ADVERTISEMENT_COMMISSIONING = 3
_ADVERTISEMENT_SECURITY_VERSION = 4
# The scanner reads the MAC at this offset for all versions.
_ADVERTISEMENT_MAC = slice(7, 13)

_FLAT_ADVERTISEMENT_VERSION = 1

COMMISSIONING_STATES = {
    1: "awaiting factory reset",
    2: "commissioned",
    3: "unconnected",
}

# Platforms that are locks. The enum of the app has many more Allegion
# products. This script needs only these.
LOCK_PLATFORMS = {
    b"\x00\x08": "Leopard",
    b"\x00\x09": "Denali",
    b"\x00\x17": "Jackalope",
    b"\x00\x18": "Encode Lever",
    b"\x00\x29": "WKD",
    b"\x00\x30": "Walton",
    b"\x00\x31": "Gainsborough Selene Entrance",
    b"\x00\x32": "Gainsborough Selene Secure",
    b"\x00\x41": "Schlage Selene Entrance",
}


def allegion_payload(adv: Any) -> bytes | None:
    """Returns the manufacturer data of a lock, if it has any."""
    payload = (adv.manufacturer_data or {}).get(ALLEGION_COMPANY_ID)
    if payload is None or len(payload) <= _ADVERTISEMENT_MAC.stop - 1:
        return None
    return bytes(payload)


def advertised_mac(adv: Any) -> bytes | None:
    """Returns the MAC that a lock advertises, if its payload has one.

    The locks put their MAC at a fixed offset in the manufacturer data. It is
    the only identifier that works on macOS, where Core Bluetooth reports its
    own handles and not addresses. The app reads the MAC at fixed positions
    in the raw advertisement. This works only because all data before it has
    a fixed length. To find the manufacturer data by company id gives the
    same bytes, and is more reliable.
    """
    payload = allegion_payload(adv)
    return None if payload is None else payload[_ADVERTISEMENT_MAC]


def describe_advertisement(adv: Any) -> str | None:
    """Describes what a lock advertises about itself before a connection.

    This decodes only the flat layout of version 1. A later version has the
    same fields in TLV blocks. The bytes of version 1 can also be read as a
    TLV chain, so a read in the wrong format gives incorrect values with no
    error.
    """
    payload = allegion_payload(adv)
    if payload is None:
        return None
    version = payload[_ADVERTISEMENT_VERSION]
    if version != _FLAT_ADVERTISEMENT_VERSION:
        return f"advertisement v{version}, which this does not decode"
    platform = payload[_ADVERTISEMENT_PLATFORM]
    state = payload[_ADVERTISEMENT_COMMISSIONING]
    return (
        f"{LOCK_PLATFORMS.get(platform, 'unknown')} ({platform.hex()}), "
        f"{COMMISSIONING_STATES.get(state, f'commissioning state {state}')}, "
        f"security v{payload[_ADVERTISEMENT_SECURITY_VERSION]}"
    )


def describe_candidates(pairs: list[tuple[BLEDevice, Any]]) -> None:
    """Lists the devices that look like locks, and the MAC of each one."""
    candidates = [
        (device, adv)
        for device, adv in pairs
        if advertised_mac(adv) is not None
        or "schlage" in (adv.local_name or device.name or "").lower()
    ]
    if not candidates:
        log("  nothing in range looks like a Schlage lock")
        return
    log(f"  {len(candidates)} device(s) look like a lock:")
    for device, adv in candidates:
        mac = advertised_mac(adv)
        shown = mac.hex(":") if mac else "no MAC in its payload"
        described = describe_advertisement(adv) or "no Allegion payload"
        log(f"    {device.address}  {adv.local_name!r}")
        log(f"      mac={shown}")
        log(f"      {described}")


async def find_device(lock: Lock, timeout: float, address: str | None) -> BLEDevice:
    """Finds the lock. If it is not found, shows the devices that are in range."""
    if address:
        log(f"  looking for {address} directly")
        device = await BleakScanner.find_device_by_address(address, timeout=timeout)
        if device is None:
            raise RuntimeError(f"no device at {address} within {timeout}s")
        return device

    pairs = await scan(timeout)
    if not pairs:
        raise RuntimeError(
            "the scan saw no Bluetooth devices at all. A Mac in a normal room "
            "sees several, so this is more likely a permission problem than an "
            "empty room: check System Settings > Privacy & Security > "
            "Bluetooth for your terminal."
        )

    for candidate, adv in pairs:
        if backend.matches(lock, candidate, adv):
            log(f"  matched {candidate.address}")
            log(f"    it says: {describe_advertisement(adv)}")
            return candidate

    describe_candidates(pairs)
    raise RuntimeError(
        f"{len(pairs)} devices are in range and none is {lock.name!r}, "
        f"which advertises either {lock.mac_address} or "
        f"{backend.advertised_name(lock)!r}. Guessing is worse than stopping: "
        "a lock that is not this one answers the handshake's first step and "
        "then goes silent, which looks like a protocol bug.\n\n"
        "If a candidate above is the right lock, --address <address> settles "
        "it, since only the lock a SAT was issued for can answer step 2.\n\n"
        "Otherwise it is not advertising: press a keypad key and re-run."
    )


HANDSHAKE_VARIANTS = ("fragmented", "single", "raw", "unwrapped")


async def describe_connection(client: BleakClient) -> None:
    """Reports the state of the connection before the script writes to it."""
    log(f"  MTU: {client.mtu_size} bytes")
    chars = [c.uuid.lower() for s in client.services for c in s.characteristics]
    for name, uuid in (("RxData", backend.RX_DATA), ("TxData", backend.TX_DATA)):
        present = uuid.lower() in chars
        log(f"  {name} {uuid}: {'present' if present else 'MISSING'}")
        if not present:
            raise RuntimeError(f"{name} is not on this device")


NO_CONNECTION = "could not connect"
NO_REPLY = "connected, no reply to step 2"
WRONG_TAG = "connected, replied with the wrong tag"
MATCHED = "matched"


async def connect_with_retries(
    device: BLEDevice, attempts: int, timeout: float
) -> BleakClient:
    """Connects, with retries, because a distant lock often refuses the first try."""
    for attempt in range(1, attempts + 1):
        client = BleakClient(device, timeout=timeout)
        try:
            await client.__aenter__()
        except Exception as ex:  # noqa: BLE001 - retrying is the point
            log(f"    connect attempt {attempt}/{attempts}: {type(ex).__name__}: {ex}")
            continue
        log(f"    connected on attempt {attempt}")
        return client
    raise RuntimeError(f"could not connect in {attempts} attempts")


async def try_handshake(
    device: BLEDevice, sat: bytes, timeout: float, variant: str, attempts: int
) -> str:
    """Runs handshake steps 1 and 2 in one way, and reports the result.

    Returns one of :data:`NO_CONNECTION`, :data:`NO_REPLY`,
    :data:`WRONG_TAG` or :data:`MATCHED`. These results mean very different
    things. Only the last two tell us about the protocol. The first tells us
    nothing.
    """
    log(f"  variant: {variant}")
    try:
        client = await connect_with_retries(device, attempts, timeout)
    except RuntimeError as ex:
        log(f"    {ex}")
        return NO_CONNECTION

    try:
        await describe_connection(client)
        channel = backend.GattChannel(client, timeout=timeout)
        await channel.start()
        try:
            packetizer = framing.Packetizer()
            client_random = secrets.token_bytes(crypto.RANDOM_LEN)
            body = session._CONNECTION_REQUEST_PREAMBLE + client_random
            request_packet = packetizer.connection_request(body)
            hexdump("step 1, writing", request_packet)
            await client.write_gatt_char(backend.TX_DATA, request_packet, response=True)
            response = await channel.read()
            hexdump("step 1, lock replied", response)
            flag, server_random = session.parse_connection_response(response)
            log(f"    flag={flag}  server_random={server_random.hex()}")

            record, sat_tag = crypto.extend_sat(sat, client_random, server_random)
            if variant == "unwrapped":
                record = cbor2.loads(record)
                log("    sending the macaroon without its outer byte string")
            log(f"    step 2 record is {len(record)} bytes")

            if variant in ("fragmented", "unwrapped"):
                packets = packetizer.split(record)
                log(f"    as {len(packets)} framed packets")
                for packet in packets:
                    await client.write_gatt_char(backend.TX_DATA, packet, response=True)
            elif variant == "single":
                packet = bytes([framing.SINGLE]) + record
                log(f"    as one framed write of {len(packet)} bytes")
                await client.write_gatt_char(backend.TX_DATA, packet, response=True)
            else:
                log(f"    as one unframed write of {len(record)} bytes")
                await client.write_gatt_char(backend.TX_DATA, record, response=True)

            expected = crypto.session_tag(sat_tag, 2, client_random, server_random)
            try:
                reply = await channel.read()
            except Exception as ex:  # noqa: BLE001 - any failure is a result
                log(f"    no usable reply: {type(ex).__name__}: {ex}")
                return NO_REPLY
            hexdump("step 2, lock replied", reply)
            if reply == expected:
                log("    the tag matches: this lock holds the SAT's secret")
                return MATCHED
            log("    answered, but not with the expected tag")
            return WRONG_TAG
        finally:
            # A lock that rejects a session disconnects, and then unsubscribe
            # raises an error. If we let that error through, it would replace
            # the real result with an error about service discovery.
            with suppress(Exception):
                await channel.stop()
    finally:
        with suppress(Exception):
            await client.__aexit__(None, None, None)


async def mint_cat_without_a_lock(
    report: Report, lock: Lock, transport: Transport
) -> None:
    """Tests the catStar call without a lock.

    The service needs a value that contains the nonce of the lock. Without a
    lock there is no nonce, so this function sends a nonce that it makes. This
    still tests all of the cloud side: the request format, the different
    host, the authentication and the response parsing. It does not test if a
    lock accepts the result. For that, you need a lock that asks for a new
    CAT.
    """
    stage("mint a fresh CAT from catStar, with a fabricated nonce")
    fabricated = secrets.token_bytes(crypto.RANDOM_LEN)
    log("  no lock involved, so the nonce below is made up")
    for candidate in (1, 0):
        value = (bytes([candidate]) + fabricated).hex()
        log(f"  posting a value for flag byte {candidate}")
        try:
            response = await transport.send(request.mint_cat(lock.device_id, value))
        except Exception as ex:  # noqa: BLE001 - the error is the result
            log(f"    refused: {type(ex).__name__}: {ex}")
            continue
        log(f"    catStar answered with keys {sorted(response)}")
        minted = crypto.decode_token(str(response["CAT"]))
        attributes_cat = crypto.decode_token(lock._cat)
        log(f"    the CAT decodes to {len(minted)} bytes")
        log(f"    the one in the lock's attributes is {len(attributes_cat)}")
        log(f"    they differ: {minted != attributes_cat}")
        report.record(
            "mint a fresh CAT from catStar",
            "ok",
            f"{len(minted)} bytes, flag byte {candidate}",
        )
        return
    report.record("mint a fresh CAT from catStar", "FAIL", "no CAT minted")


async def try_minted_cat(
    report: Report,
    device: BLEDevice,
    lock: Lock,
    transport: Transport,
    timeout: float,
    attempts: int,
) -> None:
    """Tests as much of the new-CAT path as possible, with a lock that does
    not ask for a new CAT.

    The lock sets a byte in its reply to the connection request when it needs
    a new CAT. Both of our locks always set this byte to zero. Thus, we can
    test only one half of the path. The catStar call is a cloud request, so we
    can test it now. To find if a lock accepts a CAT made for a challenge that
    it did not send, we need a lock that asks.

    This function reports the last step that it reached. An earlier version
    reported each failure as a lock that refused a new CAT. That was wrong
    when the script did not get as far as sending one.
    """
    name = "mint a fresh CAT from catStar"
    stage(name)
    client = None
    reached = "nothing"
    try:
        client = await connect_with_retries(device, attempts, timeout)
        reached = "connected"
        channel = backend.GattChannel(client, timeout=timeout)
        await channel.start()
        packetizer = framing.Packetizer()
        client_random = secrets.token_bytes(crypto.RANDOM_LEN)
        body = session._CONNECTION_REQUEST_PREAMBLE + client_random
        await client.write_gatt_char(
            backend.TX_DATA, packetizer.connection_request(body), response=True
        )
        flag, server_random = session.parse_connection_response(await channel.read())
        reached = "handshake step 1"
        log(f"  the lock's flag is {flag}")
        if flag:
            log("  it is asking for a fresh CAT, so this is the real path")
        else:
            log(
                "  it is not asking, so the value below is fabricated and the "
                "lock may well refuse the result"
            )

        minted = None
        for candidate in dict.fromkeys((flag, 1)):
            value = (bytes([candidate]) + server_random).hex()
            log(f"  posting value for flag byte {candidate}")
            try:
                response = await transport.send(request.mint_cat(lock.device_id, value))
            except Exception as ex:  # noqa: BLE001 - the error is the result
                log(f"    refused: {type(ex).__name__}: {ex}")
                continue
            log(f"    catStar answered with keys {sorted(response)}")
            minted = crypto.decode_token(str(response["CAT"]))
            log(f"    the CAT decodes to {len(minted)} bytes")
            log(f"    the attributes one is {len(crypto.decode_token(lock._cat))}")
            break

        if minted is None:
            log("  catStar minted nothing, so the request shape is wrong")
            report.record(name, "FAIL", "catStar minted nothing")
            return
        reached = "a minted CAT"
        report.record(name, "ok", f"{len(minted)} bytes")

        name = "authorize a session with the minted CAT"
        stage(name)
        record, sat_tag = crypto.extend_sat(
            crypto.decode_token(lock._sat), client_random, server_random
        )
        for packet in packetizer.split(record):
            await client.write_gatt_char(backend.TX_DATA, packet, response=True)
        if await channel.read() != crypto.session_tag(
            sat_tag, 2, client_random, server_random
        ):
            raise RuntimeError("the lock's handshake reply did not verify")
        reached = "handshake step 2"
        key, session_id = crypto.derive_session(client_random, server_random, sat_tag)
        sess = session.Session(channel)
        sess._cipher = crypto.RecordCipher(key, session_id)
        await sess._exchange(uweave.authorize_cat(minted))
        reached = "an authorized session"
        log("  the lock accepted it")
        model = await sess.read_trait(uweave.TRAIT_LOCK_DATA, uweave.MODEL_NAME)
        log(f"  and answered a read afterwards: model={model!r}")
        report.record(name, "ok", "accepted")
    except Exception as ex:  # noqa: BLE001 - a probe reports rather than crashes
        log(f"  {type(ex).__name__}: {ex}")
        log(f"  it got as far as: {reached}")
        if reached in ("a minted CAT", "handshake step 2"):
            log(
                "  So catStar minted one and the lock would not take it. That "
                "is the expected outcome for a lock that never asked, not a "
                "defect: the token is bound to a challenge this lock never "
                "issued, and refusing it is the binding working."
            )
        elif reached in ("nothing", "connected"):
            log(
                "  It never completed the handshake's first step, so nothing "
                "here is about CATs at all. A lock will not always take a "
                "fresh connection straight after a session; run with "
                "--no-bluetooth --mint-cat to test the catStar call on its "
                "own, or run --mint-cat without the other stages."
            )
        report.record(name, "FAIL", f"{reached}: {type(ex).__name__}")
    finally:
        if client is not None:
            with suppress(Exception):
                await client.__aexit__(None, None, None)


async def find_handshake_variant(
    report: Report,
    device: BLEDevice,
    sat: bytes,
    timeout: float,
    only: str | None,
    attempts: int,
) -> str | None:
    """Tries each way to write step 2 until the lock answers.

    If a variant could not connect, it tells us nothing about the protocol.
    Thus, the report says that it did not connect, not that the framing
    failed.
    """
    variants = (only,) if only else HANDSHAKE_VARIANTS
    outcomes = {}
    for variant in variants:
        assert variant is not None
        name = f"handshake step 2 as {variant}"
        stage(name)
        try:
            outcome = await try_handshake(device, sat, timeout, variant, attempts)
        except Exception as ex:  # noqa: BLE001 - try the next variant anyway
            log(f"  {type(ex).__name__}: {ex}")
            outcome = f"{type(ex).__name__}: {ex}"
        outcomes[variant] = outcome
        if outcome == MATCHED:
            report.record(name, "ok", outcome)
            return variant
        report.record(name, "FAIL", outcome)

    if all(outcome == NO_CONNECTION for outcome in outcomes.values()):
        log()
        log("Nothing connected, so none of this says anything about the")
        log("protocol. A weak link or a lock that drops connections looks")
        log("the same as a lock refusing to talk. Move closer, or raise")
        log("--connect-attempts, and try again.")
    elif NO_CONNECTION in outcomes.values():
        log()
        log("Some variants never connected, so they were not tested at all:")
        for variant, outcome in outcomes.items():
            log(f"  {variant}: {outcome}")
        log("Only a variant that connected and got no reply is evidence")
        log("against that framing.")
    return None


async def run_session_stages(
    args: argparse.Namespace,
    report: Report,
    lock: Lock,
    device: BLEDevice,
    user_id: str,
    mint: Callable[[str], Awaitable[str]],
) -> None:
    """Opens a session and runs all stages that need one."""
    with attempt(report, "open a session") as detail:
        client = BleakClient(device)
        await client.__aenter__()
        channel = backend.GattChannel(client, timeout=args.timeout)
        await channel.start()
        sess = session.Session(channel, mint)
        await sess.open(lock._sat, lock._cat)
        detail.append("handshake verified, CAT authorized")
        log("  session open: the lock proved it holds the SAT's secret")

    try:
        ble = backend.BleBackend(sess, user_id)

        with attempt(report, "read identity and firmware") as detail:
            for label, trait, attribute in _IDENTITY_READS:
                value = await sess.read_trait(trait, attribute)
                log(f"  {label:18} = {value!r}")
            detail.append(f"{len(_IDENTITY_READS)} reads")

        with attempt(report, "read settings") as detail:
            for label, attribute in _SETTING_READS:
                value = await sess.read_trait(
                    uweave.TRAIT_LOCK_CONFIG, attribute, uweave.METHOD_2
                )
                log(f"  {label:18} = {value!r}")
            detail.append(f"{len(_SETTING_READS)} reads")

        with attempt(report, "read lock state") as detail:
            raw = await sess.read_lock_state()
            log(f"  report = {raw!r}")
            if isinstance(raw, dict):
                known = {
                    value
                    for name, value in vars(uweave).items()
                    if name.startswith("REPORT_")
                }
                unknown = sorted(set(raw) - known)
                if unknown:
                    log(
                        "  keys nothing has identified: "
                        + ", ".join(f"{k}={raw[k]!r}" for k in unknown)
                    )
            refreshed = await ble.get_state(lock)
            log(
                f"  merged: is_locked={refreshed.is_locked} "
                f"is_jammed={refreshed.is_jammed} "
                f"battery_level={refreshed.battery_level} "
                f"battery_low_state={refreshed.battery_low_state} "
                f"alarm_mode={refreshed.alarm_mode} "
                f"operating_mode={refreshed.operating_mode} "
                f"door_state={refreshed.door_state}"
            )

            # Bluetooth and the cloud must report the same bolt state. If they
            # do not, one value is wrong. The report above shows which.
            if lock.is_locked is None:
                log("  the cloud has no lock state to compare against")
            elif lock.is_locked == refreshed.is_locked:
                log(f"  agrees with the cloud (is_locked={lock.is_locked})")
            else:
                log(
                    f"  DISAGREES with the cloud: cloud says "
                    f"is_locked={lock.is_locked}, the lock says "
                    f"{refreshed.is_locked}. Look at the bolt to see which is "
                    "right."
                )
                detail.append("disagrees with the cloud")
            detail.append(f"is_locked={refreshed.is_locked}")
            lock = refreshed

        if not args.allow_state_change:
            log()
            log("Skipping lock and unlock. Pass --allow-state-change to try")
            log("them; the bolt will move, and the original state is restored.")
            report.record("operate the bolt", "skip", "--allow-state-change off")
            return

        was_locked = lock.is_locked
        with attempt(report, "operate the bolt") as detail:
            target = not was_locked
            log(f"  lock reports is_locked={was_locked}; asking for {target}")
            moved = await ble.set_locked(lock, target)
            log(f"  the write's own reply says is_locked={moved.is_locked}")

            # A second read finds a write that the lock accepted but did not
            # do, or a bolt that is still moving. It cannot find an inverted
            # state mapping. If the code writes and reads with the same wrong
            # mapping, the read gives the expected value. Only the bolt shows
            # the real state. That is why the script tells you to look at it.
            confirmed = await ble.get_state(moved)
            log(f"  a fresh read says is_locked={confirmed.is_locked}")
            if confirmed.is_locked is not target:
                log(
                    "  NOTE: the lock did not settle on the state asked for. "
                    "It may still be moving."
                )
            log(
                f"  LOOK AT THE BOLT: it should now be {'locked' if target else 'unlocked'}."
            )
            detail.append(f"{was_locked} -> {confirmed.is_locked}")
            moved = confirmed

        if was_locked is not None:
            with attempt(report, "restore the original state") as detail:
                restored = await ble.set_locked(moved, was_locked)
                log(f"  back to is_locked={restored.is_locked}")
                detail.append(f"is_locked={restored.is_locked}")

        with attempt(report, "write a setting and put it back") as detail:
            # The beeper is the setting with the smallest effect. The second
            # read proves that the lock did the write, not only accepted it.
            # But it has the same problem as the bolt: an int-boolean that is
            # inverted in both directions reads back correctly. To check it,
            # look at the setting in the phone app, as you look at the bolt.
            before = await sess.read_trait(
                uweave.TRAIT_LOCK_CONFIG, uweave.BEEPER_ENABLED[0], uweave.METHOD_2
            )
            log(f"  beeper enabled is {before!r}")
            target_value = 0 if before else 1
            log(f"  writing {target_value}")
            await ble.set_setting(lock, Setting.BEEPER_ENABLED, target_value)
            after = await sess.read_trait(
                uweave.TRAIT_LOCK_CONFIG, uweave.BEEPER_ENABLED[0], uweave.METHOD_2
            )
            log(f"  reads back as {after!r}")
            if int(after) != target_value:
                raise RuntimeError(
                    f"wrote {target_value} but the lock reports {after!r}"
                )
            log(f"  putting it back to {before!r}")
            await ble.set_setting(lock, Setting.BEEPER_ENABLED, int(before))
            final = await sess.read_trait(
                uweave.TRAIT_LOCK_CONFIG, uweave.BEEPER_ENABLED[0], uweave.METHOD_2
            )
            log(f"  restored to {final!r}")
            detail.append(f"{before!r} -> {after!r} -> {final!r}")
    finally:
        await channel.stop()
        await client.__aexit__(None, None, None)


# -- Driver -----------------------------------------------------------------


async def read_connection_flag(device: BLEDevice, timeout: float, attempts: int) -> int:
    """Runs only handshake step 1 and returns the random-value flag of the
    lock.

    Step 1 needs only a random nonce. It does not need a SAT, a CAT or an
    account. This is important for the flag, for two reasons. It works on a
    lock that is not connected to WiFi, as occurs immediately after a battery
    change. Also, it does not authorize a session, so the lock still accepts
    the next connection.
    """
    client = await connect_with_retries(device, attempts, timeout)
    try:
        channel = backend.GattChannel(client, timeout=timeout)
        await channel.start()
        try:
            body = session._CONNECTION_REQUEST_PREAMBLE + secrets.token_bytes(
                crypto.RANDOM_LEN
            )
            packet = framing.Packetizer().connection_request(body)
            await client.write_gatt_char(backend.TX_DATA, packet, response=True)
            flag, _ = session.parse_connection_response(await channel.read())
            return flag
        finally:
            with suppress(Exception):
                await channel.stop()
    finally:
        with suppress(Exception):
            await client.__aexit__(None, None, None)


async def find_any_lock(timeout: float, address: str | None) -> BLEDevice:
    """Finds a lock by its Allegion payload, without the cloud.

    :func:`find_device` compares an advertisement with a known lock, which
    needs the account. The flag watch intentionally does not use the account.
    Thus, this function finds Allegion advertisements, and there must be only
    one.
    """
    if address:
        device = await BleakScanner.find_device_by_address(address, timeout=timeout)
        if device is None:
            raise RuntimeError(f"no device at {address} within {timeout}s")
        return device

    pairs = [(d, adv) for d, adv in await scan(timeout) if allegion_payload(adv)]
    if not pairs:
        raise RuntimeError(
            "no Allegion advertisements in range. A lock that has just "
            "rebooted may take a few seconds, and one that is idle may need a "
            "keypad press to start advertising."
        )
    if len(pairs) > 1:
        describe_candidates([p for p in pairs])
        raise RuntimeError(
            f"{len(pairs)} locks are in range, so which to watch is ambiguous: "
            "name one with --address."
        )
    device, adv = pairs[0]
    log(f"  watching {device.address}")
    log(f"    it says: {describe_advertisement(adv)}")
    return device


async def watch_flag(args: argparse.Namespace) -> int:
    """Runs handshake step 1 again and again, and reports each flag value.

    This is the full test for the question "when does a lock ask for a new
    CAT?". The lock sets the flag before the app sends more than its nonce.
    Thus, we cannot send a request that causes it. We can only watch the flag
    while the lock does different things. Many polls are better than one run,
    because one run can miss a value that occurs for a short time, for
    example during a reboot.
    """
    stage("watch the connection response's random-value flag")
    log("  step 1 only: nothing is authorized and no door moves")
    seen: dict[int, int] = {}
    polls = 0
    try:
        while not args.watch_count or polls < args.watch_count:
            polls += 1
            stamp = time.strftime("%H:%M:%S")
            try:
                # Find the device again on each poll. After a reboot, the
                # scanner sees the lock as a new device.
                device = await find_any_lock(args.scan_timeout, args.address)
                flag = await read_connection_flag(
                    device, args.timeout, args.connect_attempts
                )
            except Exception as ex:  # noqa: BLE001 - a miss is a normal result
                log(f"  {stamp}  no answer: {type(ex).__name__}: {ex}")
            else:
                seen[flag] = seen.get(flag, 0) + 1
                note = "  <-- it is asking for a fresh CAT" if flag else ""
                log(f"  {stamp}  flag={flag}{note}")
            if not args.watch_count or polls < args.watch_count:
                await asyncio.sleep(args.watch_interval)
    except KeyboardInterrupt:
        log("  interrupted")

    log()
    if not seen:
        log(f"{polls} polls, none of which got an answer.")
        return 1
    tally = ", ".join(f"flag={flag} {count}x" for flag, count in sorted(seen.items()))
    log(f"{polls} polls: {tally}")
    if set(seen) == {0}:
        log(
            "Only zero, so nothing was observed to ask. That is not evidence "
            "that nothing can: the trigger is unknown, and a watch that sees "
            "nothing cannot tell a lock that never asks from one that asks "
            "under conditions this did not reach."
        )
        return 0
    log(
        "A non-zero flag was observed. The value is the challenge the token "
        "must be minted against, so the next step is a run with --mint-cat "
        "while the lock is still in that state."
    )
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--user", help="Schlage account email.")
    parser.add_argument(
        "--credentials",
        default=DEFAULT_CREDENTIALS,
        help=(
            "File holding username= and password= lines "
            f"(default: {DEFAULT_CREDENTIALS})."
        ),
    )
    parser.add_argument("--list", action="store_true", help="List locks and exit.")
    parser.add_argument("--device-id", help="Which lock to probe.")
    parser.add_argument(
        "--address",
        help="Skip the scan and connect to this address or Core Bluetooth id.",
    )
    parser.add_argument(
        "--scan-timeout", type=float, default=15.0, help="Seconds to scan."
    )
    parser.add_argument(
        "--scan-only",
        action="store_true",
        help="Dump every device in range and stop, without connecting.",
    )
    parser.add_argument(
        "--handshake-variant",
        choices=HANDSHAKE_VARIANTS,
        help="Try only this way of writing handshake step 2.",
    )
    parser.add_argument(
        "--connect-attempts",
        type=int,
        default=4,
        help="How many times to try connecting before giving up on a variant.",
    )
    parser.add_argument(
        "--timeout", type=float, default=30.0, help="Seconds to wait per record."
    )
    parser.add_argument(
        "--no-bluetooth",
        action="store_true",
        help=(
            "Run only the stages that need no radio. With --mint-cat that is "
            "the catStar call, which needs no lock either."
        ),
    )
    parser.add_argument(
        "--mint-cat",
        action="store_true",
        help=(
            "Ask catStar for a fresh CAT and try to authorize with it. The "
            "lock decides whether one is needed and has not asked, so the "
            "cloud half is what this really tests. Needs its own connection, "
            "which a lock will not always grant straight after a session, so "
            "prefer --mint-cat-only or --no-bluetooth --mint-cat."
        ),
    )
    parser.add_argument(
        "--mint-cat-only",
        action="store_true",
        help="Skip the session stages, so --mint-cat gets the only connection.",
    )
    parser.add_argument(
        "--watch-flag",
        action="store_true",
        help=(
            "Poll handshake step 1 and report the random-value flag each "
            "time, until interrupted. Needs no account and no tokens, so it "
            "works on a lock that is offline, and authorizes nothing."
        ),
    )
    parser.add_argument(
        "--watch-interval",
        type=float,
        default=20.0,
        help="Seconds between polls of --watch-flag.",
    )
    parser.add_argument(
        "--watch-count",
        type=int,
        default=0,
        help="How many times --watch-flag polls; 0 means until interrupted.",
    )
    parser.add_argument(
        "--allow-state-change",
        action="store_true",
        help="Lock and unlock the lock, then restore the state found.",
    )
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    report = Report()

    log(f"pyschlage BLE probe, {time.strftime('%Y-%m-%d %H:%M:%S')}")
    log(f"platform: {sys.platform}")

    if args.watch_flag:
        # This is intentionally before the credentials. This mode does not
        # use the cloud. If it asked for a password that it does not use, it
        # would give a false idea of what it does.
        return await watch_flag(args)

    # Order: command-line options, then the environment, then the file, then a prompt.
    stored = read_credentials(args.credentials)
    if stored:
        log(f"  read credentials from {Path(args.credentials).expanduser()}")
    user = args.user or os.environ.get("SCHLAGE_USER") or stored.get("username")
    password = os.environ.get("SCHLAGE_PASSWORD") or stored.get("password")
    if not user:
        user = input("Schlage account email: ").strip()
    if not password:
        password = getpass.getpass("Schlage password: ")

    async with cloud(user, password) as (schlage, transport):
        with attempt(report, "authenticate and list locks") as detail:
            locks = await schlage.get_locks()
            for candidate in locks:
                log(f"  {describe_lock(candidate)}")
            detail.append(f"{len(locks)} locks")

        if args.list:
            report.summarize()
            return 0

        with attempt(report, "pick a lock and check its tokens") as detail:
            if args.device_id:
                chosen = [lk for lk in locks if lk.device_id == args.device_id]
                if not chosen:
                    raise RuntimeError(f"no lock with id {args.device_id}")
                lock = chosen[0]
            elif len(locks) == 1:
                lock = locks[0]
            else:
                raise RuntimeError(
                    "more than one lock; choose with --device-id (see --list)"
                )
            log(f"  {describe_lock(lock)}")
            if not lock._sat:
                raise RuntimeError(
                    "this lock reports no SAT, so no session can be opened"
                )
            if not lock._cat:
                raise RuntimeError("this lock reports no CAT")
            try:
                sat_bytes = crypto.decode_token(lock._sat)
                cat_bytes = crypto.decode_token(lock._cat)
            except BleSessionError as ex:
                raise RuntimeError(
                    f"a token is not hex, so the encoding is wrong: {ex}"
                ) from ex
            log(f"  SAT decodes to {len(sat_bytes)} bytes, CAT to {len(cat_bytes)}")
            detail.append(f"sat={len(sat_bytes)}B cat={len(cat_bytes)}B")

        with attempt(report, "parse the SAT macaroon") as detail:
            macaroon = crypto.Macaroon.decode(sat_bytes)
            log(f"  caveats: {macaroon.caveats}")
            # All session keys come from the tag, so it is secret. People paste
            # this output into bug reports, so we never print the tag.
            log(f"  tag: {len(macaroon.tag)} bytes, not shown")

            # This is the most important check, and it needs no Bluetooth.
            # The SAT is one CBOR byte string that contains the macaroon. If
            # we encode the macaroon again with no changes, we must get the
            # same bytes. If we do not, the encoding is wrong and the
            # handshake cannot work.
            inner = cbor2.loads(sat_bytes)
            reencoded = macaroon.encode()
            matches = reencoded == inner
            log(f"  re-encodes to the service's own bytes: {matches}")
            if not matches:
                log("  the tag is zeroed out in both dumps")
                blank = bytes(len(macaroon.tag))
                sent = inner if isinstance(inner, bytes) else b""
                hexdump("service sent", sent.replace(macaroon.tag, blank))
                hexdump("we re-encoded", reencoded.replace(macaroon.tag, blank))
                raise RuntimeError(
                    "the macaroon does not re-encode to what the service sent, "
                    "so the encoding is wrong"
                )
            detail.append(
                f"{len(macaroon.caveats)} caveats, {len(macaroon.tag)}B tag, "
                "re-encodes exactly"
            )

        if args.scan_only:
            with attempt(report, "scan for anything in range") as detail:
                pairs = await scan(args.scan_timeout)
                matched = next(
                    (d for d, a in pairs if backend.matches(lock, d, a)), None
                )
                detail.append(f"{len(pairs)} devices")
                if matched is not None:
                    detail.append(f"matched {matched.address}")
            report.summarize()
            return 0

        if args.no_bluetooth:
            if args.mint_cat:
                await mint_cat_without_a_lock(report, lock, transport)
            else:
                log()
                log("Nothing else here runs without Bluetooth. Add --mint-cat")
                log("to test the catStar call, which does not need a lock.")
            report.summarize()
            return 1 if report.failed else 0

        with attempt(report, "find the lock over Bluetooth") as detail:
            device = await find_device(lock, args.scan_timeout, args.address)
            log(f"  using {device.address} {device.name!r}")
            detail.append(str(device.address))

        variant = await find_handshake_variant(
            report,
            device,
            sat_bytes,
            args.timeout,
            args.handshake_variant,
            args.connect_attempts,
        )
        if variant is None:
            log()
            log("No way of writing step 2 got an answer. The hexdumps above")
            log("are what went out and what came back, if anything.")
            report.summarize()
            return 1
        if variant != "fragmented":
            log()
            log(f"NOTE: {variant!r} answered and the library writes")
            log("'fragmented'. pyschlage.ble has to change to match before")
            log("the session stages can run.")
            report.summarize()
            return 1

        # Do this before the session stages, not after. A lock does not
        # always accept a new connection immediately after an authorized
        # session. That refusal looks like a CAT problem, but it is not.
        if args.mint_cat:
            await try_minted_cat(
                report,
                device,
                lock,
                transport,
                args.timeout,
                args.connect_attempts,
            )

        if not args.mint_cat_only:
            await run_session_stages(
                args,
                report,
                lock,
                device,
                schlage.user_id,
                cat_minter(transport, lock.device_id),
            )

    report.summarize()
    return 1 if report.failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
