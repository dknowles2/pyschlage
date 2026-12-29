"""Objects and functions for Schlage WiFi access codes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import astuple, dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, TypedDict, cast

from . import payload
from .auth import Auth
from .common import Mutable
from .device import Device, check_command_error, response_json_or_none
from .exceptions import InvalidCodeError, NotAuthenticatedError
from .notification import ON_UNLOCK_ACTION, Notification, id_for_access_code
from .request import ADD_ACCESS_CODE, DELETE_ACCESS_CODE, UPDATE_ACCESS_CODE

_MIN_TIME = 0
_MAX_TIME = 0xFFFFFFFF
_MIN_HOUR = 0
_MIN_MINUTE = 0
_MAX_HOUR = 23
_MAX_MINUTE = 59
_ALL_DAYS = "7F"
_MIN_CODE_LENGTH = 4
_MAX_CODE_LENGTH = 8
_EPOCH = datetime(1970, 1, 1)


@dataclass
class MultiRecurringSchedule:
    """A schedule that has one or two recurring schedules."""

    schedule1: RecurringSchedule | None
    """The first recurring schedule during which the access code is enabled."""

    schedule2: RecurringSchedule | None
    """The second recurring schedule during which the access code is enabled.

    May only be set if ``schedule1`` is also set.
    """

    def __post_init__(self):
        if self.schedule1 is None and self.schedule2 is not None:
            raise ValueError("schedule1 must be set for schedule2 to be settable.")


def _validate_tzinfo(tz: tzinfo) -> None:
    if not isinstance(tz, tzinfo):
        raise TypeError(
            f"tz must be a datetime.tzinfo instance, got {type(tz).__name__}"
        )


def _validate_fold(fold: int) -> int:
    if type(fold) is not int or fold not in (0, 1):
        raise ValueError(f"fold must be 0 or 1, got {fold!r}")
    return fold


def _aware_to_lock_local(dt: datetime, tz: tzinfo) -> datetime:
    """Converts a timezone-aware datetime to a naive lock-local wall-clock datetime."""
    _validate_tzinfo(tz)
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValueError("Expected a timezone-aware datetime.")
    if dt.astimezone(UTC).astimezone(dt.tzinfo).replace(tzinfo=None) != dt.replace(
        tzinfo=None
    ):
        raise ValueError(
            f"{dt.isoformat()} does not exist in its timezone ({dt.tzinfo})."
        )
    local = dt.astimezone(tz)
    if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError(
            f"{local.replace(tzinfo=None).isoformat()} is ambiguous in timezone {tz}; "
            "the Schlage wire format cannot distinguish repeated DST times."
        )
    return local.replace(tzinfo=None)


def _lock_local_to_aware(dt: datetime, tz: tzinfo, fold: int) -> datetime:
    """Interprets a naive lock-local wall-clock datetime in the given timezone."""
    _validate_tzinfo(tz)
    aware = dt.replace(tzinfo=tz, fold=fold)
    if aware.utcoffset() is None:
        raise ValueError(f"Timezone {tz} has no UTC offset for {dt.isoformat()}.")
    round_tripped = aware.astimezone(UTC).astimezone(tz)
    if round_tripped.replace(tzinfo=None) != dt:
        raise ValueError(f"{dt.isoformat()} does not exist in timezone {tz}.")
    return round_tripped


@dataclass
class TemporarySchedule:
    """A temporary schedule for when an AccessCode is enabled.

    The Schlage API sends the start and end of a temporary schedule as the
    local clock time of the lock. The value is whole seconds since
    ``1970-01-01 00:00:00``, with no timezone or DST data. Microseconds are
    removed when the schedule is sent. Thus, :attr:`start` and :attr:`end` are
    naive :class:`~datetime.datetime` objects in the local timezone of the
    lock.

    Do not call :meth:`datetime.datetime.astimezone` or
    :meth:`datetime.datetime.timestamp` directly on :attr:`start` or
    :attr:`end`. Python reads naive datetimes in the timezone of the host
    computer. Use :meth:`from_aware` and :meth:`to_aware` with a PEP 495
    :class:`~datetime.tzinfo` (such as :class:`zoneinfo.ZoneInfo`) for the
    timezone of the lock.

    :raise ValueError: If ``start`` or ``end`` has ``tzinfo`` set.
    """

    start: datetime
    """The local clock time of the lock when the schedule starts.

    Must be a naive :class:`~datetime.datetime` (``tzinfo is None``).
    """

    end: datetime
    """The local clock time of the lock when the schedule ends.

    Must be a naive :class:`~datetime.datetime` (``tzinfo is None``).
    """

    def _validate_naive(self) -> None:
        if self.start.tzinfo is not None or self.end.tzinfo is not None:
            raise ValueError(
                "TemporarySchedule requires naive lock-local datetimes (tzinfo=None); "
                "use TemporarySchedule.from_aware() to convert timezone-aware datetimes."
            )

    def __post_init__(self) -> None:
        self._validate_naive()

    @classmethod
    def from_aware(
        cls, start: datetime, end: datetime, tz: tzinfo
    ) -> TemporarySchedule:
        """Creates a TemporarySchedule from timezone-aware datetimes.

        Converts ``start`` and ``end`` to ``tz``, the timezone of the lock,
        and keeps their local clock times.

        :param start: Timezone-aware start instant.
        :type start: datetime.datetime
        :param end: Timezone-aware end instant.
        :type end: datetime.datetime
        :param tz: A PEP 495 :class:`~datetime.tzinfo` for the lock's timezone
            (e.g. ``zoneinfo.ZoneInfo("America/New_York")``; legacy ``pytz``
            timezones are not supported).
        :type tz: datetime.tzinfo
        :rtype: TemporarySchedule
        :raise TypeError: If ``tz`` is not a :class:`~datetime.tzinfo` instance.
        :raise ValueError: If a datetime is naive, does not exist in its
            timezone (the hour skipped when DST starts), or is a local time
            that occurs two times in ``tz`` (the hour repeated when DST
            ends).
        """
        return cls(
            start=_aware_to_lock_local(start, tz),
            end=_aware_to_lock_local(end, tz),
        )

    def to_aware(
        self, tz: tzinfo, *, fold: int | tuple[int, int] = 0
    ) -> tuple[datetime, datetime]:
        """Returns ``(start, end)`` as timezone-aware datetimes in ``tz``.

        A time that occurs only once always gets ``fold=0``.

        :param tz: A PEP 495 :class:`~datetime.tzinfo` for the lock's timezone
            (e.g. ``zoneinfo.ZoneInfo("America/New_York")``; legacy ``pytz``
            timezones are not supported).
        :type tz: datetime.tzinfo
        :param fold: Selects which time to use when a local time occurs two
            times because DST ends (``0`` for the first, ``1`` for the
            second). Give one int for both times, or a ``(start_fold,
            end_fold)`` tuple to select each time separately.
        :type fold: int | tuple[int, int]
        :rtype: tuple[datetime.datetime, datetime.datetime]
        :raise TypeError: If ``tz`` is not a :class:`~datetime.tzinfo` instance.
        :raise ValueError: If ``start`` or ``end`` has ``tzinfo`` set, if
            ``fold`` is not valid, if ``tz`` has no UTC offset, or if a time
            does not exist in ``tz`` (the hour skipped when DST starts).
        """
        self._validate_naive()
        if isinstance(fold, tuple):
            if len(fold) != 2:
                raise ValueError(f"fold tuple must have length 2, got {len(fold)}")
            start_fold = _validate_fold(fold[0])
            end_fold = _validate_fold(fold[1])
        else:
            start_fold = end_fold = _validate_fold(fold)
        return (
            _lock_local_to_aware(self.start, tz, start_fold),
            _lock_local_to_aware(self.end, tz, end_fold),
        )

    @classmethod
    def from_json(cls, json: Mapping[str, Any]) -> TemporarySchedule:
        """Creates a TemporarySchedule from a JSON dict.

        :meta private:
        """
        return cls(
            start=_EPOCH + timedelta(seconds=json["activationSecs"]),
            end=_EPOCH + timedelta(seconds=json["expirationSecs"]),
        )

    def to_json(self) -> dict[str, int]:
        """Returns a JSON dict of this TemporarySchedule.

        :meta private:
        """
        self._validate_naive()
        return {
            "activationSecs": (self.start - _EPOCH) // timedelta(seconds=1),
            "expirationSecs": (self.end - _EPOCH) // timedelta(seconds=1),
        }


@dataclass
class DaysOfWeek:
    """Whether the code is enabled on each day of the week."""

    sun: bool = True
    mon: bool = True
    tue: bool = True
    wed: bool = True
    thu: bool = True
    fri: bool = True
    sat: bool = True

    @classmethod
    def from_str(cls, s: str) -> DaysOfWeek:
        """Creates a DaysOfWeek from a hex string.

        :meta private:
        """
        n = int(s, 16)
        return cls(*[(n & (1 << i)) != 0 for i in reversed(range(7))])

    def to_str(self) -> str:
        """Returns the string representation.

        :meta private:
        """
        n = 0
        for d in astuple(self):
            n = (n << 1) | d
        return f"{n:X}"


@dataclass
class RecurringSchedule:
    """A recurring schedule for when an AccessCode is enabled."""

    days_of_week: DaysOfWeek = field(default_factory=DaysOfWeek)
    """Days of the week when the access code is enabled."""

    start_hour: int = _MIN_HOUR
    """Hour when the access code is enabled."""

    start_minute: int = _MIN_MINUTE
    """Minute when the access code is enabled."""

    end_hour: int = _MAX_HOUR
    """Hour when the access code is disabled."""

    end_minute: int = _MAX_MINUTE
    """Minute when the access code is disabled."""

    @classmethod
    def from_json(
        cls, json: payload.RecurringScheduleJson | None
    ) -> RecurringSchedule | None:
        """Creates a RecurringSchedule from a JSON dict.

        :meta private:
        """
        if not json:
            return None
        if (
            json["daysOfWeek"] == _ALL_DAYS
            and json["startHour"] == _MIN_HOUR
            and json["startMinute"] == _MIN_MINUTE
            and json["endHour"] == _MAX_HOUR
            and json["endMinute"] == _MAX_MINUTE
        ):
            return None
        return cls(
            DaysOfWeek.from_str(json["daysOfWeek"]),
            json["startHour"],
            json["startMinute"],
            json["endHour"],
            json["endMinute"],
        )

    def to_json(self) -> dict:
        """Returns a JSON dict of this RecurringSchedule.

        :meta private:
        """
        return {
            "daysOfWeek": self.days_of_week.to_str(),
            "startHour": self.start_hour,
            "startMinute": self.start_minute,
            "endHour": self.end_hour,
            "endMinute": self.end_minute,
        }


def schedule_from_json(
    json: payload.AccessCodeJson,
) -> MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None:
    """Creates the schedule from the JSON dict of an access code.

    :meta private:
    """
    if json["activationSecs"] != _MIN_TIME or json["expirationSecs"] != _MAX_TIME:
        return TemporarySchedule.from_json(json)
    if "schedule2" in json:
        return MultiRecurringSchedule(
            RecurringSchedule.from_json(json["schedule1"]),
            RecurringSchedule.from_json(json["schedule2"]),
        )
    return RecurringSchedule.from_json(json["schedule1"])


def validate_code(code: str) -> None:
    """Checks that the lock will accept ``code``.

    This function is here, not on a model, so that all code that makes access
    code JSON uses it. This includes code that does not use
    :class:`AccessCode`.

    :param code: The access code's digits.
    :type code: str
    :raise pyschlage.exceptions.InvalidCodeError: When the code is not 4 to 8
        digits.

    :meta private:
    """
    if not _MIN_CODE_LENGTH <= len(code) <= _MAX_CODE_LENGTH:
        raise InvalidCodeError(
            f"Access code must be {_MIN_CODE_LENGTH} to {_MAX_CODE_LENGTH} "
            f"digits long, but has {len(code)} digits"
        )
    # str.isdigit() also accepts digits that are not ASCII. int() would
    # change these into a code that the user did not type.
    if not code.isascii() or not code.isdigit():
        raise InvalidCodeError("Access code must contain only the digits 0-9")


def access_code_to_json(
    *,
    name: str,
    code: str,
    schedule: MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None,
    notify_on_use: bool,
    disabled: bool,
    access_code_id: str | None = None,
) -> dict[str, Any]:
    """Returns the JSON representation of an access code.

    All access code JSON for the cloud service is made here. Thus, the sync
    and async models use the same mapping, and there is no second copy.

    :meta private:
    """
    validate_code(code)
    json: dict[str, Any] = {
        "friendlyName": name,
        "accessCode": int(code),
        "accessCodeLength": len(code),
        "notificationEnabled": int(notify_on_use),
        "disabled": int(disabled),
        "activationSecs": _MIN_TIME,
        "expirationSecs": _MAX_TIME,
        "schedule1": RecurringSchedule().to_json(),
    }
    if access_code_id:
        json["accesscodeId"] = access_code_id
    if isinstance(schedule, MultiRecurringSchedule):
        if schedule.schedule1 is not None:
            json["schedule1"] = schedule.schedule1.to_json()
        if schedule.schedule2 is not None:
            json["schedule2"] = schedule.schedule2.to_json()
    elif isinstance(schedule, RecurringSchedule):
        json["schedule1"] = schedule.to_json()
    elif schedule is not None:
        json.update(schedule.to_json())
    return json


class AccessCodeFields(TypedDict):
    """The fields of an access code, read from its JSON representation.

    The type checker checks ``**fields`` when it is given to a model
    constructor. Thus, a model that uses :func:`access_code_fields` must
    accept these fields with these types, and no others.

    :meta private:
    """

    access_code_id: str
    name: str
    code: str
    disabled: bool
    schedule: MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None
    notify_on_use: bool
    device_id: str
    source: int | None


def _parse_source(value: Any) -> int | None:
    """Parses an integer access code source from JSON.

    :meta private:
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def access_code_fields(
    json: payload.AccessCodeJson,
    *,
    device_id: str,
    notify_on_use: bool,
) -> AccessCodeFields:
    """Maps the JSON representation of an access code to the field names of
    :class:`AccessCode`.

    All access code JSON from the cloud service is read here. Thus, the sync
    and async models use the same mapping, and there is no second copy.

    :meta private:
    """
    access_code_length = json.get("accessCodeLength", 4)
    return {
        "access_code_id": json["accesscodeId"],
        "name": json["friendlyName"],
        "code": f"{json['accessCode']:0{access_code_length}}",
        "disabled": bool(json.get("disabled", None)),
        "schedule": schedule_from_json(json),
        "notify_on_use": notify_on_use,
        "device_id": device_id,
        "source": _parse_source(json.get("accessCodeSource")),
    }


@dataclass
class AccessCode(Mutable):
    """An access code for a lock."""

    name: str = ""
    """User-specified name for the access code."""

    code: str = ""
    """The access code.

    Must be a string of ``4`` to ``8`` digits. Include leading zeros. The
    library sends the length of the code to the lock with the code, so leading
    zeros change the code.
    """

    schedule: MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None = (
        None
    )
    """Optional schedule for when the code is enabled."""

    notify_on_use: bool = False
    """Whether to notify the user's phone app when the code is used."""

    disabled: bool = False
    """Whether the code is disabled."""

    device_id: str | None = field(default=None, repr=False)
    """Unique identifier for the device that has the access code."""

    access_code_id: str | None = field(default=None, repr=False)
    """Unique identifier for the access code."""

    source: int | None = None
    """Source of the access code, if reported by the lock.

    Values greater than ``1`` indicate a HomeKit access code. Read-only;
    ignored by :meth:`save`.
    """

    _device: Device | None = field(default=None, repr=False)
    _notification: Notification | None = field(default=None, repr=False)
    _json: dict[Any, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_json(
        cls,
        auth: Auth,
        json: dict[str, Any],
        device: Device,
        notification: Notification | None = None,
    ) -> AccessCode:
        """Creates an AccessCode from a JSON dict.

        :meta private:
        """
        return cls(
            _auth=auth,
            _json=json,
            _device=device,
            _notification=notification,
            **access_code_fields(
                cast(payload.AccessCodeJson, json),
                device_id=device.device_id,
                notify_on_use=notification is not None and notification.active,
            ),
        )

    def to_json(self) -> dict[str, Any]:
        """Returns a JSON dict with this AccessCode's mutable properties.

        :meta private:
        """
        return access_code_to_json(
            name=self.name,
            code=self.code,
            schedule=self.schedule,
            notify_on_use=self.notify_on_use,
            disabled=self.disabled,
            access_code_id=self.access_code_id,
        )

    def _validate_code(self) -> None:
        """Checks that the lock will accept ``code``.

        :raise pyschlage.exceptions.InvalidCodeError: When the code is not
            4 to 8 digits.

        :meta private:
        """
        validate_code(self.code)

    def save(self):
        """Saves changes to the access code.

        :raise pyschlage.exceptions.InvalidCodeError: When the code is not
            4 to 8 digits.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        assert self._device is not None
        self._validate_code()

        command = UPDATE_ACCESS_CODE if self.access_code_id else ADD_ACCESS_CODE
        resp = self._device.send_command(command, self.to_json())

        # NOTE: We do not call self._update_with() here, because the API
        # returns only the accesscodeId field.
        resp_json = response_json_or_none(resp)
        check_command_error(resp_json, "Failed to save access code")
        if isinstance(resp_json, dict) and "accesscodeId" in resp_json:
            self.access_code_id = resp_json["accesscodeId"]

        self.device_id = self._device.device_id
        if self._notification is None:
            self._notification = Notification(
                _auth=self._auth,
                notification_id=id_for_access_code(
                    self._auth.user_id, self.access_code_id
                ),
                user_id=self._auth.user_id,
                device_id=self.device_id,
                device_type=self._device.device_type,
                notification_type=ON_UNLOCK_ACTION,
            )
        self._notification.filter_value = self.name
        self._notification.active = self.notify_on_use
        self._notification.save()

    def delete(self):
        """Deletes the access code.

        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if self._auth is None:
            raise NotAuthenticatedError
        assert self._device is not None
        resp = self._device.send_command(DELETE_ACCESS_CODE, self.to_json())
        check_command_error(response_json_or_none(resp), "Failed to delete access code")
        if self._notification is not None:
            self._notification.delete()
        self._auth = None
        self._json = {}
        self._device = None
        self._notification = None
        self.access_code_id = None
        self.disabled = True
