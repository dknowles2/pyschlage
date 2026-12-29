Supported devices
=================

The Schlage cloud service uses the same API for all locks on an account.
Thus, :meth:`Schlage.locks() <pyschlage.Schlage.locks>` returns a
:class:`~pyschlage.lock.Lock` for each model that the service knows. The
models are different in the attributes that they report and the settings
that they accept.


Lock models
-----------

``Lock.device_type`` holds the ``devicetypeId`` from the service. Its prefix
identifies the product:

.. list-table::
   :header-rows: 1
   :widths: 34 12 14 40

   * - Product
     - Model
     - Prefix
     - :class:`~pyschlage.device.DeviceType`
   * - Schlage Encode
     - BE489
     - ``be489``
     - ``ENCODE``
   * - Schlage Encode Plus
     - BE499
     - ``be499``
     - ``ENCODE_PLUS``
   * - Schlage Encode Lever
     - FE789
     - ``fe789``
     - ``ENCODE_LEVER``
   * - Schlage Arrive
     - BE459
     - ``be459``
     - ``ARRIVE``
   * - Schlage Sense Pro
     - BE889
     - ``be889``
     - ``SENSE_PRO``
   * - Schlage Sense
     - BE479
     - ``be479``
     - ``SENSE``
   * - Gainsborough Selene Entrance
     - GSELENT
     - ``gselent``
     - ``GAINSBOROUGH_SELENE_ENTRANCE``
   * - Gainsborough Selene Secure
     - GSELSEC
     - ``gselsec``
     - ``GAINSBOROUGH_SELENE_SECURE``
   * - Schlage Selene Entrance
     - SSELENT
     - ``sselent``
     - ``SCHLAGE_SELENE_ENTRANCE``
   * - Schlage Selene Secure
     - SSELSEC
     - ``sselsec``
     - ``SCHLAGE_SELENE_SECURE``
   * - Wi-Fi Adapter
     - BR400
     - ``br400``
     - ``BRIDGE``

The Wi-Fi Adapter is a separate device that connects a Sense to the cloud.
:meth:`Schlage.locks() <pyschlage.Schlage.locks>` asks the service only for
locks. Thus, it never returns an adapter as a
:class:`~pyschlage.lock.Lock`, although ``DeviceType.BRIDGE`` exists.

After the prefix there is a transport suffix. Newer hardware also has a
generation number:

``be489``
    The family, with no transport in the identifier.
``be489ble``, ``be489wifi``
    First generation, now connected over Bluetooth or over Wi-Fi.
``be489wb2``, ``be489ble2``, ``be489wifi2``
    Second generation, in the same three forms.
``be489wb3``, ``be489ble3``, ``be489wifi3``
    Third generation.

Encode has three generations. Encode Plus and Encode Lever have two. The
other models have one. Sense has no suffixes. It is always ``be479``.

A lock with the suffix ``ble`` was changed to Bluetooth and does not connect
to the cloud. Its device document still exists, so reads return the last
values that it reported. These values can be very old.


Feature support
---------------

``pyschlage`` does not filter by model. If the table says that a model does
not support a setting, the library still sends the call. The lock then
rejects or ignores it.

.. list-table::
   :header-rows: 1
   :widths: 32 15 11 12 11 11

   * -
     - Encode family [1]_
     - Arrive
     - Sense Pro
     - Selene
     - Sense
   * - Lock state and battery
     - yes
     - yes
     - yes
     - yes
     - yes
   * - :meth:`~pyschlage.lock.Lock.lock` /
       :meth:`~pyschlage.lock.Lock.unlock`
     - yes
     - yes
     - yes
     - yes
     - command [2]_
   * - Access codes
     - yes
     - yes
     - yes
     - yes
     - yes
   * - Credentials (key fobs)
     - no
     - no
     - no
     - yes [6]_
     - no
   * - Dual-door linked locks
     - no
     - no
     - no
     - yes [7]_
     - no
   * - :meth:`~pyschlage.lock.Lock.logs`
     - yes
     - yes
     - yes
     - limited [3]_
     - limited [3]_
   * - :meth:`~pyschlage.lock.Lock.set_auto_lock_time`
     - yes [4]_
     - yes [4]_
     - yes [4]_
     - yes [4]_
     - yes [4]_
   * - :meth:`~pyschlage.lock.Lock.set_beeper`
     - yes
     - yes
     - yes
     - yes
     - yes
   * - :meth:`~pyschlage.lock.Lock.set_lock_and_leave`
     - yes
     - yes
     - no
     - no
     - yes
   * - ``alarm_mode``, ``alarm_sensitivity``
     - yes
     - no
     - yes
     - no [5]_
     - yes

.. [1] Encode, Encode Plus and Encode Lever. They operate almost the same.
.. [2] A Sense is not a Wi-Fi lock. Thus,
   :meth:`~pyschlage.lock.Lock.lock` sends a ``changelockstate`` command
   through the Wi-Fi Adapter. It does not write ``lockState`` directly.
.. [3] The log endpoint is the same for all models. But Sense and Selene
   locks can return fewer entries than a large ``limit`` asks for.
.. [4] Each model accepts a different set of delays. See
   `Auto-lock delays`_.
.. [5] Selene locks have only an on/off alarm. They do not have the modes and
   sensitivity levels of the other models. Thus, ``alarm_mode`` has a
   different meaning on Selene locks.
.. [6] Existing key fob credentials can be read, updated, and deleted over
   the cloud API; enrolling a new key fob requires Bluetooth LE.
.. [7] Dual-door pairing status and synchronization options can be read via
   :attr:`~pyschlage.lock.Lock.dual_door` and configured via
   :meth:`~pyschlage.lock.Lock.set_dual_door_config` (or
   :meth:`pyschlage.aio.Schlage.set_dual_door_config`); pairing and unpairing
   two locks requires Bluetooth LE.

If a lock does not report an attribute, the attribute is ``None``. No error
occurs. ``door_state`` is an example. It has a meaning only on a lock with a
door position sensor. On other locks, it is ``DoorState.UNKNOWN``.


Capabilities of each lock
-------------------------

The model does not set these four capabilities. The lock reports them in the
``supportedFeatures`` attribute.
:attr:`Lock.supported_features <pyschlage.lock.Lock.supported_features>`
gives them as a :class:`~pyschlage.lock.SupportedFeatures` instance.

``variable_length_access_codes`` (``vlac``)
    Variable-length access codes. Without this capability, each code on the
    lock must have exactly ``access_code_length`` digits. This length is set
    when the lock is set up. With this capability, each code can have 4 to 8
    digits. Sense Pro always has it.
``scheduled_locking`` (``scheduledLocking``)
    Locking on a schedule. Encode Plus also needs firmware 4 or later.
    See :attr:`~pyschlage.lock.Lock.supports_scheduled_locking`,
    :attr:`~pyschlage.lock.Lock.schedules`, and
    :meth:`~pyschlage.lock.Lock.set_schedules` (or
    :meth:`pyschlage.aio.Schlage.set_schedules`).
``activity_alarm`` (``activityAlarm``)
    The activity alarm. A lock connected over Bluetooth uses a different
    rule. It needs firmware 11 or later on a first-generation Encode, or 3 or
    later on a second-generation Encode or Encode Lever.
``wifi_update_command`` (``wifiUpdateCommand``)
    Whether the lock accepts the Wi-Fi firmware update command.


Auto-lock delays
----------------

:meth:`~pyschlage.lock.Lock.auto_lock_times` returns the delays that a
lock supports. :meth:`~pyschlage.lock.Lock.set_auto_lock_time` rejects all
other delays. The list depends on the model of the lock. For an unknown
device type, the list is :data:`~pyschlage.lock.AUTO_LOCK_TIMES`, which has
the delays of all models:

======================  =================================================
Model                   Delays (seconds)
======================  =================================================
Encode, Arrive, Selene  0, 15, 30, 60, 120, 240, 360, 600
Encode Plus             0, 15, 30, 60, 120, 240, 300
Encode Lever            0, 5, 15, 30, 60, 120, 240, 360, 600
Sense                   0, 15, 30, 60, 120, 240
Sense Pro               0, 30, 60, 120, 300, 600, 900, 1800
======================  =================================================

``0`` disables auto-lock. Only Encode Lever accepts 5 seconds. Only Sense
Pro accepts 900 or 1800.


Not implemented
---------------

The service supports some functions that ``pyschlage`` does not have:

- **Enrolling new credentials** (key fobs and NFC), which requires
  Bluetooth LE enrollment mode; reading, updating, and deleting existing
  credentials over the cloud API is supported.
- **Dual-door pairing and unpairing**, which requires Bluetooth LE; reading
  dual-door status and updating linked-lock synchronization options over the
  cloud API is supported.
- **Firmware updates**.
- **Commissioning** a new lock, which needs Bluetooth.

The synchronous API does not support Bluetooth. It uses only the cloud
service. Thus, for a lock that was changed to Bluetooth, the synchronous API
can only read old values. For Bluetooth, see :mod:`pyschlage.ble`.
