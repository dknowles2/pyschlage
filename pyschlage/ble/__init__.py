"""Bluetooth LE support for Schlage locks.

The locks use Google's uWeave protocol. uWeave sends CBOR-encoded RPC records
through two GATT characteristics. An AES-EAX session encrypts the records. The
cloud service or a locally paired Sense BE479 issues the session tokens.
``PROTOCOL.md`` records what we know about the protocol.

This package needs the ``ble`` extra::

    pip install pyschlage[ble]

We tested this package on real locks. A BE489WB and a BE499WB2 each completed
the full protocol: discovery, the handshake, an authorized session, trait and
setting reads, the lock-state read, lock and unlock of the bolt, and a setting
write that was then set back.

We tested local pairing, ownership and reconnection on a Sense BE479
through an ESPHome Bluetooth proxy. Neither Encode model asked for a new
CAT during testing. :class:`SenseAccessCodes` manages the access codes of a
BE479. This package does not support access codes on other models, or logs.

``scripts/ble_probe.py`` in the repository runs the protocol on a real lock one
stage at a time. It does not change the lock unless you tell it to.

.. note::

   Three things to know before you use this package.

   Use :func:`find_lock` to find a lock. Do not match on values yourself. The
   function uses three identifiers, because no one identifier works on all
   locks. A BE489WB advertises the address in ``macAddress``. An Encode Plus
   advertises the address of its Bluetooth radio, which the cloud reports
   separately as :attr:`~pyschlage.aio.Lock.device_uid`. If neither matches,
   the function uses the name that a lock makes from its serial number. Only
   one source confirms this name, and some locks do not always advertise it.
   Do not match on a name only because it looks like a Schlage name. A
   different lock can answer the first step of the handshake and then stop
   answering, because your SAT is for a different lock. This looks the same
   as a protocol bug.

   If a record from the lock does not decrypt, or arrives when no record is
   expected, the receive counter still moves forward. After that, the session
   cannot decrypt more records. The app has the same problem, so the protocol
   possibly causes it. Thus, a call that fails in this way, times out, or is
   cancelled closes the session. To continue, open a new session.

   A lock does not always accept a new connection immediately after an
   **authorized** session. A BE489WB did not answer a second connection
   immediately after a full session. It did answer when the previous
   connection stopped during the handshake. Thus, be ready to connect again.
   If a lock does not answer, first find out which device was connected to it
   a short time before. Do not assume that the protocol failed.
"""

try:
    from .access_codes import SenseAccessCodes
    from .backend import (
        BleBackend,
        GattChannel,
        advertised_mac,
        advertised_name,
        connect,
        discover,
        find_lock,
        matches,
    )
    from .commissioning import Pairing, commission
    from .session import Session
    from .uweave import AuthMode
except ModuleNotFoundError as ex:
    if (ex.name or "").partition(".")[0] not in ("bleak", "cbor2", "Crypto"):
        raise
    raise ImportError(
        "pyschlage.ble needs the ble extra: pip install pyschlage[ble]", name=ex.name
    ) from ex

__all__ = (
    "AuthMode",
    "BleBackend",
    "GattChannel",
    "Pairing",
    "SenseAccessCodes",
    "Session",
    "advertised_mac",
    "advertised_name",
    "commission",
    "connect",
    "discover",
    "find_lock",
    "matches",
)
