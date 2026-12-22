"""Account-free commissioning of a Schlage Sense BE479."""

# SPDX-License-Identifier: Apache-2.0
#
# Third-party notice for the pairing exchange adapted from
# https://github.com/huguesb/schlage-uweave only:
#
# MIT License
#
# Copyright (c) 2026 Hugues Bruant <hugues@betakappaphi.com>
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from hashlib import sha256
import re
import struct
import time
from typing import Any, Literal

import cbor2
from Crypto.Cipher import AES
from Crypto.PublicKey import ECC

from ..exceptions import BleSessionError
from . import crypto, framing, uweave
from .session import RecordChannel, Session

_API_PAIRING_START = 2
_API_PAIRING_CONFIRM = 3
_API_CLAIM_START = 24
_API_CLAIM_CONFIRM = 25
_VERSION_1 = 1
_SECURITY_MODE_UNSECURED = 0
_P224_COORD_LEN = 28
_MAX_TOKEN_LEN = 512

_M = bytes.fromhex(
    "4d48c8ea8d23392e07e851fa6aa82048094e051372499c6fba62a74b6c185cab"
    "d52e2e8a9e2d21b0ec4ee141211fe29d64ea4d04463ae833"
)
_N = bytes.fromhex(
    "0b1cfc6a407cdcb15dc1704cd13edaab8fdeff8cfbfb50d2c81de2c23e14f629"
    "96080907b56dd282071aa7a121c39934bc30da5bcbc6a3cc"
)


@dataclass(frozen=True, repr=False)
class Pairing:
    """One durable checkpoint for one lock. Store privately, never log it."""

    stage: Literal["pairing", "paired", "claiming", "ready"]
    """The last checkpoint saved before or after an ownership change."""

    sat: str = ""
    """Hex session token issued by the lock after pairing."""

    cat: str = ""
    """Hex access token issued by the lock after pairing."""


_Save = Callable[[Pairing], Awaitable[None]]


def _point(raw: bytes) -> ECC.EccPoint:
    return ECC.EccPoint(
        int.from_bytes(raw[:_P224_COORD_LEN], "big"),
        int.from_bytes(raw[_P224_COORD_LEN:], "big"),
        curve="P-224",
    )


def _confirmation(
    peer: bytes, code: str, identifier: int
) -> tuple[dict[int, Any], bytes]:
    try:
        point = _point(peer)
    except ValueError as err:
        raise BleSessionError("invalid pairing point") from err
    if point.is_point_at_infinity():
        raise BleSessionError("invalid pairing point")
    private = ECC.generate(curve="P-224")
    mask = int.from_bytes(
        sha256(code.encode("ascii")).digest()[:_P224_COORD_LEN], "big"
    )
    public = private.pointQ + _point(_M) * mask
    other = point + (-(_point(_N) * mask))
    if public.is_point_at_infinity() or other.is_point_at_infinity():
        raise BleSessionError("invalid pairing point")
    commitment = int(public.x).to_bytes(_P224_COORD_LEN, "big") + int(
        public.y
    ).to_bytes(_P224_COORD_LEN, "big")
    key = int((other * private.d).x).to_bytes(_P224_COORD_LEN, "big")[
        : crypto.SESSION_KEY_LEN
    ]
    cipher = AES.new(key, AES.MODE_EAX, nonce=b"\x00", mac_len=crypto.MAC_LEN)
    clock, tag = cipher.encrypt_and_digest(cbor2.dumps({0: int(time.time())}))
    return {0: identifier, 1: commitment, 2: clock + tag}, key


async def _request(
    channel: RecordChannel, api: int, request_id: int, params: dict[int, Any]
) -> dict[int, Any]:
    await channel.write(uweave.encode_request(api, request_id, params))
    result = uweave.decode_response(await channel.read(), request_id=request_id)
    if not isinstance(result, dict):
        raise BleSessionError("unexpected pairing response")
    return result


async def _confirm(
    channel: RecordChannel, params: dict[int, Any], key: bytes, save: _Save
) -> Pairing:
    payload = (await _request(channel, _API_PAIRING_CONFIRM, 3, params)).get(0)
    if not isinstance(payload, bytes) or len(payload) <= crypto.MAC_LEN:
        raise BleSessionError("missing pairing credentials")
    cipher = AES.new(key, AES.MODE_EAX, nonce=b"\x01", mac_len=crypto.MAC_LEN)
    try:
        tokens = cbor2.loads(
            cipher.decrypt_and_verify(
                payload[: -crypto.MAC_LEN], payload[-crypto.MAC_LEN :]
            )
        )
        if not isinstance(tokens, dict):
            raise TypeError
        cat, sat = tokens[0], tokens[1]
        for token in (cat, sat):
            if not isinstance(token, bytes) or not 0 < len(token) <= _MAX_TOKEN_LEN:
                raise ValueError
            macaroon = crypto.Macaroon.decode(token)
            if len(macaroon.tag) != crypto.TAG_LEN or macaroon.encode() != cbor2.loads(
                token
            ):
                raise ValueError
    except (KeyError, TypeError, ValueError, cbor2.CBORDecodeError) as err:
        raise BleSessionError("invalid pairing credentials") from err
    paired = Pairing("paired", sat.hex(), cat.hex())
    await save(paired)
    return paired


async def _finish(change: Coroutine[Any, Any, Pairing]) -> Pairing:
    """Keep the channel open until an in-flight change and its save finish."""
    task = asyncio.create_task(change)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


def _validate_challenge(identifier: object, peer: object) -> tuple[int, bytes]:
    """BE479 locks can send signed 32-bit IDs. Echo the exact integer received."""
    if (
        type(identifier) is not int
        or not -(1 << 31) <= identifier <= 0xFFFFFFFF
        or not isinstance(peer, bytes)
        or len(peer) != 2 * _P224_COORD_LEN
    ):
        raise BleSessionError("invalid pairing challenge")
    return identifier, peer


async def _pair(channel: RecordChannel, code: str, save: _Save) -> Pairing:
    await channel.write_connection_request(
        struct.pack(
            ">HHHB",
            _VERSION_1,
            _VERSION_1,
            framing.PACKET_SIZE,
            _SECURITY_MODE_UNSECURED,
        )
    )
    if await channel.read() != struct.pack(">HH", _VERSION_1, framing.PACKET_SIZE):
        raise BleSessionError("unexpected pairing connection response")
    start = await _request(channel, _API_PAIRING_START, 1, {0: 1, 1: 0})
    identifier, peer = _validate_challenge(start.get(0), start.get(1))
    params, key = _confirmation(peer, code, identifier)
    await save(Pairing("pairing"))
    return await _finish(_confirm(channel, params, key, save))


async def _claim(session: Session, paired: Pairing, save: _Save) -> Pairing:
    result = await session.call(
        uweave.encode_request(_API_CLAIM_START, 4), request_id=4
    )
    token = result.get(0) if isinstance(result, dict) else None
    if not isinstance(token, bytes) or not 0 < len(token) <= _MAX_TOKEN_LEN:
        raise BleSessionError("missing ownership token")
    reply = await session.call(
        uweave.encode_request(_API_CLAIM_CONFIRM, 5, {0: token}), request_id=5
    )
    if not isinstance(reply, dict):
        raise BleSessionError("missing ownership confirmation")
    ready = replace(paired, stage="ready")
    await save(ready)
    return ready


async def commission(
    connect: Callable[[], AbstractAsyncContextManager[RecordChannel]],
    save: _Save,
    *,
    programming_code: str | None = None,
    saved: Pairing | None = None,
) -> Pairing:
    """Pair and claim a BE479, or resume from a durable checkpoint.

    :param connect: Opens a fresh channel and closes it on exit.
    :type connect: Callable[[], AbstractAsyncContextManager[pyschlage.ble.session.RecordChannel]]
    :param save: Atomically persist the checkpoint before returning.
    :type save: Callable[[pyschlage.ble.Pairing], Awaitable[None]]
    :param programming_code: Six digits for an unpaired lock only.
    :type programming_code: str or None
    :param saved: Latest checkpoint for this lock. Serialize calls per lock.
    :type saved: pyschlage.ble.Pairing or None
    :return: Local credentials after ownership confirmation.
    :rtype: pyschlage.ble.Pairing
    :raise ValueError: The programming code is missing, invalid or supplied
        with a saved checkpoint.
    :raise pyschlage.exceptions.BleSessionError: The checkpoint cannot be resumed or the session
        could not be established.
    :raise pyschlage.exceptions.UWeaveError: The lock reported an error or the reply was invalid.
        A reported error code is available as ``exc.code``.
    """
    if saved is None:
        if programming_code is None or not re.fullmatch("[0-9]{6}", programming_code):
            raise ValueError("expected a six-digit programming code")
        async with connect() as channel:
            saved = await _pair(channel, programming_code, save)
    elif saved.stage != "paired":
        raise BleSessionError("only a paired checkpoint can resume ownership claim")
    elif programming_code is not None:
        raise ValueError("cannot pair again with an existing checkpoint")

    async with connect() as channel:
        session = Session(channel)
        await session.open(saved.sat, saved.cat, auth_mode=uweave.AuthMode.PAIRING)
        await save(replace(saved, stage="claiming"))
        return await _finish(_claim(session, saved, save))
