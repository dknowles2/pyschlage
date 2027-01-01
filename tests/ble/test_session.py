"""Tests for the uWeave session handshake."""

import asyncio
import struct
from typing import Any

import cbor2
from Crypto.Cipher import AES
import pytest

from pyschlage.ble import crypto, session, uweave
from pyschlage.exceptions import BleSessionError, UWeaveError

SAT_TAG = bytes(range(32, 32 + crypto.TAG_LEN))
SERVER_RANDOM = bytes(range(100, 100 + crypto.RANDOM_LEN))
CAT = b"\xca\xfe"
USER_ID = "8b1a9953-c461-1296-a827-abf8c47804d7"


def sat() -> bytes:
    macaroon = crypto.Macaroon(caveats=[b"\x01"], tag=SAT_TAG)
    return cbor2.dumps(macaroon.encode())


class FakeLock:
    """A RecordChannel that acts as a lock with fixed replies.

    It is the other end of the session. It derives the same key, decrypts
    the records from the app, and encrypts its replies in the lock-to-app
    direction. Thus, the test uses the real cipher of the app, not a copy.
    """

    def __init__(
        self, *, random_flag: int = 0, bad_handshake: bool = False, version: int = 2
    ) -> None:
        self.version = version
        self.random_flag = random_flag
        self.bad_handshake = bad_handshake
        self.connection_requests: list[bytes] = []
        self.writes: list[bytes] = []
        self.plaintexts: list[bytes] = []
        self.queued: list[Any] = []
        self.queued_envelopes: list[Any] = []
        self._replies: list[bytes] = []
        self._client_random = b""
        self._key = b""
        self._session_id = b""
        self._to_lock = 1
        self._to_app = 1

    def replies_with(self, *payloads: Any) -> None:
        """Puts the payloads for the replies of the lock in a queue.

        Each payload goes in the envelope and its inner result, as the lock
        sends it.
        """
        self.queued.extend(payloads)

    async def write_connection_request(self, body: bytes) -> None:
        self.connection_requests.append(body)
        self._client_random = body[-crypto.RANDOM_LEN :]
        self._replies.append(self._confirmation())

    def _confirmation(self) -> bytes:
        header = struct.pack(">HH", self.version, 20)
        if self.version == 1:
            return header + SERVER_RANDOM
        return header + bytes([self.random_flag]) + SERVER_RANDOM

    def replies_with_envelope(self, *envelopes: Any) -> None:
        """Queues whole envelopes, for a reply that is not a trait reply."""
        self.queued_envelopes.extend(envelopes)

    async def write(self, record: bytes) -> None:
        self.writes.append(record)
        if not self._key:
            self._handshake()
            return
        self.plaintexts.append(self._decrypt(record))
        if self.queued_envelopes:
            reply = self.queued_envelopes.pop(0)
        else:
            # All trait replies put the payload inside the result.
            payload = self.queued.pop(0) if self.queued else {}
            reply = {1: 8, 2: uweave.METHOD_SET, 17: {17: payload}}
        self._replies.append(self._encrypt(cbor2.dumps(reply)))

    async def read(self) -> bytes:
        return self._replies.pop(0)

    def _handshake(self) -> None:
        if self.bad_handshake:
            self._replies.append(bytes(crypto.TAG_LEN))
            return
        self._replies.append(
            crypto.session_tag(SAT_TAG, 2, self._client_random, SERVER_RANDOM)
        )
        self._key, self._session_id = crypto.derive_session(
            self._client_random, SERVER_RANDOM, SAT_TAG
        )

    def _cipher(self, direction: int, counter: int) -> Any:
        nonce = crypto.record_nonce(self._session_id, direction, counter)
        return AES.new(self._key, AES.MODE_EAX, nonce=nonce, mac_len=crypto.MAC_LEN)

    def _decrypt(self, record: bytes) -> bytes:
        cipher = self._cipher(crypto.APP_TO_LOCK, self._to_lock)
        self._to_lock += 1
        return cipher.decrypt_and_verify(
            record[: -crypto.MAC_LEN], record[-crypto.MAC_LEN :]
        )

    def _encrypt(self, record: bytes) -> bytes:
        cipher = self._cipher(crypto.LOCK_TO_APP, self._to_app)
        self._to_app += 1
        ciphertext, tag = cipher.encrypt_and_digest(record)
        return ciphertext + tag


async def opened(lock: FakeLock) -> session.Session:
    sess = session.Session(lock)
    await sess.open(sat(), CAT)
    return sess


class TestConnectionRequest:
    def test_preamble(self) -> None:
        # Versions 1 to 2, 20-byte packets, token security.
        assert session._CONNECTION_REQUEST_PREAMBLE == bytes(
            [0x00, 0x01, 0x00, 0x02, 0x00, 0x14, 0x02]
        )

    async def test_body_is_the_preamble_plus_a_fresh_nonce(self) -> None:
        lock = FakeLock()
        await opened(lock)
        body = lock.connection_requests[0]
        assert body.startswith(session._CONNECTION_REQUEST_PREAMBLE)
        assert len(body) == len(session._CONNECTION_REQUEST_PREAMBLE) + 12

    async def test_nonce_differs_per_session(self) -> None:
        first, second = FakeLock(), FakeLock()
        await opened(first)
        await opened(second)
        assert first.connection_requests[0] != second.connection_requests[0]


class TestParseConnectionResponse:
    def test_splits_the_flag_and_the_nonce(self) -> None:
        response = bytes([0, 2, 0, 20, 7]) + SERVER_RANDOM
        assert session.parse_connection_response(response) == (7, SERVER_RANDOM)

    def test_version_1_has_no_flag(self) -> None:
        response = bytes([0, 1, 0, 20]) + SERVER_RANDOM
        assert session.parse_connection_response(response) == (0, SERVER_RANDOM)

    @pytest.mark.parametrize(
        "response",
        [
            b"",
            bytes([0, 2, 0]),
            bytes([0, 1, 0, 20]),
            bytes([0, 2, 0, 20]),
            bytes([0, 2, 0, 20, 0]),
            bytes([0, 2, 0, 20, 0]) + SERVER_RANDOM[:-1],
        ],
    )
    def test_rejects_a_short_response(self, response: bytes) -> None:
        with pytest.raises(BleSessionError, match="too short"):
            session.parse_connection_response(response)

    def test_rejects_a_long_nonce(self) -> None:
        with pytest.raises(BleSessionError, match="13 bytes, expected 12"):
            session.parse_connection_response(
                bytes([0, 2, 0, 20, 0]) + SERVER_RANDOM + b"x"
            )

    def test_rejects_an_unknown_version(self) -> None:
        with pytest.raises(BleSessionError, match="unknown protocol version 3"):
            session.parse_connection_response(bytes([0, 3, 0, 20, 0]) + SERVER_RANDOM)


class TestOpen:
    async def test_authorizes_with_the_given_cat(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        assert sess.is_open
        assert cbor2.loads(lock.plaintexts[0]) == {
            1: uweave.API_AUTHORIZATION,
            2: uweave.METHOD_AUTHORIZE,
            16: {0: 2, 1: 0, 2: CAT},
        }

    async def test_opens_under_version_1(self) -> None:
        # The nonce starts where version 2 puts its flag. If we read it as
        # version 2, we would lose one byte of the nonce and ask for a new CAT.
        lock = FakeLock(version=1)
        sess = await opened(lock)
        assert sess.is_open

    async def test_authorizes_with_pairing_tokens(self) -> None:
        lock = FakeLock()
        await session.Session(lock).open(sat(), CAT, auth_mode=uweave.AuthMode.PAIRING)
        assert cbor2.loads(lock.plaintexts[0])[16] == {0: 1, 2: CAT}

    async def test_accepts_hex_tokens(self) -> None:
        # The cloud service sends both tokens as hex.
        lock = FakeLock()
        sess = session.Session(lock)
        await sess.open(sat().hex(), CAT.hex())
        assert cbor2.loads(lock.plaintexts[0])[16][2] == CAT

    async def test_extends_the_sat(self) -> None:
        lock = FakeLock()
        await opened(lock)
        extended = crypto.Macaroon.decode(cbor2.loads(lock.writes[0]))
        assert extended.caveats == [b"\x01", b"\x14"]

    async def test_mints_a_cat_when_the_lock_asks(self) -> None:
        lock = FakeLock(random_flag=3)
        asked: list[str] = []

        async def mint(value: str) -> bytes:
            asked.append(value)
            return b"minted"

        await session.Session(lock, mint).open(sat(), CAT)
        assert asked == [(bytes([3]) + SERVER_RANDOM).hex()]
        assert cbor2.loads(lock.plaintexts[0])[16][2] == b"minted"

    async def test_a_minter_may_return_hex(self) -> None:
        # The catStar response has the new token as hex, so a minter that uses
        # it returns hex.
        lock = FakeLock(random_flag=5)

        async def mint(value: str) -> str:
            return b"minted".hex()

        await session.Session(lock, mint).open(sat(), CAT)
        assert cbor2.loads(lock.plaintexts[0])[16][2] == b"minted"

    async def test_keeps_the_cat_when_there_is_no_minter(self) -> None:
        lock = FakeLock(random_flag=44)
        await session.Session(lock).open(sat(), CAT)
        assert cbor2.loads(lock.plaintexts[0])[16] == {0: 2, 1: 0, 2: CAT}

    async def test_does_not_mint_when_the_lock_does_not_ask(self) -> None:
        called = False

        async def mint(value: str) -> bytes:
            nonlocal called
            called = True
            return b"minted"

        await session.Session(FakeLock(random_flag=0), mint).open(sat(), CAT)
        assert not called

    async def test_refuses_a_lock_that_cannot_prove_the_secret(self) -> None:
        sess = session.Session(FakeLock(bad_handshake=True))
        with pytest.raises(BleSessionError, match="did not verify"):
            await sess.open(sat(), CAT)
        assert not sess.is_open

    @pytest.mark.parametrize("bad_sat", ["", "00"])
    async def test_a_bad_sat_fails_before_reaching_the_lock(self, bad_sat: str) -> None:
        lock = FakeLock()
        with pytest.raises(BleSessionError, match="macaroon"):
            await session.Session(lock).open(bad_sat, CAT)
        assert not lock.connection_requests

    @pytest.mark.parametrize("empty_cat", ["", b""])
    async def test_an_empty_cat_fails_before_reaching_the_lock(
        self, empty_cat: str | bytes
    ) -> None:
        lock = FakeLock()
        with pytest.raises(BleSessionError, match="CAT is empty"):
            await session.Session(lock).open(sat(), empty_cat)
        assert not lock.connection_requests

    @pytest.mark.parametrize("empty_cat", ["", b""])
    async def test_an_empty_minted_cat_is_rejected(
        self, empty_cat: str | bytes
    ) -> None:
        lock = FakeLock(random_flag=3)

        async def mint(value: str) -> str | bytes:
            return empty_cat

        sess = session.Session(lock, mint)
        with pytest.raises(BleSessionError, match="minted CAT is empty"):
            await sess.open(sat(), CAT)
        assert not sess.is_open
        assert not lock.plaintexts

    async def test_is_not_open_when_the_lock_rejects_the_cat(self) -> None:
        lock = FakeLock()
        lock.replies_with_envelope({1: 5, 2: 1, 3: {4: 3}})
        sess = session.Session(lock)
        with pytest.raises(UWeaveError):
            await sess.open(sat(), CAT)
        assert not sess.is_open

    async def test_a_failed_reopen_leaves_it_closed(self) -> None:
        sess = await opened(FakeLock())
        with pytest.raises(BleSessionError, match="not hex"):
            await sess.open("zz", CAT)
        assert not sess.is_open


class TestCall:
    async def test_concurrent_calls_take_turns(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        events: list[str] = []
        write, read = lock.write, lock.read

        async def slow_write(record: bytes) -> None:
            events.append("write")
            await asyncio.sleep(0)
            await write(record)

        async def slow_read() -> bytes:
            await asyncio.sleep(0)
            events.append("read")
            return await read()

        lock.write = slow_write  # type: ignore[method-assign]
        lock.read = slow_read  # type: ignore[method-assign]
        lock.replies_with("first", "second", "third")
        got = await asyncio.gather(
            *(sess.read_trait(uweave.TRAIT_LOCK_DATA, a) for a in (1, 2, 3))
        )
        assert got == ["first", "second", "third"]
        assert events == ["write", "read"] * 3

    async def test_a_cancelled_call_closes_the_session(self) -> None:
        # Its reply has not arrived. The next call would read it as its own reply.
        lock = FakeLock()
        sess = await opened(lock)
        reading = asyncio.Event()

        async def read() -> bytes:
            reading.set()
            await asyncio.Event().wait()
            raise AssertionError  # pragma: no cover

        lock.read = read  # type: ignore[method-assign]
        task = asyncio.create_task(sess.read_lock_state())
        await reading.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not sess.is_open

    async def test_a_reply_that_does_not_verify_closes_the_session(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        lock._to_app += 1
        with pytest.raises(BleSessionError, match="did not verify"):
            await sess.read_lock_state()
        assert not sess.is_open

    async def test_requires_an_open_session(self) -> None:
        with pytest.raises(BleSessionError, match="not open"):
            await session.Session(FakeLock()).call(b"")

    async def test_method_ids_are_fixed_per_operation(self) -> None:
        # Here the app sends one fixed value for each operation, not a counter.
        lock = FakeLock()
        sess = await opened(lock)
        await sess.set_locked(True, USER_ID)
        await sess.set_locked(False, USER_ID)
        assert [cbor2.loads(p)[2] for p in lock.plaintexts] == [
            uweave.METHOD_AUTHORIZE,
            uweave.METHOD_SET,
            uweave.METHOD_SET,
        ]

    async def test_set_locked(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        await sess.set_locked(True, USER_ID)
        params = cbor2.loads(lock.plaintexts[1])[16]
        assert params[0] == uweave.TRAIT_LOCK_DATA
        assert params[1] == uweave.LOCK_STATE_WRITE
        assert params[2][0] == 1

    async def test_read_trait_unwraps_the_nested_payload(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        lock.replies_with("BE489CEN619")
        got = await sess.read_trait(uweave.TRAIT_LOCK_DATA, uweave.MODEL_NAME)
        assert got == "BE489CEN619"
        assert cbor2.loads(lock.plaintexts[1])[2] == uweave.METHOD_GET

    async def test_read_trait_takes_another_method(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        lock.replies_with(4)
        got = await sess.read_trait(
            uweave.TRAIT_LOCK_CONFIG,
            uweave.ACCESS_CODE_LENGTH[0],
            uweave.METHOD_2,
        )
        assert got == 4
        assert cbor2.loads(lock.plaintexts[1])[2] == uweave.METHOD_2

    async def test_a_write_reply_nests_as_deeply_as_a_read(self) -> None:
        # Both paths put the payload one level down, so call() gets it, not
        # the read or the write. If a write did not go down one level, it
        # would return {17: ...}, which looks like an empty report.
        lock = FakeLock()
        sess = await opened(lock)
        lock.replies_with({uweave.REPORT_LOCK_STATE: 1})
        got = await sess.set_locked(True, USER_ID)
        assert got == {uweave.REPORT_LOCK_STATE: 1}

    async def test_a_reply_that_does_not_nest_is_passed_through(self) -> None:
        # All trait replies put the payload one level down, so we do not know
        # of a lock that does this. If the result has no inner payload, it is
        # returned unchanged, with no error.
        lock = FakeLock()
        sess = await opened(lock)

        async def write(record: bytes) -> None:
            lock.writes.append(record)
            lock.plaintexts.append(lock._decrypt(record))
            lock._replies.append(lock._encrypt(cbor2.dumps({1: 8, 2: 7, 17: 95})))

        lock.write = write  # type: ignore[method-assign]
        assert await sess.set_locked(True, USER_ID) == 95

    async def test_read_lock_state_digs_out_the_report(self) -> None:
        # The lock-state reply does not put its payload under the result key.
        # Thus, this path cannot use call() to get the payload.
        lock = FakeLock()
        sess = await opened(lock)
        report = {uweave.REPORT_LOCK_STATE: 1, uweave.REPORT_BATTERY_LEVEL: 88}
        lock.replies_with_envelope({1: 6, 2: 3, 17: {1: {0: {0: {1: report}}}}})
        assert await sess.read_lock_state() == report
        assert cbor2.loads(lock.plaintexts[1]) == {1: 6, 2: 3}

    async def test_ownership_reply_must_match_the_request(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        lock.replies_with_envelope({1: 24, 2: 3, 17: {0: b"token"}})
        with pytest.raises(UWeaveError, match="unexpected response ID"):
            await sess.call(uweave.encode_request(24, 4), request_id=4)

    async def test_read_lock_state_rejects_a_trait_shaped_reply(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        lock.replies_with({uweave.REPORT_LOCK_STATE: 1})
        with pytest.raises(UWeaveError, match="no key 1 at result"):
            await sess.read_lock_state()

    async def test_read_lock_state_surfaces_a_lock_error(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)
        lock.replies_with_envelope({1: 6, 2: 3, 3: {4: 7}})
        with pytest.raises(UWeaveError) as caught:
            await sess.read_lock_state()
        assert caught.value.code == 7
        # The lock answered, so the session is still usable.
        assert sess.is_open

    async def test_read_lock_state_requires_an_open_session(self) -> None:
        with pytest.raises(BleSessionError, match="not open"):
            await session.Session(FakeLock()).read_lock_state()

    async def test_surfaces_a_lock_error(self) -> None:
        lock = FakeLock()
        sess = await opened(lock)

        async def write(record: bytes) -> None:
            lock.writes.append(record)
            lock.plaintexts.append(lock._decrypt(record))
            lock._replies.append(lock._encrypt(cbor2.dumps({1: 8, 2: 7, 3: {4: 12}})))

        lock.write = write  # type: ignore[method-assign]
        with pytest.raises(UWeaveError) as caught:
            await sess.set_locked(True, USER_ID)
        assert caught.value.code == 12

    async def test_counters_advance_across_calls(self) -> None:
        # Three calls give three different nonces in each direction. A repeat
        # is a reused nonce, which makes EAX unsafe.
        lock = FakeLock()
        sess = await opened(lock)
        await sess.set_locked(True, USER_ID)
        await sess.set_locked(True, USER_ID)
        assert len(set(lock.writes[1:])) == 3
