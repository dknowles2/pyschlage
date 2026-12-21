API Reference
=============


Main API
--------

The main entry-point into pyschlage is through the
:class:`pyschlage.Schlage <pyschlage.Schlage>` object.
From there you can access the locks associated with a
Schlage account, and interact with them directly.

.. autoclass:: pyschlage.Schlage
   :members:
   :special-members: __init__


Authentication
--------------

Creating a :class:`Schlage <pyschlage.Schlage>`
object first requires creating an authentication and
transport object, which is encapsulated in the
:class:`pyschlage.Auth <pyschlage.Auth>` object.

.. autoclass:: pyschlage.Auth
   :members:
   :special-members: __init__


Locks
-----

The :class:`Schlage <pyschlage.Schlage>` object
provides access to :class:`Lock <pyschlage.lock.Lock>`
objects. Each instance of a :class:`Lock <pyschlage.lock.Lock>`
itself can fetch additional data such as
:class:`access codes <pyschlage.code.AccessCode>` and
:class:`log entries <pyschlage.log.LockLog>`.

.. autoclass:: pyschlage.lock.Lock
   :members:
   :undoc-members:
   :inherited-members:

.. autoclass:: pyschlage.lock.LockStateMetadata
   :members:
   :undoc-members:

.. autoclass:: pyschlage.lock.SupportedFeatures
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.AccessCode
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.RecurringSchedule
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.MultiRecurringSchedule
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.TemporarySchedule
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.DaysOfWeek
   :members:
   :undoc-members:

.. autoclass:: pyschlage.log.LockLog
   :members:
   :undoc-members:


Device attributes
-----------------

Several :class:`Lock <pyschlage.lock.Lock>` attributes are reported as
enumerations. Values the lock reports that are not listed here are mapped
to ``UNKNOWN``.

.. autoclass:: pyschlage.device.DeviceType
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.AlarmMode
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.BatteryState
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.LockState
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.DoorState
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.OperatingMode
   :members:
   :undoc-members:


Users
-----

The :class:`Schlage <pyschlage.Schlage>` object's
:meth:`users() <pyschlage.Schlage.users>` method, as well as the
:attr:`Lock.users <pyschlage.lock.Lock.users>` attribute, return
:class:`User <pyschlage.user.User>` objects.

.. autoclass:: pyschlage.user.User
   :members:
   :undoc-members:


Asynchronous API
----------------

:mod:`pyschlage.aio` is an asynchronous equivalent of the API above, for
callers running inside an event loop. It is a separate surface rather than a
replacement: the synchronous API is unchanged and both are supported.

It differs in shape as well as in being awaitable. The models are immutable
snapshots that only hold state, and the
:class:`Schlage <pyschlage.aio.Schlage>` client owns every request; a method
that changes a lock returns the updated snapshot rather than modifying the one
it was given. Two snapshots describing the same state compare equal, so a
caller can cheaply tell whether anything changed.

.. code-block:: python

    import pyschlage.aio

    async with pyschlage.aio.connect("username", "password") as schlage:
        locks = await schlage.get_locks()
        locked = await schlage.set_locked(locks[0], True)

.. autoclass:: pyschlage.aio.Schlage
   :members:
   :special-members: __init__

.. autofunction:: pyschlage.aio.connect

.. autoclass:: pyschlage.aio.Lock
   :members:
   :undoc-members:

.. autoclass:: pyschlage.aio.AccessCode
   :members:
   :undoc-members:

.. autoclass:: pyschlage.aio.NewAccessCode
   :members:
   :undoc-members:

Lock writes go through a :class:`LockBackend <pyschlage.aio.LockBackend>`,
which is how the library reaches a lock to change it. The cloud service is one
way; a direct Bluetooth LE connection will be another. Both take and return
snapshots, so a caller cannot tell from the result which way it went. Only the
operations every backend can carry out live there — access codes, logs, users
and notifications are cloud-only and stay on
:class:`Schlage <pyschlage.aio.Schlage>`.

.. autoclass:: pyschlage.aio.LockBackend
   :members:

.. autoclass:: pyschlage.aio.CloudBackend
   :members:
   :special-members: __init__

.. autoclass:: pyschlage.aio.Setting
   :members:
   :undoc-members:

The network seam is a :class:`Transport <pyschlage.aio.Transport>`. Supply an
implementation of it to :meth:`Schlage.from_transport
<pyschlage.aio.Schlage.from_transport>` to reach the service some other way,
or to stub out HTTP entirely in tests.

.. autoclass:: pyschlage.aio.Transport
   :members:

.. autoclass:: pyschlage.aio.AiohttpTransport
   :members:
   :special-members: __init__


Bluetooth LE
------------

.. note::

   Exercised against a BE489WB and a BE499WB2: discovery, the session
   handshake, trait and settings reads, the lock-state read, and moving the
   bolt in both directions. Three things are not covered. A lock asking for a
   freshly minted Cloud Access Token has never been seen, so that branch has
   run only as far as a lock refusing a token it did not ask for. Access codes
   are deliberately not implemented over Bluetooth and stay the cloud
   service's business. And a lock will not always grant a fresh connection
   immediately after an authorized session, so a caller that reconnects at
   once should expect to retry.

Locks speak Google's uWeave over Bluetooth LE: CBOR-encoded RPC records over
two GATT characteristics, inside an AES-EAX session authorized by macaroons
the cloud service issues. ``PROTOCOL.md`` in the repository documents what is
known of the protocol.

.. automodule:: pyschlage.ble
   :no-members:

:func:`pyschlage.ble.find_lock` scans for a lock and
:func:`pyschlage.ble.connect` connects to it, runs the session handshake and
yields a :class:`BleBackend <pyschlage.ble.BleBackend>`, which is a
:class:`LockBackend <pyschlage.aio.LockBackend>` like any other. It needs the
lock's session tokens, which come from the cloud service as
:attr:`Lock.sat <pyschlage.aio.Lock.sat>` and
:attr:`Lock.cat <pyschlage.aio.Lock.cat>`. Treat both as secrets. A lock may
also ask for a freshly minted token, which
:meth:`Schlage.mint_cat <pyschlage.aio.Schlage.mint_cat>` supplies.

.. code-block:: python

    from functools import partial

    import pyschlage.ble

    device = await pyschlage.ble.find_lock(lock)
    if device is None:
        raise RuntimeError("Lock not found. Is it awake and in range?")
    async with pyschlage.ble.connect(
        device,
        sat=lock.sat,
        cat=lock.cat,
        user_id=schlage.user_id,
        mint_cat=partial(schlage.mint_cat, lock),
    ) as ble:
        locked = await ble.set_locked(lock, True)

.. autofunction:: pyschlage.ble.connect

.. autoclass:: pyschlage.ble.AuthMode
   :members:
   :undoc-members:

.. autofunction:: pyschlage.ble.find_lock

.. autofunction:: pyschlage.ble.discover

.. autofunction:: pyschlage.ble.matches

.. autofunction:: pyschlage.ble.advertised_mac

.. autofunction:: pyschlage.ble.advertised_name

.. autoclass:: pyschlage.ble.BleBackend
   :members:
   :special-members: __init__

.. autoclass:: pyschlage.ble.Session
   :members:
   :special-members: __init__

.. autoclass:: pyschlage.ble.GattChannel
   :members:
   :special-members: __init__


Diagnostics
-----------

The :mod:`pyschlage.diagnostics` module runs end-to-end checks against an
account and writes two reports: a Markdown one holding a feature support
table and the pyschlage changes needed for full support, which can be pasted
into a `GitHub issue <https://github.com/dknowles2/pyschlage/issues>`_, and a
redacted JSON one holding the raw device attributes.

.. code-block:: bash

    $ python -m pyschlage.diagnostics

.. automodule:: pyschlage.diagnostics

.. autofunction:: pyschlage.diagnostics.collect

.. autofunction:: pyschlage.diagnostics.main

.. autoclass:: pyschlage.diagnostics.DiagnosticsReport
   :members:
   :undoc-members:

.. autoclass:: pyschlage.diagnostics.LockDiagnostics
   :members:
   :undoc-members:

.. autoclass:: pyschlage.diagnostics.CheckResult
   :members:
   :undoc-members:

.. autoclass:: pyschlage.diagnostics.FeatureSupport
   :members:
   :undoc-members:

.. autoclass:: pyschlage.diagnostics.FeatureStatus
   :members:
   :undoc-members:


Exceptions
----------

.. automodule:: pyschlage.exceptions
   :members:
   :undoc-members:

.. toctree::
   :maxdepth: 2
   :caption: Contents:
