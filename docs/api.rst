API Reference
=============


Main API
--------

Start with the :class:`pyschlage.Schlage <pyschlage.Schlage>` object. With
it, you can get the locks of a Schlage account and operate them.

.. autoclass:: pyschlage.Schlage
   :members:
   :special-members: __init__


Authentication
--------------

Before you make a :class:`Schlage <pyschlage.Schlage>` object, make a
:class:`pyschlage.Auth <pyschlage.Auth>` object. It handles authentication
and sends the requests.

.. autoclass:: pyschlage.Auth
   :members:
   :special-members: __init__


Locks
-----

The :class:`Schlage <pyschlage.Schlage>` object gives you
:class:`Lock <pyschlage.lock.Lock>` objects. Each
:class:`Lock <pyschlage.lock.Lock>` can fetch more data, such as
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

Some :class:`Lock <pyschlage.lock.Lock>` attributes are enumerations. If
the lock reports a value that is not in this list, the value becomes
``UNKNOWN``.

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

The :meth:`Schlage.users() <pyschlage.Schlage.users>` method and the
:attr:`Lock.users <pyschlage.lock.Lock.users>` attribute return
:class:`User <pyschlage.user.User>` objects.

.. autoclass:: pyschlage.user.User
   :members:
   :undoc-members:


Asynchronous API
----------------

:mod:`pyschlage.aio` is an asynchronous version of the API above, for code
that runs in an event loop. It does not replace the synchronous API. The
synchronous API does not change, and we support both.

The asynchronous API is also different in its design. The models are
immutable snapshots that only hold state. The
:class:`Schlage <pyschlage.aio.Schlage>` client sends all requests. A method
that changes a lock returns an updated snapshot. It does not change the
snapshot that you gave it. Two snapshots with the same state are equal, so it
is easy to find if something changed.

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

Lock writes go through a :class:`LockBackend <pyschlage.aio.LockBackend>`.
The backend connects to the lock to change it. The library can use the cloud
service or a direct Bluetooth LE connection. Both backends take and return
snapshots, so the result does not show which backend was used. A backend has
only the operations that all backends can do. Access codes, logs, users and
notifications are available only from the cloud, so they are on
:class:`Schlage <pyschlage.aio.Schlage>`.

.. autoclass:: pyschlage.aio.LockBackend
   :members:

.. autoclass:: pyschlage.aio.CloudBackend
   :members:
   :special-members: __init__

.. autoclass:: pyschlage.aio.Setting
   :members:
   :undoc-members:

A :class:`Transport <pyschlage.aio.Transport>` is the layer between the
client and the network. To connect to the service in a different way, or to
replace HTTP in tests, give your own implementation to
:meth:`Schlage.from_transport <pyschlage.aio.Schlage.from_transport>`.

.. autoclass:: pyschlage.aio.Transport
   :members:

.. autoclass:: pyschlage.aio.AiohttpTransport
   :members:
   :special-members: __init__


Bluetooth LE
------------

.. note::

   We tested this on a BE489WB and a BE499WB2: discovery, the session
   handshake, trait and setting reads, the lock-state read, and lock and
   unlock of the bolt. Three things are not tested:

   - We have not seen a lock ask for a new Cloud Access Token. We tested that
     path only to the point where a lock refused a token that it did not ask
     for.
   - Access codes are intentionally not available over Bluetooth. Use the
     cloud service for them.
   - A lock does not always accept a new connection immediately after an
     authorized session. If you connect again immediately, be ready to retry.

Over Bluetooth LE, the locks use Google's uWeave protocol. uWeave sends
CBOR-encoded RPC records through two GATT characteristics. An AES-EAX session
encrypts the records. The cloud service issues the macaroon tokens that
authorize the session. ``PROTOCOL.md`` in the repository records what we know
about the protocol.

.. automodule:: pyschlage.ble
   :no-members:

:func:`pyschlage.ble.find_lock` scans for a lock.
:func:`pyschlage.ble.connect` connects to the lock, runs the session
handshake, and yields a :class:`BleBackend <pyschlage.ble.BleBackend>`. This
is a usual :class:`LockBackend <pyschlage.aio.LockBackend>`. It needs the
session tokens of the lock. The cloud service gives them as
:attr:`Lock.sat <pyschlage.aio.Lock.sat>` and
:attr:`Lock.cat <pyschlage.aio.Lock.cat>`. Keep both secret. A lock can also
ask for a new token. :meth:`Schlage.mint_cat <pyschlage.aio.Schlage.mint_cat>`
gets one.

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
