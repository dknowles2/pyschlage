"""Cryptography for the uWeave BLE session.

This module does the same cryptographic steps as the app. A BE489WB and a
BE499WB2 both accepted them. Where the app does something unsafe, this module
raises an error. It does not copy the unsafe behavior.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import io
from typing import Any

import cbor2
from Crypto.Cipher import AES
from Crypto.Hash import HMAC, SHA256
from Crypto.Protocol.KDF import HKDF

from ..exceptions import BleSessionError

APP_TO_LOCK = 0x01
"""Direction byte of a record the app sends."""

LOCK_TO_APP = 0x03
"""Direction byte of a record the lock sends."""

MAC_LEN = 12
"""Length of a record's EAX tag: 96 bits."""

SESSION_KEY_LEN = 16
"""Length of the AES-128 session key."""

RANDOM_LEN = 12
"""Length of the random nonce each side contributes to the handshake."""

TAG_LEN = 16
"""Length of a macaroon tag: HMAC-SHA256 truncated."""

_MAX_COUNTER = 0xFF
_SESSION_CAVEAT = 0x14
_HKDF_LEN = 32
_HKDF_INFO = b"session key"

# Hardcoded in the app, in SenseBlePeripheral.generateSessionData.
_HKDF_SALT = bytes(
    (
        0x00, 0x8A, 0x39, 0x36, 0x22, 0x04, 0x1F, 0x5F,
        0x0F, 0xC7, 0x5D, 0x97, 0xDA, 0xEE, 0x6E, 0x81,
        0xCB, 0xBB, 0x2B, 0xC7, 0x4F, 0x9C, 0xCC, 0x91,
        0xE7, 0x5E, 0x77, 0xA5, 0x6B, 0x4A, 0x4B, 0x05,
    )
)  # fmt: skip


@dataclass
class Macaroon:
    """A macaroon: a list of caveats and an HMAC tag over them."""

    caveats: list[Any]
    """The caveats, in the order they were added."""

    tag: bytes = field(repr=False)
    """The HMAC-SHA256 tag, truncated to :data:`TAG_LEN`.

    All session keys come from the tag of a SAT, so the tag is secret. It is
    not included in the repr.
    """

    @classmethod
    def decode(cls, data: bytes) -> Macaroon:
        """Decodes a macaroon from its CBOR representation.

        The caveats and the tag are two separate items, one after the other.
        They are not in one array. The cloud service puts the two items inside
        one outer byte string. This method removes that outer byte string. The
        service adds only one outer layer, so this method removes only one.

        :param data: The CBOR-encoded macaroon.
        :type data: bytes
        :rtype: pyschlage.ble.crypto.Macaroon
        :raise pyschlage.exceptions.BleSessionError: When the representation is
            not a macaroon.
        """
        try:
            decoder = cbor2.CBORDecoder(io.BytesIO(data))
            first = decoder.decode()
            if isinstance(first, bytes):
                # An outer byte string that holds the macaroon.
                decoder = cbor2.CBORDecoder(io.BytesIO(first))
                first = decoder.decode()
            if not isinstance(first, list):
                raise BleSessionError(
                    f"macaroon starts with {type(first).__name__}, expected caveats"
                )
            tag = decoder.decode()
        except cbor2.CBORDecodeError as ex:
            raise BleSessionError(f"macaroon is not valid CBOR: {ex}") from ex
        if not isinstance(tag, bytes):
            raise BleSessionError(
                f"macaroon tag is {type(tag).__name__}, expected bytes"
            )
        return cls(caveats=list(first), tag=tag)

    def encode(self) -> bytes:
        """Returns the CBOR representation of this macaroon.

        The caveats and the tag are written as two top-level items, because
        the lock expects this. The lock cannot decode one array that holds
        both.

        :rtype: bytes
        """
        return cbor2.dumps(self.caveats) + cbor2.dumps(self.tag)


def decode_token(value: str | bytes) -> bytes:
    """Decodes a SAT or CAT as the cloud service reports it.

    The service sends the tokens as hex strings. If the value is already
    bytes, this function returns it unchanged.

    :param value: The token, as hex or as the bytes it decodes to.
    :type value: str or bytes
    :rtype: bytes
    :raise pyschlage.exceptions.BleSessionError: When the string is not hex.
    """
    if isinstance(value, bytes):
        return value
    try:
        return bytes.fromhex(value)
    except ValueError as ex:
        raise BleSessionError(f"token is not hex: {ex}") from ex


def session_tag(
    sat_tag: bytes, index: int, client_random: bytes, server_random: bytes
) -> bytes:
    """Returns the handshake tag for the given step.

    The app makes these tags with the tag of the SAT as the HMAC key. Index 1
    is the tag that the app sends with its extended SAT. Index 2 is the tag
    that the lock must send back. If the lock sends a different value, the
    handshake fails.

    :param sat_tag: The tag of the SAT macaroon, used as the HMAC key.
    :type sat_tag: bytes
    :param index: Which tag to make.
    :type index: int
    :param client_random: The random bytes the app contributed.
    :type client_random: bytes
    :param server_random: The random bytes the lock contributed.
    :type server_random: bytes
    :rtype: bytes
    """
    inner = cbor2.dumps(bytes([index]) + client_random + server_random)
    outer = cbor2.dumps(bytes([_SESSION_CAVEAT]) + inner)
    return HMAC.new(sat_tag, outer, SHA256).digest()[:TAG_LEN]


def extend_sat(
    sat: bytes, client_random: bytes, server_random: bytes
) -> tuple[bytes, bytes]:
    """Extends a SAT macaroon into a session token.

    :param sat: The SAT from the lock's cloud attributes, decoded to bytes.
    :type sat: bytes
    :param client_random: The random bytes the app contributed.
    :type client_random: bytes
    :param server_random: The random bytes the lock contributed.
    :type server_random: bytes
    :return: The record to write, and the original SAT tag. The rest of the
        handshake uses this tag as its key.
    :rtype: tuple[bytes, bytes]
    """
    macaroon = Macaroon.decode(sat)
    sat_tag = macaroon.tag
    macaroon.caveats.append(bytes([_SESSION_CAVEAT]))
    macaroon.tag = session_tag(sat_tag, 1, client_random, server_random)
    return cbor2.dumps(macaroon.encode()), sat_tag


def derive_session(
    client_random: bytes, server_random: bytes, sat_tag: bytes
) -> tuple[bytes, bytes]:
    """Derives the session key and id from the handshake.

    :param client_random: The random bytes the app contributed.
    :type client_random: bytes
    :param server_random: The random bytes the lock contributed.
    :type server_random: bytes
    :param sat_tag: The tag of the SAT macaroon.
    :type sat_tag: bytes
    :return: The AES-128 session key and the 16-byte session id that prefixes
        every record nonce.
    :rtype: tuple[bytes, bytes]
    """
    ikm = bytes([2]) + client_random + server_random + sat_tag
    okm = HKDF(ikm, _HKDF_LEN, _HKDF_SALT, SHA256, context=_HKDF_INFO)
    assert isinstance(okm, bytes)  # One key, so not a list.
    return okm[:SESSION_KEY_LEN], okm[SESSION_KEY_LEN:]


def record_nonce(session_id: bytes, direction: int, counter: int) -> bytes:
    """Returns the EAX nonce for a record.

    :param session_id: The session id from :func:`derive_session`.
    :type session_id: bytes
    :param direction: :data:`APP_TO_LOCK` or :data:`LOCK_TO_APP`.
    :type direction: int
    :param counter: The record counter for that direction.
    :type counter: int
    :rtype: bytes
    """
    return session_id + bytes([direction, 0x00, 0x00, counter])


class RecordCipher:
    """Encrypts and decrypts session records.

    Each direction has its own counter. The counter starts at 1 and increases
    by one for each record.

    You cannot set the counters back to 1. This is intentional. A new
    connection does a new handshake and gets a new key, so
    :class:`pyschlage.ble.session.Session` makes a new cipher. If the counters
    started again with the same key, EAX nonces would repeat. A repeated nonce
    shows the XOR of the two plaintexts and makes the tag unsafe.
    """

    def __init__(self, session_key: bytes, session_id: bytes) -> None:
        """Initializes a RecordCipher.

        :param session_key: The AES-128 session key.
        :type session_key: bytes
        :param session_id: The session id prefixing every record nonce.
        :type session_id: bytes
        """
        self._key = session_key
        self._session_id = session_id
        self._counters = {APP_TO_LOCK: 1, LOCK_TO_APP: 1}

    @property
    def records_left(self) -> int:
        """How many more records the app can send with this key."""
        return _MAX_COUNTER + 1 - self._counters[APP_TO_LOCK]

    def _next_nonce(self, direction: int) -> bytes:
        counter = self._counters[direction]
        if counter > _MAX_COUNTER:
            # The nonce holds only one byte of the record counter. The app cuts
            # the counter to one byte and continues, so a nonce repeats with
            # the same key. We raise an error instead. To continue, do a new
            # handshake to get a new key and session id.
            raise BleSessionError(
                f"record counter for direction {direction:#x} overflowed; "
                "open a new session to continue"
            )
        self._counters[direction] = counter + 1
        return record_nonce(self._session_id, direction, counter)

    def encrypt(self, record: bytes) -> bytes:
        """Encrypts a record to send to the lock.

        :param record: The CBOR-encoded record.
        :type record: bytes
        :return: The ciphertext with its tag appended.
        :rtype: bytes
        :raise pyschlage.exceptions.BleSessionError: When the record counter
            has overflowed.
        """
        nonce = self._next_nonce(APP_TO_LOCK)
        cipher = AES.new(self._key, AES.MODE_EAX, nonce=nonce, mac_len=MAC_LEN)
        ciphertext, tag = cipher.encrypt_and_digest(record)
        return ciphertext + tag

    def decrypt(self, data: bytes) -> bytes:
        """Decrypts a record received from the lock.

        :param data: The ciphertext with its tag appended.
        :type data: bytes
        :rtype: bytes
        :raise pyschlage.exceptions.BleSessionError: When the data is too short
            to hold a tag, when the tag does not verify, or when the record
            counter has overflowed.
        """
        if len(data) < MAC_LEN:
            raise BleSessionError(f"record is shorter than its {MAC_LEN}-byte tag")
        nonce = self._next_nonce(LOCK_TO_APP)
        cipher = AES.new(self._key, AES.MODE_EAX, nonce=nonce, mac_len=MAC_LEN)
        try:
            return cipher.decrypt_and_verify(data[:-MAC_LEN], data[-MAC_LEN:])
        except ValueError as ex:
            raise BleSessionError("a record from the lock did not verify") from ex
