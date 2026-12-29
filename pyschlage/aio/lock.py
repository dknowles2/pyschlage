"""Immutable snapshots of Schlage WiFi locks."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
import datetime
from typing import Any, cast

from .. import payload
from ..credential import match_credential_for_log
from ..device import (
    WIFI_DEVICE_TYPES,
    AlarmMode,
    BatteryState,
    DoorState,
    LockState,
    OperatingMode,
)
from ..lock import (
    DualDoorConfig,
    LockSchedule,
    LockStateMetadata,
    RelatedDevice,
    SupportedFeatures,
    auto_lock_times_for,
    determine_last_changed_by,
    is_keypad_disabled,
    lock_diagnostics,
    lock_fields,
    preserve_lock_state_metadata,
    supports_credentials,
    supports_scheduled_locking,
)
from ..log import LockLog
from ..user import User
from .credential import Credential


@dataclass(frozen=True, slots=True)
class Lock:
    """A Schlage WiFi lock.

    This is a frozen snapshot of the state of the lock when it was fetched.
    The methods on :class:`pyschlage.aio.Schlage` that change the lock return
    a new ``Lock``. They do not change this one. Two snapshots are equal when
    they have the same state. The values in a snapshot, such as :attr:`users`
    and :attr:`lock_state_metadata`, are usual objects that you can change.
    Do not change them.
    """

    device_id: str
    """Schlage-generated unique device identifier."""

    device_type: str = ""
    """The device type of the lock."""

    name: str = ""
    """User-specified name of the lock."""

    model_name: str = ""
    """The model name of the lock."""

    connected: bool = False
    """Whether the lock is connected to WiFi."""

    battery_level: int | None = None
    """The remaining battery level of the lock.

    This is an integer between 0 and 100 or None if lock is unavailable.
    """

    battery_voltage: int | None = None
    """The no-load battery voltage of the lock, in millivolts.

    The lock measures this value when the motor is stopped, and sends it in
    its diagnostics. It is None if the lock does not send it.
    """

    is_locked: bool | None = None
    """Whether the device is currently locked or None if lock is unavailable.

    A lock that supports deadlocking reports True when it is deadlocked. A
    lock in passage mode reports False.
    """

    is_jammed: bool | None = None
    """Whether the lock reports that it is jammed.

    This is True for a jammed bolt and for a jammed motor. It is None if the
    lock is unavailable.
    """

    lock_state: LockState | None = None
    """The raw lock state reported by the lock, or None if unavailable.

    Exposes states such as :attr:`~pyschlage.device.LockState.DEADLOCKED`,
    :attr:`~pyschlage.device.LockState.PASSAGE_MODE`, and
    :attr:`~pyschlage.device.LockState.MOTOR_JAMMED` that :attr:`is_locked`
    and :attr:`is_jammed` collapse into booleans. Unrecognized integer values
    map to :attr:`~pyschlage.device.LockState.UNKNOWN`.
    """

    lock_state_metadata: LockStateMetadata | None = None
    """Metadata about the current lock state."""

    last_talked_time: datetime.datetime | None = None
    """UTC timestamp of the last communication reported by the cloud, or None.

    Parsed from ``attributes.lastTalkedTime`` (which the cloud may return as an
    ISO-8601 string or a single-element list of strings).
    """

    beeper_enabled: bool = False
    """Whether the keypress beep is enabled."""

    lock_and_leave_enabled: bool = False
    """Whether lock-and-leave (a.k.a. "1-Touch Locking") feature is enabled."""

    auto_lock_time: int = 0
    """Time (in seconds) after which the lock will automatically lock itself."""

    firmware_version: str | None = None
    """The firmware version installed on the lock or None if lock is unavailable."""

    mac_address: str | None = None
    """The MAC address for the lock or None if lock is unavailable."""

    device_uid: str | None = None
    """The address of the Bluetooth radio of the lock, as hex digits only.

    Only locks with a Bluetooth address different from :attr:`mac_address`
    report this. These are the Encode Plus family. An Encode does not report
    ``deviceUid``. If a lock reports both, a Bluetooth scan sees this address.
    It does not have the separators that :attr:`mac_address` has.
    """

    ble_firmware_version: str | None = None
    """The firmware version of the lock's Bluetooth radio."""

    wifi_firmware_version: str | None = None
    """The firmware version of the lock's WiFi radio.

    This is None for locks without a WiFi radio.
    """

    keypad_firmware_version: str | None = None
    """The firmware version of the lock's keypad."""

    serial_number: str | None = None
    """The serial number of the lock."""

    manufacturer_name: str | None = None
    """The manufacturer name reported by the lock."""

    access_code_length: int | None = None
    """The number of digits in the access codes of this lock, or None.

    The cloud API sends ``0`` or ``-1`` when it has no value. These values
    become ``None``. The value can be ``None`` when the lock has a set code
    length. A BE489WB and a BE499WB2 both report ``0`` to the cloud, but
    report 4 over Bluetooth. The Schlage app uses the Bluetooth value. To
    find if the lock accepts codes of 4 to 8 digits, see
    :attr:`supported_features` (``variable_length_access_codes``).
    """

    max_user_codes: int | None = None
    """The maximum number of access codes this lock can store."""

    battery_low_state: BatteryState | None = None
    """The general battery state that the lock reports.

    This is not related to :attr:`battery_level`. A lock can report a low
    battery before the level decreases much.
    """

    door_state: DoorState | None = None
    """The state of the door, for locks with a door position sensor.

    This is None for locks without one.
    """

    alarm_mode: AlarmMode | None = None
    """The event that starts the built-in alarm of the lock."""

    alarm_sensitivity: int | None = None
    """The sensitivity of the built-in alarm of the lock."""

    act_alarm_buzzer_enabled: bool | None = None
    """Whether the lock beeps when the activity alarm triggers, or None if unavailable."""

    operating_mode: OperatingMode | None = None
    """The protocol that the lock uses."""

    schedules: list[LockSchedule] = field(default_factory=list)
    """Configured scheduled-locking entries for this lock.

    Empty disabled placeholder slots (no days selected) are omitted. Note that
    the Schlage mobile app treats slot 1 as primary (if slot 1 is disabled, the
    app treats scheduled locking as off), whereas this list exposes all
    non-placeholder entries reported by the lock.
    """

    max_schedules: int | None = None
    """Maximum number of scheduled-locking slots reported by the lock, or None."""

    supported_features: SupportedFeatures = field(default_factory=SupportedFeatures)
    """Capabilities advertised by the lock."""

    related_devices: list[RelatedDevice] = field(default_factory=list)
    """Related devices associated with this lock.

    Used by Schlage Sense (``be479``) locks and Sense WiFi Bridges
    (``br400``) to link a Sense lock to its bridge; not used for Selene
    dual-door linking.
    """

    dual_door: DualDoorConfig | None = None
    """Dual-door linked-lock configuration reported by Selene locks, or None."""

    timezone: datetime.timezone | None = None
    """The fixed UTC offset reported by the cloud for the lock, or None.

    Reported by the cloud API in signed quarter-hour increments from UTC
    (e.g. ``-20`` for UTC-05:00). This is a fixed offset as reported by the
    cloud and may or may not include daylight saving time. Do not pass this
    value to :meth:`pyschlage.code.TemporarySchedule.from_aware` or
    :meth:`~pyschlage.code.TemporarySchedule.to_aware` (or use it for
    :class:`~pyschlage.lock.LockSchedule`), because the lock's clock follows
    DST and a fixed offset can be off by an hour part of the year; use a
    :class:`zoneinfo.ZoneInfo` for the lock's location instead. Returns
    ``None`` when unavailable, invalid, or for Schlage Sense (``be479``) and
    bridged locks (locks with non-empty ``relatedDevices``), where the Schlage
    app discards the cloud value.
    """

    role: str | None = None
    """The authenticated user's role for this lock (e.g. ``"owner"``, ``"admin"``, or ``"guest"``)."""

    users: dict[str, User] = field(default_factory=dict)
    """Users with access to this lock, keyed by their ID."""

    _cat: str = field(default="", repr=False, compare=False)

    _sat: str = field(default="", repr=False, compare=False)

    _json: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_json(cls, json: dict[str, Any]) -> Lock:
        """Creates a Lock from a JSON object.

        :meta private:
        """
        return cls(_json=json, **lock_fields(cast(payload.LockJson, json)))

    @property
    def sat(self) -> str:
        """The SAT that :func:`pyschlage.ble.connect` needs, as hex.

        This is a secret. With :attr:`cat`, anyone in Bluetooth range can
        operate the lock. It is empty if the service does not send one.
        """
        return self._sat

    @property
    def cat(self) -> str:
        """The Cloud Access Token that :func:`pyschlage.ble.connect` needs, as hex.

        This is a secret, like :attr:`sat`. It is empty if the service does
        not send one.
        """
        return self._cat

    @property
    def is_wifi_lock(self) -> bool:
        """Whether this lock connects to the cloud service directly over WiFi.

        Other locks connect through a bridge. Writes to them use a different
        method.
        """
        return any(self.device_type.startswith(p) for p in WIFI_DEVICE_TYPES)

    def refreshed(self, json: dict[str, Any]) -> Lock:
        """Returns the snapshot that replaces this one after a fetch or write.

        The new snapshot keeps the record of who last changed the lock, as a
        synchronous :class:`pyschlage.lock.Lock` does when it refreshes.

        :param json: The lock's JSON, as the service returned it.
        :type json: dict
        :rtype: pyschlage.aio.Lock
        :meta private:
        """
        fresh = Lock.from_json(json)
        return replace(
            fresh,
            lock_state_metadata=preserve_lock_state_metadata(
                self.lock_state_metadata, fresh.lock_state_metadata
            ),
        )

    def auto_lock_times(self) -> tuple[int, ...]:
        """Returns the auto-lock delays that this lock supports, in seconds.

        :meth:`pyschlage.aio.Schlage.set_auto_lock_time` accepts these delays
        for this lock. A delay of ``0`` turns off the auto-lock feature.

        :rtype: tuple[int, ...]
        """
        return auto_lock_times_for(self.device_type)

    @property
    def supports_credentials(self) -> bool:
        """Whether this lock supports key fob credentials.

        Only Selene-family locks support key fob credentials.
        """
        return supports_credentials(self.device_type)

    @property
    def supports_scheduled_locking(self) -> bool:
        """Whether this lock supports scheduled locking.

        Requires :attr:`supported_features` ``.scheduled_locking`` to be True,
        and on Encode Plus (``be499*``) locks also requires firmware major
        version 4 or later.
        """
        return supports_scheduled_locking(
            self.device_type, self.firmware_version, self.supported_features
        )

    def get_diagnostics(self) -> dict[Any, Any]:
        """Returns a redacted dict of the raw JSON for diagnostics purposes."""
        return lock_diagnostics(self._json)

    def last_changed_by(self) -> str | None:
        """Determines the last entity or user that changed the lock state.

        :rtype: str or None
        """
        return determine_last_changed_by(self.lock_state_metadata, self.users)

    @staticmethod
    def keypad_disabled(logs: list[LockLog]) -> bool:
        """Returns True if the keypad is currently disabled.

        :param logs: Recent logs, as returned by
            :meth:`pyschlage.aio.Schlage.get_logs`.
        :type logs: list[pyschlage.log.LockLog]
        :rtype: bool
        """
        return is_keypad_disabled(logs)

    @staticmethod
    def credential_for_log(
        log: LockLog, credentials: Iterable[Credential]
    ) -> Credential | None:
        """Finds the credential that caused a :class:`~pyschlage.log.LockLog`.

        Matches ``log.fob_id`` (falling back to ``log.access_code_id`` on key
        fob events) case-insensitively with hyphens stripped.

        :param log: The log entry to attribute.
        :type log: pyschlage.log.LockLog
        :param credentials: Credentials fetched for this lock.
        :type credentials: Iterable[pyschlage.aio.Credential]
        :rtype: pyschlage.aio.Credential | None
        """
        return match_credential_for_log(log, credentials)
