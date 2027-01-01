"""Lock object used for Schlage WiFi devices."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import astuple, dataclass, field
import datetime
from enum import IntEnum
from http import HTTPStatus
import math
import re
from typing import Any, TypedDict, TypeVar, cast

from . import payload, request
from .auth import Auth
from .code import AccessCode, DaysOfWeek
from .common import fromisoformat, redact, send
from .credential import (
    DEFAULT_CREDENTIAL_LIMIT,
    Credential,
    extract_credential_id,
    find_credential_by_id,
    match_credential_for_log,
)
from .device import (
    SELENE_DEVICE_TYPES,
    WIFI_DEVICE_TYPES,
    AlarmMode,
    AsyncCommandResponse,
    BatteryState,
    Device,
    DeviceType,
    DoorState,
    LockState,
    OperatingMode,
    check_command_error,
    response_json_or_none,
)
from .exceptions import NotAuthenticatedError, UnknownError
from .firmware import (
    Firmware,
    firmware_endpoint_for,
    firmware_sni_for,
    parse_firmware_manifest,
    validate_firmware_update_args,
)
from .invitation import Invitation, invitation_to_json
from .log import KEYPAD_DISABLED_INVALID_CODE, LockLog
from .notification import ON_UNLOCK_ACTION, Notification
from .request import DELETE_ALL_FOBS
from .user import User, lock_user_to_json

_ENCODE_AUTO_LOCK_TIMES = (0, 15, 30, 60, 120, 240, 360, 600)
_AUTO_LOCK_TIMES_BY_DEVICE_TYPE: dict[DeviceType, tuple[int, ...]] = {
    DeviceType.ENCODE: _ENCODE_AUTO_LOCK_TIMES,
    DeviceType.ARRIVE: _ENCODE_AUTO_LOCK_TIMES,
    DeviceType.GAINSBOROUGH_SELENE_ENTRANCE: _ENCODE_AUTO_LOCK_TIMES,
    DeviceType.GAINSBOROUGH_SELENE_SECURE: _ENCODE_AUTO_LOCK_TIMES,
    DeviceType.SCHLAGE_SELENE_ENTRANCE: _ENCODE_AUTO_LOCK_TIMES,
    DeviceType.SCHLAGE_SELENE_SECURE: _ENCODE_AUTO_LOCK_TIMES,
    DeviceType.ENCODE_PLUS: (0, 15, 30, 60, 120, 240, 300),
    DeviceType.ENCODE_LEVER: (0, 5, 15, 30, 60, 120, 240, 360, 600),
    DeviceType.SENSE: (0, 15, 30, 60, 120, 240),
    DeviceType.SENSE_PRO: (0, 30, 60, 120, 300, 600, 900, 1800),
}

AUTO_LOCK_TIMES = tuple(
    sorted(
        {
            delay
            for delays in _AUTO_LOCK_TIMES_BY_DEVICE_TYPE.values()
            for delay in delays
        }
    )
)

_DEFAULT_ACCESS_CODE_LIMIT = 30
_WIRE_SCHEDULE_SLOTS = 2
_DEFAULT_SCHEDULE_HOUR = 22
_DEFAULT_SCHEDULE_MINUTE = 0
_MIN_SCHEDULE_HOUR = 0
_MAX_SCHEDULE_HOUR = 23
_MIN_SCHEDULE_MINUTE = 0
_MAX_SCHEDULE_MINUTE = 59
_ENCODE_PLUS_SCHEDULE_MIN_FIRMWARE_MAJOR = 4
_DUAL_DOOR_UNLOCK_TOGETHER = 1 << 0
_DUAL_DOOR_LOCK_TOGETHER = 1 << 1
_DUAL_DOOR_DEADLOCK_TOGETHER = 1 << 2
_DUAL_DOOR_KEYS = ("pairingStatus", "linkedDevMacAddr", "config")
# Valid IANA UTC offset range in signed quarter-hours (-12:00 to +14:00).
# Also excludes the Schlage app's NO_TIMEZONE sentinel (-999) and bogus
# Sense/bridged values such as -60.
_MIN_TIMEZONE_QUARTER_HOURS = -48
_MAX_TIMEZONE_QUARTER_HOURS = 56
_ACCESS_CODE_LIMIT_BY_DEVICE_TYPE: dict[DeviceType, int] = {
    DeviceType.ENCODE: 100,
    DeviceType.ENCODE_PLUS: 100,
    DeviceType.ENCODE_LEVER: 100,
    DeviceType.ARRIVE: 250,
    DeviceType.SENSE_PRO: 250,
    DeviceType.GAINSBOROUGH_SELENE_ENTRANCE: 250,
    DeviceType.GAINSBOROUGH_SELENE_SECURE: 250,
    DeviceType.SCHLAGE_SELENE_ENTRANCE: 250,
    DeviceType.SCHLAGE_SELENE_SECURE: 250,
}

# How the states in the lockState attribute map to the two booleans of a
# lock. If a lock reports a different state, we do not guess. We treat the
# lock as unavailable.
_LOCKED_STATES = (LockState.LOCKED, LockState.DEADLOCKED)
_UNLOCKED_STATES = (LockState.UNLOCKED, LockState.PASSAGE_MODE)
_JAMMED_STATES = (LockState.JAMMED, LockState.MOTOR_JAMMED)


@dataclass
class LockStateMetadata:
    """Metadata about the current lock state."""

    action_type: str
    """The action type that last changed the lock state."""

    uuid: str | None = None
    """The UUID of the actor that changed the lock state."""

    name: str | None = None
    """Name of the access code that changed the lock state.

    If an access code did not change the lock state, this is None.
    """

    @classmethod
    def from_json(cls, json: dict[str, Any]) -> LockStateMetadata:
        """Creates a LockStateMetadata from a JSON object.

        :meta private:
        """
        metadata_json = cast(payload.LockStateMetadataJson, json)
        return cls(
            action_type=metadata_json["actionType"],
            uuid=metadata_json["UUID"],
            name=metadata_json["name"],
        )


@dataclass(frozen=True)
class SupportedFeatures:
    """Capabilities advertised by the lock."""

    activity_alarm: bool = False
    """Whether the lock supports the activity alarm."""

    scheduled_locking: bool = False
    """Whether the lock supports locking on a schedule."""

    variable_length_access_codes: bool = False
    """Whether the lock supports variable-length access codes (4 to 8 digits)."""

    wifi_update_command: bool = False
    """Whether the lock accepts the WiFi firmware update command."""

    @classmethod
    def from_json(cls, json: dict[str, Any]) -> SupportedFeatures:
        """Creates a SupportedFeatures from a JSON object.

        :meta private:
        """
        return cls(
            activity_alarm=(json.get("activityAlarm") or 0) >= 1,
            scheduled_locking=(json.get("scheduledLocking") or 0) >= 1,
            variable_length_access_codes=(json.get("vlac") or 0) >= 1,
            wifi_update_command=(json.get("wifiUpdateCommand") or 0) >= 1,
        )


@dataclass(frozen=True)
class RelatedDevice:
    """A related device entry from ``relatedDevices``.

    In the Schlage cloud service, ``relatedDevices`` links Schlage Sense
    (``be479``) locks and Sense WiFi Bridges (``br400``). It is not used for
    Selene dual-door linked locks (see :class:`DualDoorConfig`).
    """

    device_id: str
    """Schlage-generated unique device identifier."""

    device_type: str = ""
    """The device type of the related device."""

    name: str = ""
    """User-specified name of the related device."""

    physical_id: str = ""
    """Physical identifier (typically MAC address) of the related device."""

    role: str | None = None
    """User role on the related device, if reported."""

    @classmethod
    def from_json(cls, json: Mapping[str, Any]) -> RelatedDevice:
        """Creates a RelatedDevice from a JSON mapping.

        :meta private:
        """
        device_id = json.get("deviceId")
        if not isinstance(device_id, str) or not device_id:
            raise ValueError("RelatedDevice requires a non-empty string deviceId.")
        raw_type = json.get("devicetypeId")
        raw_name = json.get("name")
        raw_physical_id = json.get("physicalId")
        raw_role = json.get("role")
        return cls(
            device_id=device_id,
            device_type=raw_type if isinstance(raw_type, str) else "",
            name=raw_name if isinstance(raw_name, str) else "",
            physical_id=raw_physical_id if isinstance(raw_physical_id, str) else "",
            role=raw_role if isinstance(raw_role, str) and raw_role else None,
        )


@dataclass(frozen=True)
class DualDoorConfig:
    """Dual-door linked-lock configuration for Selene-family locks.

    Parsed from ``attributes.dualDoorComm``. Dual-door pairing and unpairing
    happen over Bluetooth LE; the cloud API exposes pairing status, the linked
    lock's MAC address, and synchronization options via a 3-bit bitmask.
    """

    paired: bool = False
    """Whether this lock is paired with a linked dual-door lock."""

    linked_device_mac_address: str | None = None
    """MAC address of the linked lock (``linkedDevMacAddr``), or None."""

    unlock_together: bool = False
    """Whether unlocking one lock also unlocks the linked lock (bit ``1``)."""

    lock_together: bool = False
    """Whether locking one lock also locks the linked lock (bit ``2``)."""

    deadlock_together: bool = False
    """Whether deadlocking one lock also deadlocks the linked lock (bit ``4``)."""

    def to_bitmask(self) -> int:
        """Returns the 3-bit integer bitmask for the dual-door sync options.

        Bit ``1`` is :attr:`unlock_together`, bit ``2`` is
        :attr:`lock_together`, and bit ``4`` is :attr:`deadlock_together`.

        :rtype: int
        """
        mask = 0
        if self.unlock_together:
            mask |= _DUAL_DOOR_UNLOCK_TOGETHER
        if self.lock_together:
            mask |= _DUAL_DOOR_LOCK_TOGETHER
        if self.deadlock_together:
            mask |= _DUAL_DOOR_DEADLOCK_TOGETHER
        return mask

    @classmethod
    def from_json(cls, json: Mapping[str, Any]) -> DualDoorConfig:
        """Creates a DualDoorConfig from a JSON mapping.

        :meta private:
        """
        if not any(key in json for key in _DUAL_DOOR_KEYS):
            raise ValueError("dualDoorComm object contains no recognized fields.")

        raw_paired = json.get("pairingStatus")
        if raw_paired is None:
            paired = False
        elif type(raw_paired) is bool:
            paired = raw_paired
        elif type(raw_paired) is int and raw_paired in (0, 1):
            paired = bool(raw_paired)
        else:
            raise TypeError(f"pairingStatus must be a bool or 0/1, got {raw_paired!r}")

        raw_mac = json.get("linkedDevMacAddr")
        if raw_mac is None:
            linked_mac = None
        elif isinstance(raw_mac, str):
            linked_mac = raw_mac or None
        else:
            raise TypeError(
                f"linkedDevMacAddr must be a str or None, got {type(raw_mac).__name__}"
            )

        raw_config = json.get("config")
        if raw_config is None:
            config = 0
        elif type(raw_config) is int and raw_config >= 0:
            config = raw_config
        else:
            raise TypeError(f"config must be a non-negative int, got {raw_config!r}")

        return cls(
            paired=paired,
            linked_device_mac_address=linked_mac,
            unlock_together=bool(config & _DUAL_DOOR_UNLOCK_TOGETHER),
            lock_together=bool(config & _DUAL_DOOR_LOCK_TOGETHER),
            deadlock_together=bool(config & _DUAL_DOOR_DEADLOCK_TOGETHER),
        )


@dataclass
class LockSchedule:
    """A recurring scheduled-locking entry for a lock.

    Scheduled locking automatically locks the door at a local wall-clock time
    on selected days of the week. It is lock-only (there is no unlock action)
    and uses the lock's configured local time, with no timezone conversion.
    """

    days_of_week: DaysOfWeek = field(default_factory=DaysOfWeek)
    """Days of the week on which the lock should automatically lock."""

    start_hour: int = _DEFAULT_SCHEDULE_HOUR
    """Hour of the day (0-23, 24-hour local clock) to lock."""

    start_minute: int = _DEFAULT_SCHEDULE_MINUTE
    """Minute of the hour (0-59) to lock."""

    enabled: bool = True
    """Whether this schedule is enabled.

    Note: The Schlage mobile app always clears disabled slots to no days
    (``"00"``). Keeping days set on a disabled schedule is preserved by
    ``pyschlage`` but is unverified against lock firmware.
    """

    def _validate(self) -> None:
        if not isinstance(self.days_of_week, DaysOfWeek):
            raise TypeError(
                "days_of_week must be a DaysOfWeek instance, "
                f"got {type(self.days_of_week).__name__}"
            )
        days = astuple(self.days_of_week)
        if not all(type(day) is bool for day in days):
            raise TypeError("All days_of_week fields must be bool.")
        if (
            type(self.start_hour) is not int
            or not _MIN_SCHEDULE_HOUR <= self.start_hour <= _MAX_SCHEDULE_HOUR
        ):
            raise ValueError(
                f"start_hour must be an integer between {_MIN_SCHEDULE_HOUR} and "
                f"{_MAX_SCHEDULE_HOUR}, got {self.start_hour!r}"
            )
        if (
            type(self.start_minute) is not int
            or not _MIN_SCHEDULE_MINUTE <= self.start_minute <= _MAX_SCHEDULE_MINUTE
        ):
            raise ValueError(
                f"start_minute must be an integer between {_MIN_SCHEDULE_MINUTE} and "
                f"{_MAX_SCHEDULE_MINUTE}, got {self.start_minute!r}"
            )
        if not isinstance(self.enabled, bool):
            raise TypeError(
                f"enabled must be a bool, got {type(self.enabled).__name__}"
            )
        if self.enabled and not any(days):
            raise ValueError(
                "An enabled LockSchedule must have at least one day of the week set."
            )

    def __post_init__(self) -> None:
        self._validate()

    @classmethod
    def from_json(cls, json: Mapping[str, Any]) -> LockSchedule:
        """Creates a LockSchedule from a JSON dict.

        :meta private:
        """
        raw_days = json.get("daysOfWeek")
        if raw_days is None or raw_days == "":
            raw_days = "00"
        elif not isinstance(raw_days, str):
            raise TypeError(
                f"daysOfWeek must be a hex string, got {type(raw_days).__name__}"
            )
        days = DaysOfWeek.from_str(raw_days)
        raw_disabled = json.get("disabled")
        enabled = type(raw_disabled) is int and raw_disabled == 0 and any(astuple(days))
        raw_hour = json.get("startHour")
        raw_minute = json.get("startMinute")
        return cls(
            days_of_week=days,
            start_hour=_DEFAULT_SCHEDULE_HOUR if raw_hour is None else raw_hour,
            start_minute=(
                _DEFAULT_SCHEDULE_MINUTE if raw_minute is None else raw_minute
            ),
            enabled=enabled,
        )

    def to_json(self, schedule_num: int) -> dict[str, Any]:
        """Returns a JSON dict of this LockSchedule for a 1-based slot index.

        :meta private:
        """
        self._validate()
        if type(schedule_num) is not int or schedule_num < 1:
            raise ValueError(
                f"schedule_num must be a positive integer, got {schedule_num!r}"
            )
        return {
            "scheduleNum": schedule_num,
            "startHour": self.start_hour,
            "startMinute": self.start_minute,
            "daysOfWeek": self.days_of_week.to_str().zfill(2),
            "disabled": 0 if self.enabled else 1,
        }


# Keys of the raw JSON of a lock that are safe to show in diagnostics. All
# other keys are redacted.
_DIAGNOSTICS_ALLOWED = [
    "attributes.accessCodeLength",
    "attributes.actAlarmBuzzerEnabled",
    "attributes.actAlarmState",
    "attributes.adminOnlyEnabled",
    "attributes.actuationCurrentMax",
    "attributes.alarmSelection",
    "attributes.alarmSensitivity",
    "attributes.alarmState",
    "attributes.autoLockTime",
    "attributes.batteryChangeDate",
    "attributes.batteryLevel",
    "attributes.batteryLowState",
    "attributes.batterySaverConfig",
    "attributes.batterySaverState",
    "attributes.beeperEnabled",
    "attributes.bleFirmwareVersion",
    "attributes.diagnostics.currentVoltage",
    "attributes.diagnostics.filterVoltage",
    "attributes.diagnostics.noLoadVoltage",
    "attributes.doorState",
    "attributes.dualDoorComm.config",
    "attributes.dualDoorComm.pairingStatus",
    "attributes.firmwareUpdate",
    "attributes.hardwareVersion",
    "attributes.homePosCurrentMax",
    "attributes.keypadFirmwareVersion",
    "attributes.lastTalkedTime",
    "attributes.lockAndLeaveEnabled",
    "attributes.lockState",
    "attributes.lockStateMetadata.actionType",
    "attributes.mainFirmwareVersion",
    "attributes.manufacturerName",
    "attributes.maxSchedule",
    "attributes.maxUserCodes",
    "attributes.mode",
    "attributes.modelName",
    "attributes.opMode",
    "attributes.periodicDeepQueryTimeSetting",
    "attributes.profileVersion",
    "attributes.psPollEnabled",
    "attributes.scheduleParams",
    "attributes.supportedFeatures.activityAlarm",
    "attributes.supportedFeatures.scheduledLocking",
    "attributes.supportedFeatures.vlac",
    "attributes.supportedFeatures.wifiUpdateCommand",
    "attributes.timezone",
    "attributes.wifiFirmwareVersion",
    "attributes.wifiRssi",
    "connected",
    "connectivityUpdated",
    "created",
    "devicetypeId",
    "lastUpdated",
    "modelName",
    "name",
    "role",
    "timezone",
]


def lock_state_booleans(lock_state: int | None) -> tuple[bool | None, bool | None]:
    """Maps a reported :class:`pyschlage.device.LockState` to two booleans.

    If a lock reports a state that is not in the known set, we do not guess.
    We return two Nones, which means that the lock is unavailable.

    :param lock_state: The state that the lock reported, if any.
    :type lock_state: int or None
    :return: Whether the lock is locked, and whether it is jammed.
    :rtype: tuple[bool or None, bool or None]
    :meta private:
    """
    if lock_state not in _LOCKED_STATES + _UNLOCKED_STATES + _JAMMED_STATES:
        return None, None
    return lock_state in _LOCKED_STATES, lock_state in _JAMMED_STATES


def lock_diagnostics(json: dict[str, Any]) -> dict[Any, Any]:
    """Returns a redacted copy of the raw JSON of a lock, for diagnostics.

    :meta private:
    """
    return redact(json, allowed=_DIAGNOSTICS_ALLOWED)


class LockFields(TypedDict):
    """The fields of a lock, read from its JSON representation.

    The type checker checks ``**fields`` when it is given to a model
    constructor. Thus, a model that uses :func:`lock_fields` must accept
    these fields with these types, and no others.

    :meta private:
    """

    device_id: str
    name: str
    model_name: str
    device_type: str
    connected: bool
    battery_level: int | None
    battery_voltage: int | None
    is_locked: bool | None
    is_jammed: bool | None
    lock_state: LockState | None
    lock_state_metadata: LockStateMetadata | None
    last_talked_time: datetime.datetime | None
    beeper_enabled: bool
    lock_and_leave_enabled: bool
    auto_lock_time: int
    firmware_version: str | None
    ble_firmware_version: str | None
    wifi_firmware_version: str | None
    keypad_firmware_version: str | None
    mac_address: str | None
    device_uid: str | None
    serial_number: str | None
    manufacturer_name: str | None
    access_code_length: int | None
    max_user_codes: int | None
    battery_low_state: BatteryState | None
    door_state: DoorState | None
    alarm_mode: AlarmMode | None
    alarm_sensitivity: int | None
    act_alarm_buzzer_enabled: bool | None
    operating_mode: OperatingMode | None
    schedules: list[LockSchedule]
    max_schedules: int | None
    supported_features: SupportedFeatures
    related_devices: list[RelatedDevice]
    dual_door: DualDoorConfig | None
    timezone: datetime.timezone | None
    role: str | None
    users: dict[str, User]
    _cat: str
    _sat: str


_E = TypeVar("_E", bound=IntEnum)


def _enum_or_none(enum: type[_E], value: int | None) -> _E | None:
    """Returns the enum member for a reported value, or None if there is none."""
    return None if value is None else enum(value)


def _parse_max_schedules(value: Any) -> int | None:
    """Parses ``attributes.maxSchedule`` (wire string) into a positive int or None."""
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isascii() and stripped.isdigit():
            parsed = int(stripped)
            return parsed if parsed > 0 else None
    return None


def _parse_schedules(raw: Any) -> list[LockSchedule]:
    """Parses ``attributes.scheduleParams`` into a list of LockSchedule objects.

    Entries are sorted by ``scheduleNum`` when present. Disabled placeholder
    slots with no days selected (``disabled != 0`` and ``daysOfWeek == "00"``)
    and malformed entries are omitted so that an unconfigured or partially
    corrupt schedule never breaks lock parsing.
    """
    if not isinstance(raw, list):
        return []
    entries = [entry for entry in raw if isinstance(entry, dict)]
    entries.sort(
        key=lambda e: (
            e["scheduleNum"] if type(e.get("scheduleNum")) is int else float("inf")
        )
    )
    schedules: list[LockSchedule] = []
    for entry in entries:
        try:
            sched = LockSchedule.from_json(entry)
        except (ValueError, TypeError):
            continue
        if sched.enabled or any(astuple(sched.days_of_week)):
            schedules.append(sched)
    return schedules


def _parse_related_devices(raw: Any) -> list[RelatedDevice]:
    """Parses ``relatedDevices`` into a list of RelatedDevice objects.

    Non-list values and malformed or non-dict entries are skipped so that an
    unexpected payload never breaks lock parsing.
    """
    if not isinstance(raw, list):
        return []
    related: list[RelatedDevice] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        try:
            related.append(RelatedDevice.from_json(entry))
        except (ValueError, TypeError):
            continue
    return related


def _parse_dual_door(raw: Any) -> DualDoorConfig | None:
    """Parses ``attributes.dualDoorComm`` into a DualDoorConfig or None.

    Missing, empty, or malformed values return ``None`` rather than failing
    lock parsing.
    """
    if not isinstance(raw, Mapping):
        return None
    try:
        return DualDoorConfig.from_json(raw)
    except (ValueError, TypeError):
        return None


def _parse_timezone(
    raw: Any,
    *,
    device_type: str,
    has_related_devices: bool,
) -> datetime.timezone | None:
    """Parses ``attributes.timezone`` (signed quarter-hours from UTC).

    Returns ``None`` for Schlage Sense (``be479``) locks and bridged locks
    (locks with ``relatedDevices``), matching ``SenseRemoteDeviceService`` in
    the Schlage Home app, which overwrites ``attributes.timezone`` with
    ``NO_TIMEZONE`` (``-999``) for those devices. Also returns ``None`` for
    missing, non-integer, boolean, non-finite, or out-of-range values.
    """
    if device_type.startswith(DeviceType.SENSE) or has_related_devices:
        return None
    if type(raw) is int:
        quarter_hours = raw
    elif type(raw) is float:
        if not math.isfinite(raw) or not raw.is_integer():
            return None
        quarter_hours = int(raw)
    else:
        return None
    if not (
        _MIN_TIMEZONE_QUARTER_HOURS <= quarter_hours <= _MAX_TIMEZONE_QUARTER_HOURS
    ):
        return None
    return datetime.timezone(datetime.timedelta(minutes=15 * quarter_hours))


def _parse_last_talked_time(raw: Any) -> datetime.datetime | None:
    """Parses ``attributes.lastTalkedTime`` into a UTC-aware datetime or None.

    In Schlage Home 8.2.0, ``lastTalkedTime`` uses ``StringOrArrayElement``,
    so the cloud may send either an ISO-8601 string or a single-element list
    of strings. Unparseable, empty, or non-string values return ``None``.
    """
    if isinstance(raw, list):
        raw = raw[0] if raw else None
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        parsed = fromisoformat(stripped)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.UTC)
    return parsed.astimezone(datetime.UTC)


def _parse_act_alarm_buzzer(raw: Any) -> bool | None:
    """Parses ``attributes.actAlarmBuzzerEnabled`` into a bool or None.

    The cloud API sends ``0`` or ``1`` when supported, and ``-1`` or omits the
    field when unsupported (for example, on Schlage Sense locks).
    """
    if type(raw) is bool:
        return raw
    if type(raw) is int and raw in (0, 1):
        return bool(raw)
    return None


def alarm_mode_attributes(
    mode: AlarmMode,
    sensitivity: int | None = None,
    buzzer_enabled: bool | None = None,
    *,
    device_type: str = "",
) -> dict[str, int]:
    """Validates built-in alarm arguments and builds the cloud attributes dict.

    Matches the Schlage Home 8.2.0 rules:

    - ``AlarmMode.DISABLED`` writes ``alarmSensitivity: -1``.
    - Armed modes (``LOCK_UNLOCK``, ``TAMPER``, ``FORCED_ENTRY``) write
      ``alarmSensitivity`` in ``1..5`` (1 = highest, 5 = lowest; default ``3``).
    - Schlage Sense (``be479*``) locks omit ``actAlarmBuzzerEnabled``.
    - Non-Sense locks (including Encode and Selene) always include
      ``actAlarmBuzzerEnabled`` (``1`` only when ``mode`` is
      ``AlarmMode.LOCK_UNLOCK`` and ``buzzer_enabled`` is ``True``; ``0``
      otherwise).

    :meta private:
    """
    if not isinstance(mode, AlarmMode):
        raise TypeError(f"mode must be an AlarmMode, got {type(mode).__name__}")
    if mode is AlarmMode.UNKNOWN:
        raise ValueError("mode cannot be AlarmMode.UNKNOWN")
    if buzzer_enabled is not None and type(buzzer_enabled) is not bool:
        raise TypeError(
            f"buzzer_enabled must be a bool or None, got {type(buzzer_enabled).__name__}"
        )

    if mode is AlarmMode.DISABLED:
        if sensitivity is not None and not (
            type(sensitivity) is int and sensitivity == -1
        ):
            raise ValueError("sensitivity cannot be set when disabling the alarm")
        wire_sensitivity = -1
    elif sensitivity is None:
        wire_sensitivity = 3
    elif type(sensitivity) is int and 1 <= sensitivity <= 5:
        wire_sensitivity = sensitivity
    else:
        raise ValueError(
            f"sensitivity must be an integer between 1 and 5, got {sensitivity!r}"
        )

    attrs: dict[str, int] = {
        "alarmSelection": int(mode),
        "alarmSensitivity": wire_sensitivity,
    }
    if device_type.startswith(DeviceType.SENSE):
        if buzzer_enabled is not None:
            raise ValueError("buzzer_enabled is not supported on Schlage Sense locks")
        return attrs

    if buzzer_enabled is True and mode is not AlarmMode.LOCK_UNLOCK:
        raise ValueError("buzzer_enabled can only be True with AlarmMode.LOCK_UNLOCK")
    attrs["actAlarmBuzzerEnabled"] = 1 if buzzer_enabled else 0
    return attrs


def dual_door_config_to_bitmask(
    *,
    unlock_together: bool,
    lock_together: bool,
    deadlock_together: bool,
) -> int:
    """Validates strict boolean dual-door flags and returns their 3-bit bitmask.

    :meta private:
    """
    for name, value in (
        ("unlock_together", unlock_together),
        ("lock_together", lock_together),
        ("deadlock_together", deadlock_together),
    ):
        if type(value) is not bool:
            raise TypeError(f"{name} must be a bool, got {type(value).__name__}")
    return DualDoorConfig(
        unlock_together=unlock_together,
        lock_together=lock_together,
        deadlock_together=deadlock_together,
    ).to_bitmask()


def _owner_user_id(users: Mapping[str, User], fallback_user_id: str) -> str:
    """Returns the lock owner's user ID, or ``fallback_user_id`` if none."""
    for user in users.values():
        if user.role and user.role.lower() == "owner" and user.user_id:
            return user.user_id
    return fallback_user_id


def _validate_bridge_link_args(
    bridge_device_id: str,
    device_id: str,
    device_type: str,
    mac_address: str | None,
) -> tuple[str, str, str]:
    if not isinstance(bridge_device_id, str) or not bridge_device_id.strip():
        raise ValueError("bridge_device_id must be a non-empty string.")
    if not isinstance(device_id, str) or not device_id.strip():
        raise ValueError("Lock must have a non-empty device_id.")
    if not isinstance(device_type, str) or not device_type.startswith(DeviceType.SENSE):
        raise ValueError(
            "Only Schlage Sense (be479) locks can be linked or unlinked with a bridge."
        )
    if not isinstance(mac_address, str) or not mac_address.strip():
        raise ValueError("Lock must have a mac_address to link or unlink a bridge.")
    return bridge_device_id.strip(), device_id.strip(), mac_address.strip()


def link_lock_to_bridge_request(
    bridge_device_id: str,
    *,
    device_id: str,
    device_type: str,
    mac_address: str | None,
    cat: str,
    sat: str,
    users: Mapping[str, User],
    fallback_user_id: str,
) -> request.Request:
    """Builds a ``linklock`` command request for a Sense WiFi Bridge.

    :meta private:
    """
    bridge_id, lock_id, mac = _validate_bridge_link_args(
        bridge_device_id, device_id, device_type, mac_address
    )
    if not cat or not sat:
        raise ValueError("Lock must have CAT and SAT tokens to link to a bridge.")
    return request.link_lock(
        bridge_id,
        device_id=lock_id,
        device_type=device_type,
        mac_address=mac,
        cat=cat,
        sat=sat,
        user_id=_owner_user_id(users, fallback_user_id),
    )


def unlink_lock_from_bridge_request(
    bridge_device_id: str,
    *,
    device_id: str,
    device_type: str,
    mac_address: str | None,
    users: Mapping[str, User],
    fallback_user_id: str,
) -> request.Request:
    """Builds an ``unlinklock`` command request for a Sense WiFi Bridge.

    :meta private:
    """
    bridge_id, lock_id, mac = _validate_bridge_link_args(
        bridge_device_id, device_id, device_type, mac_address
    )
    return request.unlink_lock(
        bridge_id,
        device_id=lock_id,
        device_type=device_type,
        mac_address=mac,
        user_id=_owner_user_id(users, fallback_user_id),
    )


def _firmware_major_version(firmware_version: str | None) -> int:
    """Returns the major version integer before the first dot, or 0 on parse error."""
    if not firmware_version:
        return 0
    major = firmware_version.split(".", 1)[0]
    if major.isascii() and major.isdigit():
        return int(major)
    return 0


def supports_credentials(device_type: str) -> bool:
    """Returns whether a lock supports key fob credentials.

    :meta private:
    """
    return any(device_type.startswith(p) for p in SELENE_DEVICE_TYPES)


def validate_lock_name(name: str) -> str:
    """Validates and strips a lock name.

    :raise ValueError: When ``name`` is not a non-blank string.

    :meta private:
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Lock name must be a non-empty string.")
    return name.strip()


def is_full_lock_json(body: Any) -> bool:
    """Returns whether ``body`` has the required keys for ``Lock.from_json``.

    :meta private:
    """
    return (
        isinstance(body, dict)
        and isinstance(body.get("deviceId"), str)
        and isinstance(body.get("name"), str)
        and isinstance(body.get("devicetypeId"), str)
        and isinstance(body.get("attributes"), dict)
    )


def supports_scheduled_locking(
    device_type: str,
    firmware_version: str | None,
    supported_features: SupportedFeatures,
) -> bool:
    """Returns whether a lock supports scheduled locking.

    :meta private:
    """
    if not supported_features.scheduled_locking:
        return False
    if device_type.startswith(DeviceType.ENCODE_PLUS):
        return (
            _firmware_major_version(firmware_version)
            >= _ENCODE_PLUS_SCHEDULE_MIN_FIRMWARE_MAJOR
        )
    return True


def schedule_lock_to_json(
    schedules: Sequence[LockSchedule], *, max_schedules: int | None = None
) -> dict[str, Any]:
    """Validates and serializes scheduled-locking slots for ``PUT devices/{id}``.

    Always sends ``maxSchedules: 2`` with 2 slots, matching the Schlage mobile
    app. If ``max_schedules`` is a positive integer less than 2, at most that
    many schedules are accepted.

    :meta private:
    """
    if isinstance(schedules, (str, bytes, bytearray)):
        raise TypeError(
            "schedules must be a sequence of LockSchedule instances, "
            f"got {type(schedules).__name__}"
        )
    limit = (
        min(max_schedules, _WIRE_SCHEDULE_SLOTS)
        if type(max_schedules) is int and max_schedules > 0
        else _WIRE_SCHEDULE_SLOTS
    )
    if len(schedules) > limit:
        raise ValueError(
            f"At most {limit} schedules are supported, got {len(schedules)}."
        )
    seen_enabled: set[tuple[int, int, tuple[bool, ...]]] = set()
    enabled_schedules: list[LockSchedule] = []
    disabled_schedules: list[LockSchedule] = []
    for sched in schedules:
        if not isinstance(sched, LockSchedule):
            raise TypeError(f"Expected LockSchedule, got {type(sched).__name__}")
        sched._validate()
        if sched.enabled:
            key = (sched.start_hour, sched.start_minute, astuple(sched.days_of_week))
            if key in seen_enabled:
                raise ValueError("Duplicate enabled lock schedules are not allowed.")
            seen_enabled.add(key)
            enabled_schedules.append(sched)
        else:
            disabled_schedules.append(sched)

    # Slot 1 acts as primary in the Schlage app (if slot 1 is disabled, the app
    # treats scheduled locking as turned off), so place enabled schedules first.
    ordered = enabled_schedules + disabled_schedules
    placeholder = LockSchedule(
        days_of_week=DaysOfWeek(*(False,) * 7),
        start_hour=_DEFAULT_SCHEDULE_HOUR,
        start_minute=_DEFAULT_SCHEDULE_MINUTE,
        enabled=False,
    )
    padded = ordered + [placeholder] * (_WIRE_SCHEDULE_SLOTS - len(ordered))
    return {
        "maxSchedules": _WIRE_SCHEDULE_SLOTS,
        "scheduleParams": [
            sched.to_json(schedule_num=i) for i, sched in enumerate(padded, start=1)
        ],
    }


def lock_fields(json: payload.LockJson) -> LockFields:
    """Maps the JSON representation of a lock to the field names of
    :class:`Lock`.

    All lock JSON from the cloud service is read here. Thus, the sync and
    async models use the same mapping, and there is no second copy.

    :meta private:
    """
    attributes = json["attributes"]

    raw_lock_state = attributes.get("lockState")
    is_locked, is_jammed = lock_state_booleans(raw_lock_state)

    lock_state_metadata = None
    if "lockStateMetadata" in attributes:
        lock_state_metadata = LockStateMetadata.from_json(
            attributes["lockStateMetadata"]
        )

    users: dict[str, User] = {}
    for user_json in json.get("users", []):
        user = User.from_json(user_json)
        if user.user_id:
            users[user.user_id] = user

    supported_features = SupportedFeatures.from_json(
        attributes.get("supportedFeatures") or {}
    )
    raw_access_code_length = attributes.get("accessCodeLength")
    access_code_length = (
        raw_access_code_length
        if type(raw_access_code_length) is int and raw_access_code_length > 0
        else None
    )

    raw_role = json.get("role")
    role = (
        raw_role.strip().lower()
        if isinstance(raw_role, str) and raw_role.strip()
        else None
    )

    device_type = json["devicetypeId"]
    raw_related_devices = json.get("relatedDevices")
    related_devices = _parse_related_devices(raw_related_devices)
    lock_timezone = _parse_timezone(
        attributes.get("timezone"),
        device_type=device_type,
        has_related_devices=(
            isinstance(raw_related_devices, list) and len(raw_related_devices) > 0
        ),
    )

    return {
        "device_id": json["deviceId"],
        "name": json["name"],
        "model_name": json.get("modelName", ""),
        "device_type": device_type,
        "connected": json.get("connected", False),
        "battery_level": attributes.get("batteryLevel"),
        "battery_voltage": (attributes.get("diagnostics") or {}).get("noLoadVoltage"),
        "is_locked": is_locked,
        "is_jammed": is_jammed,
        "lock_state": _enum_or_none(LockState, raw_lock_state),
        "lock_state_metadata": lock_state_metadata,
        "last_talked_time": _parse_last_talked_time(attributes.get("lastTalkedTime")),
        "beeper_enabled": attributes.get("beeperEnabled") == 1,
        "lock_and_leave_enabled": attributes.get("lockAndLeaveEnabled") == 1,
        "auto_lock_time": attributes.get("autoLockTime", 0),
        "firmware_version": attributes.get("mainFirmwareVersion"),
        "ble_firmware_version": attributes.get("bleFirmwareVersion"),
        "wifi_firmware_version": attributes.get("wifiFirmwareVersion"),
        "keypad_firmware_version": attributes.get("keypadFirmwareVersion"),
        "mac_address": attributes.get("macAddress"),
        "device_uid": attributes.get("deviceUid"),
        "serial_number": attributes.get("serialNumber"),
        "manufacturer_name": attributes.get("manufacturerName"),
        "access_code_length": access_code_length,
        "max_user_codes": attributes.get("maxUserCodes"),
        "battery_low_state": _enum_or_none(
            BatteryState, attributes.get("batteryLowState")
        ),
        "door_state": _enum_or_none(DoorState, attributes.get("doorState")),
        "alarm_mode": _enum_or_none(AlarmMode, attributes.get("alarmSelection")),
        "alarm_sensitivity": attributes.get("alarmSensitivity"),
        "act_alarm_buzzer_enabled": _parse_act_alarm_buzzer(
            attributes.get("actAlarmBuzzerEnabled")
        ),
        "operating_mode": _enum_or_none(OperatingMode, attributes.get("opMode")),
        "schedules": _parse_schedules(attributes.get("scheduleParams")),
        "max_schedules": _parse_max_schedules(attributes.get("maxSchedule")),
        "supported_features": supported_features,
        "related_devices": related_devices,
        "dual_door": _parse_dual_door(attributes.get("dualDoorComm")),
        "timezone": lock_timezone,
        "role": role,
        "_cat": json.get("CAT", ""),
        # The app reads the BLE session tokens from the attributes map. The
        # same document also has them at the top level. Use the attributes
        # map first, as the app does, and then the top level. The CAT above
        # is still read from the top level, because bridge commands use it.
        # We have not seen the two copies have different values.
        "_sat": attributes.get("SAT", json.get("SAT", "")),
        "users": users,
    }


def determine_last_changed_by(
    metadata: LockStateMetadata | None, users: dict[str, User]
) -> str | None:
    """Finds the last entity or user that changed the state of a lock.

    :meta private:
    """
    if metadata is None:
        return None

    user_suffix = ""
    if metadata.uuid is not None and (user := users.get(metadata.uuid)):
        user_suffix = f" - {user.name}"

    match metadata.action_type:
        case "deepQuery":
            # The service read the lock. Nobody changed it.
            return None
        case "thumbTurn":
            return "thumbturn"
        case "1touchLocking":
            return "1-touch locking"
        case "accesscode":
            return f"keypad - {metadata.name}"
        case "AppleHomeNFC":
            return f"apple nfc device{user_suffix}"
        case "virtualKey":
            return f"mobile device{user_suffix}"
    return "unknown"


class LockStateChange(TypedDict, total=False):
    """The fields of a lock that a ``changelockstate`` reply reports.

    Only the keys that were in the reply are present.

    :meta private:
    """

    is_locked: bool | None
    is_jammed: bool | None
    lock_state: LockState | None
    battery_level: int
    alarm_mode: AlarmMode


def lock_state_change_fields(resp_json: Any) -> LockStateChange:
    """Reads the reply to a ``changelockstate`` command.

    To operate a lock that is connected through a bridge, you send a command.
    You do not write an attribute. The reply gives the new state of the lock.
    This function returns the reported values, keyed by field name. The caller
    applies them.

    :meta private:
    :raise pyschlage.exceptions.UnknownError: When the reply has no result.
        The service does this when the lock did not change.
    """
    result = resp_json.get("result") if isinstance(resp_json, dict) else None
    if not isinstance(result, dict):
        error = resp_json.get("error") if isinstance(resp_json, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        status_code = error.get("statusCode") if isinstance(error, dict) else None
        raise UnknownError(
            message or "Failed to change lock state",
            status_code=(status_code if type(status_code) is int else None),
        )
    fields: LockStateChange = {}
    if "state" in result or "lockState" in result:
        raw_state = result["state"] if "state" in result else result["lockState"]
        fields["is_locked"], fields["is_jammed"] = lock_state_booleans(raw_state)
        fields["lock_state"] = _enum_or_none(LockState, raw_state)
    if (battery_level := result.get("batteryLevel")) is not None:
        fields["battery_level"] = battery_level
    raw_alarm = (
        result.get("alarmSelection")
        if "alarmSelection" in result
        else result.get("alarmEnabled")
    )
    if raw_alarm is not None:
        fields["alarm_mode"] = AlarmMode(raw_alarm)
    return fields


def preserve_lock_state_metadata(
    previous: LockStateMetadata | None, current: LockStateMetadata | None
) -> LockStateMetadata | None:
    """Returns the metadata to keep when a lock is refreshed.

    A ``deepQuery`` is a read of the lock by the service. Nobody changed the
    lock. If we used this metadata, we would lose the record of who last
    changed the lock. Thus, if there is previous metadata, we keep it.

    :meta private:
    """
    if (
        current is not None
        and current.action_type == "deepQuery"
        and previous is not None
    ):
        return previous
    return current


def auto_lock_times_for(device_type: str) -> tuple[int, ...]:
    """Returns the auto-lock delays that a lock of the given type supports.

    :meta private:
    """
    for prefix, times in _AUTO_LOCK_TIMES_BY_DEVICE_TYPE.items():
        if device_type.startswith(prefix):
            return times
    return AUTO_LOCK_TIMES


def access_code_limit(device_type: str, max_user_codes: int | None) -> int:
    """Returns the number of access codes to request from the service.

    :meta private:
    """
    if max_user_codes and max_user_codes > 0:
        return max_user_codes
    for prefix, limit in _ACCESS_CODE_LIMIT_BY_DEVICE_TYPE.items():
        if device_type.startswith(prefix):
            return limit
    return _DEFAULT_ACCESS_CODE_LIMIT


def is_keypad_disabled(logs: list[LockLog]) -> bool:
    """Returns whether the newest log in the list reports a disabled keypad.

    :meta private:
    """
    if not logs:
        return False
    newest_log = max(logs, key=lambda log: log.created_at)
    return newest_log.event_code == KEYPAD_DISABLED_INVALID_CODE


@dataclass
class Lock(Device):
    """A Schlage WiFi lock."""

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

    is_locked: bool | None = False
    """Whether the device is currently locked or None if lock is unavailable.

    A lock that supports deadlocking reports True when it is deadlocked. A
    lock in passage mode reports False.
    """

    is_jammed: bool | None = False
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
    """Whether lock-and-leave (also called "1-Touch Locking") is enabled."""

    auto_lock_time: int = 0
    """Time (in seconds) after which the lock will automatically lock itself."""

    firmware_version: str | None = None
    """The firmware version installed on the lock or None if lock is unavailable."""

    ble_firmware_version: str | None = None
    """The firmware version of the lock's Bluetooth radio."""

    wifi_firmware_version: str | None = None
    """The firmware version of the lock's WiFi radio.

    This is None for locks without a WiFi radio.
    """

    keypad_firmware_version: str | None = None
    """The firmware version of the lock's keypad."""

    mac_address: str | None = None
    """The MAC address for the lock or None if lock is unavailable."""

    device_uid: str | None = None
    """The address of the Bluetooth radio of the lock, as hex digits only.

    Only locks with a Bluetooth address different from :attr:`mac_address`
    report this. These are the Encode Plus family. An Encode does not report
    ``deviceUid``. If a lock reports both, a Bluetooth scan sees this address.
    It does not have the separators that :attr:`mac_address` has.
    """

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
    :class:`LockSchedule`), because the lock's clock follows DST and a fixed
    offset can be off by an hour part of the year; use a
    :class:`zoneinfo.ZoneInfo` for the lock's location instead. Returns
    ``None`` when unavailable, invalid, or for Schlage Sense (``be479``) and
    bridged locks (locks with non-empty ``relatedDevices``), where the Schlage
    app discards the cloud value.
    """

    role: str | None = None
    """The authenticated user's role for this lock (e.g. ``"owner"``, ``"admin"``, or ``"guest"``)."""

    users: dict[str, User] = field(default_factory=dict)
    """Users with access to this lock, keyed by their ID."""

    access_codes: dict[str, AccessCode] | None = None
    """Access codes for this lock, keyed by their ID."""

    credentials: dict[str, Credential] | None = None
    """Key fob credentials for this lock, keyed by their ID."""

    _cat: str = field(default="", repr=False)

    _sat: str = field(default="", repr=False)

    _json: dict[Any, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_json(cls, auth: Auth, json: dict[str, Any]) -> Lock:
        """Creates a Lock from a JSON object.

        :meta private:
        """
        return cls(_auth=auth, _json=json, **lock_fields(cast(payload.LockJson, json)))

    def get_diagnostics(self) -> dict[Any, Any]:
        """Returns a redacted dict of the raw JSON for diagnostics purposes."""
        return lock_diagnostics(self._json)

    def _is_wifi_lock(self) -> bool:
        return any(self.device_type.startswith(p) for p in WIFI_DEVICE_TYPES)

    def _update_with(self, json: dict[str, Any], *args: Any, **kwargs: Any) -> None:
        prev_metadata = self.lock_state_metadata
        super()._update_with(json, *args, **kwargs)
        self.lock_state_metadata = preserve_lock_state_metadata(
            prev_metadata, self.lock_state_metadata
        )

    def refresh(
        self,
        include_access_codes: bool = False,
        include_credentials: bool = False,
    ) -> None:
        """Refreshes the Lock state.

        :param include_access_codes: Whether to also refresh access codes.
            If False, access codes from a previous fetch are kept.
        :param include_credentials: Whether to also refresh key fob credentials
            on locks that support them (:attr:`supports_credentials`). Unsupported
            locks are skipped. If False, credentials from a previous fetch are kept.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        prev_access_codes = self.access_codes
        prev_credentials = self.credentials
        self._update_with(send(self._auth, request.get_lock(self.device_id)).json())
        if include_access_codes:
            self.refresh_access_codes()
        elif prev_access_codes is not None:
            self.access_codes = prev_access_codes
        if include_credentials and self.supports_credentials:
            self.refresh_credentials()
        elif prev_credentials is not None:
            self.credentials = prev_credentials

    def _put_attributes(self, attributes):
        if not self._auth:
            raise NotAuthenticatedError
        resp = send(self._auth, request.put_lock_attributes(self.device_id, attributes))
        self._update_with(resp.json())

    def _toggle(self, lock_state: int):
        if not self._auth:
            raise NotAuthenticatedError
        if self._is_wifi_lock():
            self._toggle_wifi(lock_state)
        else:
            self._toggle_bridge(lock_state)

    def _toggle_wifi(self, lock_state: int):
        self._put_attributes({"lockState": lock_state})

    def _toggle_bridge(self, lock_state: int):
        if not self._auth:
            raise NotAuthenticatedError  # pragma: no cover
        resp = send(
            self._auth,
            request.change_lock_state(
                self.device_id,
                cat=self._cat,
                user_id=self._auth.user_id,
                lock_state=lock_state,
            ),
        )
        for name, value in lock_state_change_fields(resp.json()).items():
            setattr(self, name, value)

    def lock(self):
        """Locks the device.

        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        self._toggle(1)

    def unlock(self):
        """Unlocks the device.

        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        self._toggle(0)

    def get_available_firmware(self) -> list[Firmware]:
        """Fetches available firmware releases for this lock from the manifest service.

        :rtype: list[pyschlage.firmware.Firmware]
        :raise ValueError: When :attr:`device_type` is not a recognized device type.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the lock is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        lock_type = firmware_endpoint_for(self.device_type)
        sni = firmware_sni_for(self.device_type, self.firmware_version)
        resp = send(
            self._auth,
            request.get_available_firmware(lock_type, sni=sni),
        )
        return parse_firmware_manifest(resp.json())

    def update_firmware(
        self, firmware_url: str, *, delay_update: bool = False
    ) -> AsyncCommandResponse:
        """Initiates a WiFi firmware update on this lock.

        Sends an asynchronous ``updatelockfirmware`` command. Check
        :attr:`supported_features` ``.wifi_update_command`` to verify that the
        lock advertises support for WiFi firmware updates, and check
        :attr:`AsyncCommandResponse.command_id` (and
        :attr:`~AsyncCommandResponse.error_status_code`) on the returned
        response to confirm acceptance.

        :param firmware_url: Download URL from :attr:`Firmware.url
            <pyschlage.firmware.Firmware.url>`.
        :type firmware_url: str
        :param delay_update: If ``True``, sends ``delayUpdate: 1`` to defer the
            update; if ``False`` (default), sends ``delayUpdate: 0`` to apply
            immediately.
        :type delay_update: bool
        :rtype: pyschlage.device.AsyncCommandResponse
        :raise TypeError: When ``firmware_url`` is not a string or
            ``delay_update`` is not a ``bool``.
        :raise ValueError: When ``firmware_url`` is empty or whitespace-only.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the lock is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        validate_firmware_update_args(firmware_url, delay_update)
        resp = send(
            self._auth,
            request.update_lock_firmware(
                self.device_id,
                user_id=self._auth.user_id,
                firmware_url=firmware_url,
                delay_update=delay_update,
            ),
        )
        return AsyncCommandResponse.from_json(response_json_or_none(resp))

    def last_changed_by(
        self,
        logs: list[LockLog] | None = None,
    ) -> str | None:
        """Finds the last entity or user that changed the lock state.

        :param logs: Not used. Kept for compatibility.
        :rtype: str | None
        """
        _ = logs  # For pylint
        return determine_last_changed_by(self.lock_state_metadata, self.users)

    def keypad_disabled(self, logs: list[LockLog] | None = None) -> bool:
        """Returns True if the keypad is currently disabled.

        :param logs: Recent logs. If None, new logs will be fetched.
        :type logs: list[LockLog] or None
        :rtype: bool
        """
        if logs is None:
            logs = self.logs()
        return is_keypad_disabled(logs)

    def logs(self, limit: int | None = None, sort_desc: bool = False) -> list[LockLog]:
        """Fetches activity logs for the lock.

        :param limit: The number of log entries to return.
        :type limit: int | None
        :param sort_desc: Whether to sort entries in descending order.
        :type sort_desc: bool (defaults to `False`)
        :rtype: list[pyschlage.log.LockLog]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        resp = send(
            self._auth,
            request.get_logs(self.device_id, limit=limit, sort_desc=sort_desc),
        )
        return [LockLog.from_json(lock_log) for lock_log in resp.json()]

    def clear_logs(self) -> None:
        """Clears activity logs for the lock.

        WiFi locks send ``DELETE devices/{deviceId}/logs``; non-WiFi (bridged
        Sense) locks send the ``clearhistory`` remote command. Neither endpoint
        has a UI caller in the Schlage Home 8.2.0 app. The ``clearhistory``
        payload is inferred by analogy with ``updatelockdatetime`` (no factory
        method exists in 8.2.0), and bridged-lock log clearing is untested
        against the live service.

        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        if self._is_wifi_lock():
            send(self._auth, request.delete_logs(self.device_id))
        else:
            resp = send(
                self._auth,
                request.clear_history(
                    self.device_id, cat=self._cat, user_id=self._auth.user_id
                ),
            )
            check_command_error(response_json_or_none(resp), "Failed to clear logs")

    def update_datetime(self) -> None:
        """Synchronizes the lock's clock with the cloud/bridge current time.

        Only supported on bridged (non-WiFi) locks such as Schlage Sense.
        WiFi locks synchronize their own clock and do not support the
        ``updatelockdatetime`` command.

        :raise ValueError: When called on a WiFi lock.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        # Reject unsupported lock types before checking auth, matching
        # set_auto_lock_time() and set_schedules().
        if self._is_wifi_lock():
            raise ValueError(
                "Updating lock datetime is only supported on bridged (non-WiFi) locks."
            )
        if not self._auth:
            raise NotAuthenticatedError
        resp = send(
            self._auth,
            request.update_lock_datetime(
                self.device_id, cat=self._cat, user_id=self._auth.user_id
            ),
        )
        check_command_error(
            response_json_or_none(resp), "Failed to update lock datetime"
        )

    def ping(self) -> bool:
        """Pings the lock to check whether it is reachable.

        Sends the ``pinglock`` command (used by the Schlage app for WiFi locks;
        skipped for guest users in the app). Returns ``True`` on HTTP 2xx and
        ``False`` on HTTP 504 (Gateway Timeout); other errors propagate.

        :rtype: bool
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other non-504 HTTP errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        try:
            resp = send(self._auth, request.ping_lock(self.device_id))
            check_command_error(response_json_or_none(resp), "Failed to ping lock")
        except UnknownError as ex:
            if ex.status_code == HTTPStatus.GATEWAY_TIMEOUT:
                return False
            raise
        return True

    def refresh_access_codes(self) -> None:
        """Fetches access codes for this lock.

        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        self.access_codes = {}
        for code in self.get_access_codes():
            assert code.access_code_id is not None
            self.access_codes[code.access_code_id] = code

    def _get_unlock_notifications(self) -> dict[str, Notification]:
        assert self._auth is not None
        notifications: dict[str, Notification] = {}
        user_id_prefix_re = re.compile(rf"^{re.escape(self._auth.user_id)}_")
        for notification in self._get_notifications():
            if notification.notification_type == ON_UNLOCK_ACTION and (
                user_id_prefix_re.match(notification.notification_id)
            ):
                item_id = user_id_prefix_re.sub("", notification.notification_id)
                notifications[item_id] = notification
        return notifications

    def get_access_codes(self) -> list[AccessCode]:
        """Fetches the access codes for this lock.

        :rtype list[pyschlage.code.AccessCode]:
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        """
        if not self._auth:
            raise NotAuthenticatedError

        # You can set an access code to send a notification to the app when
        # it is used. For this, a Notification must also exist, with the ID
        # "{user_id}_{access_code_id}". If notifications are disabled for the
        # access code, the |active| attribute of the Notification is False.
        # Sometimes, when notifications are disabled, there is no
        # Notification.
        notifications = self._get_unlock_notifications()
        resp = send(
            self._auth,
            request.get_access_codes(
                self.device_id,
                limit=access_code_limit(self.device_type, self.max_user_codes),
            ),
        )
        access_codes = []
        for code_json in resp.json():
            access_code = AccessCode.from_json(
                self._auth,
                code_json,
                device=self,
                notification=notifications.get(code_json["accesscodeId"]),
            )
            access_codes.append(access_code)
        return access_codes

    @property
    def supports_credentials(self) -> bool:
        """Whether this lock supports key fob credentials.

        Only Selene-family locks support key fob credentials.
        """
        return supports_credentials(self.device_type)

    def refresh_credentials(self) -> None:
        """Fetches key fob credentials for this lock.

        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        self.credentials = {}
        for cred in self.get_credentials():
            if cred.credential_id:
                self.credentials[cred.credential_id] = cred

    def get_credentials(self) -> list[Credential]:
        """Fetches the key fob credentials for this lock.

        :rtype: list[pyschlage.credential.Credential]
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError

        notifications = self._get_unlock_notifications()
        resp = send(
            self._auth,
            request.get_credentials(self.device_id, limit=DEFAULT_CREDENTIAL_LIMIT),
        )
        credentials = []
        for cred_json in resp.json():
            cred_id = extract_credential_id(cred_json)
            credential = Credential.from_json(
                self._auth,
                cred_json,
                device=self,
                notification=notifications.get(cred_id),
            )
            credentials.append(credential)
        return credentials

    def delete_all_credentials(self) -> None:
        """Deletes all key fob credentials from this lock.

        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        resp = self.send_command(DELETE_ALL_FOBS, {"fobId": ""})
        check_command_error(
            response_json_or_none(resp), "Failed to delete all credentials"
        )
        if self.credentials is not None:
            self.credentials.clear()

    def find_credential(self, credential_id: str) -> Credential | None:
        """Finds a cached credential by ID, ignoring case and hyphens.

        Requires :attr:`credentials` to have been populated (e.g. via
        :meth:`refresh_credentials`).

        :param credential_id: The credential / fob ID to look up.
        :type credential_id: str
        :rtype: pyschlage.credential.Credential | None
        """
        if self.credentials is None:
            return None
        return find_credential_by_id(credential_id, self.credentials.values())

    def credential_for_log(self, log: LockLog) -> Credential | None:
        """Finds the cached credential that caused a :class:`~pyschlage.log.LockLog`.

        Matches ``log.fob_id`` (falling back to ``log.access_code_id`` on key
        fob events) case-insensitively with hyphens stripped. Requires
        :attr:`credentials` to have been populated (e.g. via
        :meth:`refresh_credentials`).

        :param log: The log entry to attribute.
        :type log: pyschlage.log.LockLog
        :rtype: pyschlage.credential.Credential | None
        """
        if self.credentials is None:
            return None
        return match_credential_for_log(log, self.credentials.values())

    def _get_notifications(self) -> Iterable[Notification]:
        if not self._auth:
            raise NotAuthenticatedError  # pragma: no cover
        resp = send(self._auth, request.get_notifications(self.device_id))
        for notification_json in resp.json():
            notification = Notification.from_json(self._auth, notification_json)
            notification.device_type = self.device_type
            yield notification

    def add_access_code(self, code: AccessCode):
        """Adds an access code to the lock.

        :param code: The access code to add.
        :type code: pyschlage.code.AccessCode
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        code._auth = self._auth
        code._device = self
        code.save()

    def delete_all_access_codes(self) -> None:
        """Deletes all access codes from this lock.

        Only supported on WiFi locks. Non-WiFi (bridged Sense) locks do not
        support the ``deleteallaccesscodes`` remote command.

        :raise ValueError: When called on a non-WiFi lock.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._is_wifi_lock():
            raise ValueError(
                "Deleting all access codes is only supported on WiFi locks."
            )
        if not self._auth:
            raise NotAuthenticatedError
        resp = send(self._auth, request.delete_all_access_codes(self.device_id))
        check_command_error(
            response_json_or_none(resp), "Failed to delete all access codes"
        )
        if self.access_codes is not None:
            self.access_codes.clear()

    def set_name(self, name: str) -> None:
        """Renames the lock.

        :param name: The new non-blank name for the lock.
        :type name: str
        :raise ValueError: When ``name`` is empty or whitespace-only.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        normalized = validate_lock_name(name)
        if not self._auth:
            raise NotAuthenticatedError
        resp = send(self._auth, request.put_lock_name(self.device_id, normalized))
        body = response_json_or_none(resp)
        if is_full_lock_json(body):
            self._update_with(body)
        else:
            self.name = normalized

    def set_beeper(self, enabled: bool):
        """Sets the beeper_enabled setting.

        :param enabled: Whether the keypress beep should be enabled.
        :type enabled: bool
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        self._put_attributes({"beeperEnabled": 1 if enabled else 0})

    def set_lock_and_leave(self, enabled: bool):
        """Sets the lock_and_leave setting.

        :param enabled: Whether lock-and-leave should be enabled.
        :type enabled: bool
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        self._put_attributes({"lockAndLeaveEnabled": 1 if enabled else 0})

    def auto_lock_times(self) -> tuple[int, ...]:
        """Returns the auto-lock delays that this lock supports, in seconds.

        :meth:`set_auto_lock_time` accepts these delays. A delay of `0`
        turns off the auto-lock feature.

        :rtype: tuple[int, ...]
        """
        return auto_lock_times_for(self.device_type)

    def set_auto_lock_time(self, auto_lock_time: int):
        """Sets the auto_lock_time setting. Setting it to `0` turns off the
        auto-lock feature.

        :param auto_lock_time: Number of seconds without activity before the
            lock locks itself. Must be one of :meth:`auto_lock_times`.
        :type auto_lock_time: int
        :raise ValueError: When auto_lock_time is not supported by this lock.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        valid_times = self.auto_lock_times()
        if auto_lock_time not in valid_times:
            raise ValueError(f"auto_lock_time must be one of: {valid_times}")
        self._put_attributes({"autoLockTime": auto_lock_time})

    def set_alarm_mode(
        self,
        mode: AlarmMode,
        sensitivity: int | None = None,
        buzzer_enabled: bool | None = None,
    ) -> None:
        """Sets the built-in alarm mode, sensitivity, and activity buzzer.

        Sends ``PUT devices/{deviceId}`` with ``alarmSelection``,
        ``alarmSensitivity``, and (on non-Sense locks)
        ``actAlarmBuzzerEnabled``. For Selene locks, enable the forced-entry
        alarm with ``mode=AlarmMode.FORCED_ENTRY`` (defaults to sensitivity
        ``3`` and buzzer off) and disable it with ``mode=AlarmMode.DISABLED``.

        :param mode: The alarm mode to set. Cannot be ``AlarmMode.UNKNOWN``.
        :type mode: pyschlage.device.AlarmMode
        :param sensitivity: Sensitivity level from ``1`` (highest) to ``5``
            (lowest). Defaults to ``3`` for armed modes and sends ``-1`` when
            ``mode`` is ``AlarmMode.DISABLED``.
        :type sensitivity: int | None
        :param buzzer_enabled: Whether the lock beeps when the activity alarm
            triggers. Only valid as ``True`` with ``AlarmMode.LOCK_UNLOCK`` on
            non-Sense locks; must be ``None`` on Schlage Sense (``be479``)
            locks.
        :type buzzer_enabled: bool | None
        :raise TypeError: When ``mode`` is not an :class:`AlarmMode` or
            ``buzzer_enabled`` is not a ``bool`` or ``None``.
        :raise ValueError: When ``mode`` is ``AlarmMode.UNKNOWN``,
            ``sensitivity`` is out of range, or ``buzzer_enabled`` is invalid
            for this lock or mode.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        attrs = alarm_mode_attributes(
            mode,
            sensitivity=sensitivity,
            buzzer_enabled=buzzer_enabled,
            device_type=self.device_type,
        )
        self._put_attributes(attrs)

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

    def set_schedules(self, schedules: Sequence[LockSchedule]) -> None:
        """Sets the scheduled-locking configuration for this lock.

        Replaces all scheduled-locking slots on the lock, always sending 2
        slots with ``maxSchedules: 2`` as the Schlage mobile app does. Passing
        an empty sequence disables scheduled locking by sending disabled
        placeholder slots. Enabled schedules are placed before disabled
        schedules so that slot 1 is enabled whenever any schedule is enabled.
        Note that the Schlage mobile app always clears disabled slots to no
        days (``"00"``); sending a disabled schedule with days set is
        unverified against lock firmware.

        :param schedules: The schedules to configure, at most 2 (or
            :attr:`max_schedules` if smaller).
        :type schedules: Sequence[pyschlage.lock.LockSchedule]
        :raise TypeError: When ``schedules`` is a string/bytes or an item is
            not a :class:`LockSchedule` or has invalid field types.
        :raise ValueError: When too many schedules are given, a schedule has
            invalid fields, or two enabled schedules have the same time and
            days.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        schedule_lock = schedule_lock_to_json(
            schedules, max_schedules=self.max_schedules
        )
        self._put_attributes({"scheduleLock": schedule_lock})

    def set_dual_door_config(
        self,
        *,
        unlock_together: bool,
        lock_together: bool,
        deadlock_together: bool,
    ) -> None:
        """Sets the dual-door linked-lock synchronization options.

        Supported on Selene-family locks (Selene Secure always; Selene Entrance
        when :attr:`dual_door` ``.paired`` is True). Sends
        ``PUT devices/{deviceId}`` with
        ``{"attributes": {"dualDoorComm": {"config": <bitmask>}}}`` and
        updates this lock from the response.

        :param unlock_together: Unlock the linked lock when this lock unlocks.
        :type unlock_together: bool
        :param lock_together: Lock the linked lock when this lock locks.
        :type lock_together: bool
        :param deadlock_together: Deadlock the linked lock when this lock
            deadlocks.
        :type deadlock_together: bool
        :raise TypeError: When any flag is not a ``bool``.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        bitmask = dual_door_config_to_bitmask(
            unlock_together=unlock_together,
            lock_together=lock_together,
            deadlock_together=deadlock_together,
        )
        self._put_attributes({"dualDoorComm": {"config": bitmask}})

    def invitations(self) -> list[Invitation]:
        """Fetches pending and accepted sharing invitations for this lock.

        Calls ``GET invitations/`` and filters client-side by :attr:`device_id`,
        matching the Schlage mobile app.

        :rtype: list[pyschlage.invitation.Invitation]
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        resp = send(self._auth, request.get_invitations())
        return [
            inv
            for inv_json in resp.json()
            if (inv := Invitation.from_json(self._auth, inv_json)).device_id
            == self.device_id
        ]

    def invite_user(self, name: str, access_level: str = "guest") -> Invitation:
        """Creates a sharing invitation for this lock.

        :param name: Display name for the invitee (non-blank).
        :type name: str
        :param access_level: Access level to grant (``"admin"`` or ``"guest"``,
            case-insensitive). Defaults to ``"guest"``.
        :type access_level: str
        :rtype: pyschlage.invitation.Invitation
        :raise ValueError: When ``name`` is blank or ``access_level`` is not
            ``"admin"`` or ``"guest"``.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        body = invitation_to_json(
            name=name, device_id=self.device_id, access_level=access_level
        )
        resp = send(self._auth, request.create_invitation(body))
        return Invitation.from_json(self._auth, resp.json())

    def update_user_role(
        self,
        user_id: str,
        role: str,
        *,
        name: str | None = None,
        email: str | None = None,
    ) -> User:
        """Updates a user's role on this lock.

        The cloud ``PUT`` body carries ``friendlyName`` and ``email`` alongside
        ``role``. If the user is not present in :attr:`users` and ``name`` /
        ``email`` are omitted, empty strings are sent, which may overwrite
        stored user metadata on the server. Refresh the lock first or pass
        ``name`` and ``email`` explicitly.

        :param user_id: Unique identifier of the user to update.
        :type user_id: str
        :param role: New role for the user (``"admin"`` or ``"guest"``,
            case-insensitive). ``"owner"`` is not permitted.
        :type role: str
        :param name: Optional friendly name to send in the request body. When
            omitted, falls back to the cached user's name in :attr:`users`.
        :type name: str | None
        :param email: Optional email to send in the request body. When omitted,
            falls back to the cached user's email in :attr:`users`.
        :type email: str | None
        :rtype: pyschlage.user.User
        :raise ValueError: When ``user_id`` is blank, ``role`` is not
            ``"admin"`` or ``"guest"``, or the cached target user is the lock
            owner.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        normalized_user_id = user_id.strip()
        existing = self.users.get(normalized_user_id)
        if existing is not None and (existing.role or "").strip().lower() == "owner":
            raise ValueError("Cannot update the role of the lock owner.")
        resolved_name = (
            name if name is not None else (existing.name if existing else None)
        )
        resolved_email = (
            email if email is not None else (existing.email if existing else "")
        )
        body = lock_user_to_json(
            user_id=normalized_user_id,
            role=role,
            name=resolved_name,
            email=resolved_email,
        )
        resp = send(
            self._auth,
            request.update_lock_user(self.device_id, normalized_user_id, body),
        )
        try:
            resp_json = resp.json()
        except ValueError:
            resp_json = None
        updated = User.from_json(resp_json if isinstance(resp_json, dict) else body)
        key = updated.user_id or normalized_user_id
        self.users[key] = updated
        return updated

    def remove_user(self, user_id: str) -> None:
        """Removes a user's access from this lock.

        :param user_id: Unique identifier of the user to remove.
        :type user_id: str
        :raise ValueError: When ``user_id`` is blank or the cached target user
            is the lock owner.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        normalized_id = user_id.strip()
        existing = self.users.get(normalized_id)
        if existing is not None and (existing.role or "").strip().lower() == "owner":
            raise ValueError("Cannot remove the lock owner.")
        send(self._auth, request.remove_lock_user(self.device_id, normalized_id))
        self.users.pop(normalized_id, None)
