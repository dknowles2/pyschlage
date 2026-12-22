"""Packet framing for uWeave's GATT transport.

Each record is split into GATT writes of 20 bytes. Each write has a one-byte
header and a payload of up to 19 bytes. The high nibble of the header holds a
three-bit sequence counter. The counter increases by one for each packet and
goes back to 0 after 7. The low nibble tells which part of a record the packet
holds.

The protocol sets the 19-byte limit, not the Bluetooth link. The app uses a
fixed value of 19 and does not read the negotiated MTU. The app can read a
dynamic-MTU flag, but only from the newer advertisement layout. A lock that
uses the older layout does not send this flag, so the limit stays at 19. A
BE489WB that negotiated an MTU of 247 bytes still required a 37-byte record in
two packets.
"""

from __future__ import annotations

PACKET_SIZE = 20
"""Size of a GATT packet, header included."""

PAYLOAD_SIZE = PACKET_SIZE - 1
"""Bytes of a record that a single packet can carry."""

SINGLE = 0xC
"""Low nibble of a packet holding a whole record."""

FIRST = 0x8
"""Low nibble of the first packet of a multi-packet record."""

MIDDLE = 0x0
"""Low nibble of a packet in the middle of a record."""

LAST = 0x4
"""Low nibble of the last packet of a multi-packet record."""

CONNECTION_REQUEST = 0x1
"""Low nibble of a lock-initiated connection request."""

MAX_RECORD_SIZE = 4096
"""Largest record that will be reassembled.

No source gives the maximum length of a record from a lock. The app writes
blocks of 1024 bytes or less. This limit is larger than that, but it stops a
device that never completes a record.
"""

_COUNTER_WRAP = 8


class Packetizer:
    """Splits records into GATT packets, tracking the sequence counter."""

    def __init__(self) -> None:
        self._counter = 0

    def _header(self, role: int) -> int:
        header = (self._counter << 4) | role
        self._counter = (self._counter + 1) % _COUNTER_WRAP
        return header

    def split(self, record: bytes) -> list[bytes]:
        """Splits a record into packets, in the order they should be written.

        :param record: The record to split.
        :type record: bytes
        :rtype: list[bytes]
        """
        chunks = [
            record[i : i + PAYLOAD_SIZE] for i in range(0, len(record), PAYLOAD_SIZE)
        ] or [b""]
        if len(chunks) == 1:
            return [bytes([self._header(SINGLE)]) + chunks[0]]

        packets = []
        last = len(chunks) - 1
        for i, chunk in enumerate(chunks):
            role = FIRST if i == 0 else LAST if i == last else MIDDLE
            packets.append(bytes([self._header(role)]) + chunk)
        return packets

    def connection_request(self, body: bytes) -> bytes:
        """Frames an app-initiated connection request.

        This packet is different from the others. It sets the high bit of the
        counter nibble. Its low nibble is zero, not the
        :data:`CONNECTION_REQUEST` value that the lock sends. It is always
        written as one packet, whatever its length.

        :param body: The raw connection request body.
        :type body: bytes
        :rtype: bytes
        """
        header = ((self._counter + _COUNTER_WRAP) << 4) | MIDDLE
        self._counter = (self._counter + 1) % _COUNTER_WRAP
        return bytes([header]) + body


class Reassembler:
    """Reassembles records from the packets a lock sends.

    The sequence counter is checked between the packets of one record. A gap
    there would corrupt the record without an error. The counter is not
    checked between records, for two reasons. The app does not check it, so
    we do not know if a lock keeps it continuous. Also, a lost record already
    causes a decryption error.
    """

    def __init__(self) -> None:
        self._buffer: bytearray | None = None
        self._expected = 0

    def feed(self, packet: bytes) -> bytes | None:
        """Adds a received packet.

        :param packet: The packet, header included.
        :type packet: bytes
        :return: The completed record, or None if more packets are needed.
        :rtype: bytes or None
        :raise ValueError: When the packet is empty, its role is unknown, it
            continues a record that was never started or is out of sequence
            with it, or the record is longer than :data:`MAX_RECORD_SIZE`. Any
            partial record is discarded.
        """
        # Remove the buffer from the instance. Only a successful partial read
        # puts it back, so all other paths (errors too) discard it.
        buffer, self._buffer = self._buffer, None
        if not packet:
            raise ValueError("packet is empty")

        role = packet[0] & 0x0F
        # The high bit of the header marks a control packet. It is not part
        # of the counter.
        counter = (packet[0] >> 4) % _COUNTER_WRAP
        payload = packet[1:]

        if role in (SINGLE, CONNECTION_REQUEST):
            return bytes(payload)
        if role == FIRST:
            buffer = bytearray()
        elif role not in (MIDDLE, LAST):
            raise ValueError(f"unknown packet role: {role:#x}")
        elif buffer is None:
            raise ValueError("packet continues a record that was never started")
        elif counter != self._expected:
            raise ValueError(
                f"packet is out of sequence: got {counter}, expected {self._expected}"
            )

        buffer += payload
        if len(buffer) > MAX_RECORD_SIZE:
            raise ValueError(f"record is longer than {MAX_RECORD_SIZE} bytes")
        if role == LAST:
            return bytes(buffer)
        self._buffer = buffer
        self._expected = (counter + 1) % _COUNTER_WRAP
        return None
