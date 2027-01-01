"""Local commissioning invariants that require no simulated lock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
import struct
from unittest.mock import AsyncMock, call, patch

import cbor2
from Crypto.Cipher import AES
from Crypto.PublicKey import ECC
import pytest

from pyschlage.ble import (
    AuthMode,
    Pairing,
    Session,
    commission,
    commissioning,
    crypto,
    framing,
    uweave,
)
from pyschlage.ble.session import RecordChannel
from pyschlage.exceptions import BleSessionError, UWeaveError


def unexpected_connect() -> nullcontext[RecordChannel]:
    pytest.fail("unexpected connection")


async def unexpected_save(record: Pairing) -> None:
    pytest.fail(f"unexpected {record.stage} checkpoint")


@pytest.fixture
def channel() -> AsyncMock:
    return AsyncMock(spec=RecordChannel)


@pytest.mark.parametrize("code", [None, "", "12345", "１２３４５６", "1234567"])
async def test_invalid_code_before_connect(code: str | None) -> None:
    with pytest.raises(ValueError, match="six-digit"):
        await commission(unexpected_connect, unexpected_save, programming_code=code)


@pytest.mark.parametrize(
    "saved", [Pairing("pairing"), Pairing("claiming"), Pairing("ready")]
)
async def test_never_repeat_ownership_change(saved: Pairing) -> None:
    with pytest.raises(BleSessionError, match="only a paired checkpoint"):
        await commission(unexpected_connect, unexpected_save, saved=saved)


async def test_never_repair_with_saved_credentials() -> None:
    with pytest.raises(ValueError, match="cannot pair again"):
        await commission(
            unexpected_connect,
            unexpected_save,
            saved=Pairing("paired"),
            programming_code="123456",
        )


async def test_cancellation_waits_for_checkpoint() -> None:
    started = asyncio.Event()
    completed = asyncio.Event()

    async def save() -> Pairing:
        started.set()
        await asyncio.sleep(0)
        completed.set()
        return Pairing("pairing")

    task = asyncio.create_task(commissioning._finish(save()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert completed.is_set()


@pytest.mark.parametrize("resume", [False, True])
async def test_transport_loss_before_checkpoint(
    channel: AsyncMock, resume: bool
) -> None:
    """Exercise the real start or resume path with no incoming records."""
    channel.read.side_effect = TimeoutError
    closed = False

    @asynccontextmanager
    async def connect() -> AsyncIterator[RecordChannel]:
        nonlocal closed
        try:
            yield channel
        finally:
            closed = True

    with pytest.raises(TimeoutError):
        if resume:
            sat = crypto.Macaroon([], bytes(crypto.TAG_LEN)).encode().hex()
            await commission(
                connect, unexpected_save, saved=Pairing("paired", sat=sat, cat="00")
            )
        else:
            await commission(connect, unexpected_save, programming_code="000001")
    assert closed
    channel.write_connection_request.assert_awaited_once()
    channel.write.assert_not_awaited()


async def test_corrupt_saved_credentials_stop_before_handshake(
    channel: AsyncMock,
) -> None:
    with pytest.raises(BleSessionError, match="token is not hex"):
        await commission(
            lambda: nullcontext(channel),
            unexpected_save,
            saved=Pairing("paired", sat="invalid"),
        )
    channel.write_connection_request.assert_not_awaited()


@pytest.mark.parametrize("peer", [bytes(56), bytes([255]) * 56])
def test_invalid_peer_point_is_rejected(peer: bytes) -> None:
    with pytest.raises(BleSessionError, match="invalid pairing point"):
        commissioning._confirmation(peer, "123456", 1)


@pytest.mark.parametrize(
    "identifier", [-(1 << 31), -1, 0, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF]
)
def test_challenge_preserves_identifier(identifier: int) -> None:
    peer = bytes(56)
    assert commissioning._validate_challenge(identifier, peer) == (identifier, peer)


@pytest.mark.parametrize(
    "identifier", [-(1 << 31) - 1, 1 << 32, True, False, None, 1.0, "1"]
)
def test_invalid_challenge_identifier(identifier: object) -> None:
    with pytest.raises(BleSessionError, match="invalid pairing challenge"):
        commissioning._validate_challenge(identifier, bytes(56))


@pytest.mark.parametrize("peer", [None, "x" * 56, bytes(55), bytes(57)])
def test_invalid_challenge_peer(peer: object) -> None:
    with pytest.raises(BleSessionError, match="invalid pairing challenge"):
        commissioning._validate_challenge(-1, peer)


@pytest.fixture
def public_point() -> bytes:
    return ECC.generate(curve="P-224").public_key().export_key(format="SEC1")[1:]


def test_invalid_derived_point(public_point: bytes) -> None:
    with (
        patch.object(ECC.EccPoint, "is_point_at_infinity", side_effect=[False, True]),
        pytest.raises(BleSessionError, match="invalid pairing point"),
    ):
        commissioning._confirmation(public_point, "000001", 1)


async def test_confirmation_rejection_matches_request_id(channel: AsyncMock) -> None:
    # The request ID matches, so the decoder must preserve the rejection code.
    channel.read.return_value = cbor2.dumps(
        {uweave.METHOD_ID: 3, uweave.ERROR: {uweave.ERROR_CODE: 42}}
    )
    with pytest.raises(UWeaveError) as caught:
        await commissioning._confirm(channel, {}, b"", unexpected_save)
    assert caught.value.code == 42
    channel.write.assert_awaited_once_with(uweave.encode_request(3, 3, {}))


@pytest.mark.parametrize("result", [None, {}])
async def test_confirmation_requires_credentials(
    channel: AsyncMock, result: object
) -> None:
    with (
        patch.object(uweave, "decode_response", return_value=result),
        pytest.raises(BleSessionError),
    ):
        await commissioning._confirm(channel, {}, b"", unexpected_save)


async def test_pairing_refuses_invalid_header(channel: AsyncMock) -> None:
    channel.read.return_value = b""
    with pytest.raises(BleSessionError, match="connection response"):
        await commission(
            lambda: nullcontext(channel), unexpected_save, programming_code="000001"
        )
    channel.write.assert_not_awaited()


@pytest.mark.parametrize("error", [UWeaveError("rejected", code=42), TimeoutError()])
async def test_failed_confirmation_is_not_retried(
    channel: AsyncMock, public_point: bytes, error: Exception
) -> None:
    channel.read.return_value = struct.pack(">HH", 1, framing.PACKET_SIZE)
    saved: list[Pairing] = []

    async def save(record: Pairing) -> None:
        saved.append(record)

    # Stop at the RPC boundary. No confirmation credentials are returned.
    with (
        patch.object(
            commissioning, "_request", side_effect=[{0: -1, 1: public_point}, error]
        ) as request,
        pytest.raises(type(error)) as caught,
    ):
        await commission(lambda: nullcontext(channel), save, programming_code="000001")
    assert caught.value is error
    assert request.await_count == 2
    _, api, request_id, params = request.await_args_list[-1].args
    assert (api, request_id, params[0]) == (3, 3, -1)
    assert len(params[1]) == 56 and len(params[2]) > crypto.MAC_LEN
    assert saved == [Pairing("pairing")]
    channel.write_connection_request.assert_awaited_once()
    with pytest.raises(BleSessionError, match="only a paired checkpoint"):
        await commission(unexpected_connect, unexpected_save, saved=saved[0])


async def test_failed_checkpoint_prevents_confirmation(
    channel: AsyncMock, public_point: bytes
) -> None:
    channel.read.return_value = struct.pack(">HH", 1, framing.PACKET_SIZE)
    with (
        patch.object(
            commissioning, "_request", return_value={0: -1, 1: public_point}
        ) as request,
        pytest.raises(OSError, match="storage"),
    ):
        await commission(
            lambda: nullcontext(channel),
            AsyncMock(side_effect=OSError("storage")),
            programming_code="000001",
        )
    request.assert_awaited_once_with(channel, 2, 1, {0: 1, 1: 0})


async def confirm_tokens(
    tokens: object, save: Callable[[Pairing], Awaitable[None]]
) -> Pairing:
    """Round-trip local CBOR data through the library cipher, without a channel."""
    key = bytes(crypto.SESSION_KEY_LEN)
    cipher = AES.new(key, AES.MODE_EAX, nonce=b"\x01", mac_len=crypto.MAC_LEN)
    body, tag = cipher.encrypt_and_digest(cbor2.dumps(tokens))
    with patch.object(commissioning, "_request", return_value={0: body + tag}):
        return await commissioning._confirm(AsyncMock(), {}, key, save)


@pytest.mark.parametrize(
    "tokens",
    [
        [],
        {},
        {0: b"", 1: b""},
        {0: cbor2.dumps(crypto.Macaroon([], b"").encode()), 1: b""},
    ],
)
async def test_invalid_credentials_never_saved(tokens: object) -> None:
    with pytest.raises(BleSessionError, match="invalid pairing credentials"):
        await confirm_tokens(tokens, unexpected_save)


async def test_confirm_persists_distinct_token_roles() -> None:
    cat, sat = [
        cbor2.dumps(crypto.Macaroon([], bytes([i]) * crypto.TAG_LEN).encode())
        for i in (1, 2)
    ]
    save = AsyncMock()
    result = await confirm_tokens({0: cat, 1: sat}, save)
    assert result == Pairing("paired", sat.hex(), cat.hex())
    save.assert_awaited_once_with(result)


@pytest.mark.parametrize(
    "token,confirmation", [(b"", {}), (bytes(513), {}), (b"x", None)]
)
async def test_claim_requires_token_and_confirmation(
    token: bytes, confirmation: object
) -> None:
    session = AsyncMock(spec=Session)
    session.call.side_effect = [{0: token}, confirmation]
    save = AsyncMock()
    with pytest.raises(BleSessionError, match="missing ownership"):
        await commissioning._claim(session, Pairing("paired"), save)
    assert session.call.await_count == (2 if confirmation is None else 1)
    if confirmation is None:
        save.assert_awaited_once_with(Pairing("claiming", owner_cat=token.hex()))
    else:
        save.assert_not_awaited()


@pytest.mark.parametrize("fail", [False, True])
async def test_resume_claim_save_order(channel: AsyncMock, fail: bool) -> None:
    paired = Pairing("paired", "00", "01")
    saved: list[Pairing] = []
    with patch.object(commissioning, "Session", autospec=True) as factory:
        session = factory.return_value
        session.call.side_effect = [{0: b"x"}, {}]

        async def save(value: Pairing) -> None:
            session.open.assert_awaited_once_with(
                paired.sat, paired.cat, auth_mode=AuthMode.PAIRING
            )
            # The owner token must be stored before the lock commits to it.
            assert session.call.await_count == len(saved)
            if fail:
                raise OSError("storage")
            saved.append(value)

        def connect() -> nullcontext[RecordChannel]:
            return nullcontext(channel)

        if fail:
            with pytest.raises(OSError, match="storage"):
                await commission(connect, save, saved=paired)
            session.call.assert_not_awaited()
        else:
            result = await commission(connect, save, saved=paired)
            assert result == Pairing("ready", paired.sat, paired.cat, b"x".hex())
            assert saved == [
                Pairing("claiming", paired.sat, paired.cat),
                Pairing("claiming", paired.sat, paired.cat, b"x".hex()),
                result,
            ]
            assert session.call.await_args_list == [
                call(uweave.encode_request(24, 4), request_id=4),
                call(uweave.encode_request(25, 5, {0: b"x"}), request_id=5),
            ]


async def test_unsaved_owner_token_is_never_confirmed() -> None:
    session = AsyncMock(spec=Session)
    session.call.side_effect = [{0: b"x"}]
    save = AsyncMock(side_effect=OSError("storage"))
    with pytest.raises(OSError, match="storage"):
        await commissioning._claim(session, Pairing("claiming", "00", "01"), save)
    save.assert_awaited_once_with(Pairing("claiming", "00", "01", b"x".hex()))
    session.call.assert_awaited_once_with(uweave.encode_request(24, 4), request_id=4)


async def test_owner_token_survives_a_lost_confirmation() -> None:
    session = AsyncMock(spec=Session)
    session.call.side_effect = [{0: b"x"}, TimeoutError]
    save = AsyncMock()
    with pytest.raises(TimeoutError):
        await commissioning._claim(session, Pairing("claiming", "00", "01"), save)
    assert session.call.await_count == 2
    save.assert_awaited_once_with(Pairing("claiming", "00", "01", b"x".hex()))
