"""Objects and functions for Schlage WiFi lock credentials (key fobs)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from http import HTTPStatus
from typing import Any, Protocol, TypedDict, TypeVar, cast

from . import payload
from .auth import Auth
from .code import (
    _MAX_TIME,
    _MIN_TIME,
    MultiRecurringSchedule,
    RecurringSchedule,
    TemporarySchedule,
)
from .common import Mutable
from .device import Device, check_command_error, response_json_or_none
from .exceptions import NotAuthenticatedError, UnknownError
from .log import LockLog
from .notification import ON_UNLOCK_ACTION, Notification, id_for_access_code
from .request import DELETE_FOB, UPDATE_FOB

DEFAULT_CREDENTIAL_LIMIT = 250
"""Maximum number of key fob credentials requested from the cloud service."""

_KEY_FOB_LOG_EVENTS = frozenset({66, 67, 74, 75, 78, 79, 80})


class CredentialType(IntEnum):
    """The type of a lock credential."""

    KEY_FOB = 0
    """A physical key fob or NFC credential."""

    ACCESS_CODE = 1
    """An access code credential."""


def normalize_credential_id(credential_id: str) -> str:
    """Normalizes a credential/fob ID for case- and hyphen-insensitive matching.

    :meta private:
    """
    return credential_id.replace("-", "").lower()


class _HasCredentialId(Protocol):
    @property
    def credential_id(self) -> str | None: ...  # pragma: no cover


_C = TypeVar("_C", bound=_HasCredentialId)


def find_credential_by_id(
    credential_id: str | None, credentials: Iterable[_C] | None
) -> _C | None:
    """Finds a credential by ID, matching case-insensitively without hyphens.

    :meta private:
    """
    if not credential_id or not credentials:
        return None
    target = normalize_credential_id(credential_id)
    for cred in credentials:
        if cred.credential_id and normalize_credential_id(cred.credential_id) == target:
            return cred
    return None


def match_credential_for_log(
    log: LockLog, credentials: Iterable[_C] | None
) -> _C | None:
    """Finds the credential associated with a :class:`~pyschlage.log.LockLog`.

    Matches ``log.fob_id`` (falling back to ``log.access_code_id`` on key-fob
    log events when ``fob_id`` is absent) case-insensitively with hyphens
    stripped.

    :meta private:
    """
    candidate = log.fob_id
    if not candidate and log.event_code in _KEY_FOB_LOG_EVENTS:
        candidate = log.access_code_id
    return find_credential_by_id(candidate, credentials)


def extract_credential_id(json: Mapping[str, Any]) -> str:
    """Extracts a non-empty string credential ID from ``fobId`` or ``accesscodeId``.

    :meta private:
    """
    for key in ("fobId", "accesscodeId"):
        val = json.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def _parse_credential_type(raw: Any) -> CredentialType | int:
    """Parses a wire ``credType`` value without failing on unknown ints."""
    if type(raw) is int:
        if raw < 0:
            return CredentialType.KEY_FOB
        try:
            return CredentialType(raw)
        except ValueError:
            return raw
    return CredentialType.KEY_FOB


def _recurring_schedule_to_fob_json(sched: RecurringSchedule) -> dict[str, Any]:
    """Serializes a RecurringSchedule with 2-char uppercase hex ``daysOfWeek``."""
    data = sched.to_json()
    data["daysOfWeek"] = sched.days_of_week.to_str().zfill(2)
    return data


def _safe_recurring_schedule(raw: Any) -> RecurringSchedule | None:
    """Parses a RecurringSchedule, returning None on malformed data."""
    if not isinstance(raw, Mapping):
        return None
    try:
        return RecurringSchedule.from_json(cast(payload.RecurringScheduleJson, raw))
    except (KeyError, ValueError, TypeError):
        return None


def _credential_schedule_from_json(
    json: Mapping[str, Any],
) -> MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None:
    """Parses schedule fields from a credential JSON object."""
    raw_act = json.get("activationSecs")
    raw_exp = json.get("expirationSecs")
    if (raw_act is not None and type(raw_act) is not int) or (
        raw_exp is not None and type(raw_exp) is not int
    ):
        return None
    act = _MIN_TIME if raw_act is None else raw_act
    exp = _MAX_TIME if raw_exp is None else raw_exp
    if act not in (_MIN_TIME, _MAX_TIME) or exp not in (_MIN_TIME, _MAX_TIME):
        try:
            return TemporarySchedule.from_json(
                {"activationSecs": act, "expirationSecs": exp}
            )
        except (ValueError, TypeError, OverflowError):
            return None
    sched1 = _safe_recurring_schedule(json.get("schedule1"))
    sched2 = _safe_recurring_schedule(json.get("schedule2"))
    if sched2 is not None:
        return MultiRecurringSchedule(
            sched1 if sched1 is not None else RecurringSchedule(),
            sched2,
        )
    return sched1


def credential_to_json(
    *,
    credential_id: str,
    name: str,
    credential: str,
    credential_length: int | None,
    credential_type: CredentialType | int | None,
    schedule: MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None,
    notify_on_use: bool,
    disabled: bool,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Returns the ``updatefob`` ``data`` payload for a credential.

    All credential JSON for the cloud service is made here. Thus, the sync
    and async models use the same mapping, and there is no second copy.

    :meta private:
    """
    cred_len = -1 if credential_length is None else credential_length
    cred_type = (
        int(CredentialType.KEY_FOB) if credential_type is None else int(credential_type)
    )
    notification_id = (
        id_for_access_code(user_id, credential_id) if user_id and credential_id else ""
    )
    json: dict[str, Any] = {
        "fobId": credential_id,
        "friendlyName": name,
        "disabled": int(disabled),
        "credential": credential,
        "credentialLength": cred_len,
        "credType": cred_type,
        "notificationEnabled": bool(notify_on_use),
        "notificationId": notification_id,
        "activationSecs": _MIN_TIME,
        "expirationSecs": _MAX_TIME,
        "schedule1": _recurring_schedule_to_fob_json(RecurringSchedule()),
        "schedule2": None,
    }
    if isinstance(schedule, MultiRecurringSchedule):
        if schedule.schedule1 is not None:
            json["schedule1"] = _recurring_schedule_to_fob_json(schedule.schedule1)
        if schedule.schedule2 is not None:
            json["schedule2"] = _recurring_schedule_to_fob_json(schedule.schedule2)
    elif isinstance(schedule, RecurringSchedule):
        json["schedule1"] = _recurring_schedule_to_fob_json(schedule)
    elif schedule is not None:
        json.update(schedule.to_json())
    return json


class CredentialFields(TypedDict):
    """The fields of a credential, read from its JSON representation.

    The type checker checks ``**fields`` when it is given to a model
    constructor. Thus, a model that uses :func:`credential_fields` must
    accept these fields with these types, and no others.

    :meta private:
    """

    credential_id: str
    name: str
    credential: str
    credential_length: int | None
    credential_type: CredentialType | int
    disabled: bool
    schedule: MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None
    notify_on_use: bool
    device_id: str


def credential_fields(
    json: payload.CredentialJson,
    *,
    device_id: str,
    notify_on_use: bool,
) -> CredentialFields:
    """Maps the JSON representation of a credential to the field names of
    :class:`Credential`.

    All credential JSON from the cloud service is read here. Thus, the sync
    and async models use the same mapping, and there is no second copy.

    :meta private:
    """
    raw_name = json.get("friendlyName")
    name = raw_name if isinstance(raw_name, str) else ""
    raw_credential = json.get("credential")
    credential_str = "" if raw_credential is None else str(raw_credential)
    raw_length = json.get("credentialLength")
    credential_length = (
        raw_length if type(raw_length) is int and raw_length >= 0 else None
    )
    raw_disabled = json.get("disabled")
    disabled = raw_disabled is True or (type(raw_disabled) is int and raw_disabled == 1)
    return {
        "credential_id": extract_credential_id(json),
        "name": name,
        "credential": credential_str,
        "credential_length": credential_length,
        "credential_type": _parse_credential_type(json.get("credType")),
        "disabled": disabled,
        "schedule": _credential_schedule_from_json(json),
        "notify_on_use": notify_on_use,
        "device_id": device_id,
    }


@dataclass
class Credential(Mutable):
    """A key fob or NFC credential for a lock.

    Adding new credentials over the cloud service is not supported by Schlage
    (enrollment requires Bluetooth LE). Existing credentials returned by
    :meth:`~pyschlage.lock.Lock.get_credentials` can be updated with
    :meth:`save` or removed with :meth:`delete`.
    """

    name: str = ""
    """User-specified name for the credential."""

    credential: str = ""
    """The wire credential value."""

    credential_length: int | None = None
    """The length of the credential, or None if not reported.

    Negative wire sentinels such as ``-1`` are mapped to ``None``.
    """

    credential_type: CredentialType | int | None = CredentialType.KEY_FOB
    """The type of credential (e.g. :attr:`CredentialType.KEY_FOB`).

    Unknown positive wire values are preserved as plain ``int`` values.
    """

    schedule: MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None = (
        None
    )
    """Optional schedule for when the credential is enabled."""

    notify_on_use: bool = False
    """Whether to notify the user's phone app when the credential is used."""

    disabled: bool = False
    """Whether the credential is disabled."""

    credential_id: str | None = field(default=None, repr=False)
    """Unique identifier for the credential (``fobId``)."""

    device_id: str | None = field(default=None, repr=False)
    """Unique identifier for the device that has the credential."""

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
    ) -> Credential:
        """Creates a Credential from a JSON dict.

        :meta private:
        """
        return cls(
            _auth=auth,
            _json=json,
            _device=device,
            _notification=notification,
            **credential_fields(
                cast(payload.CredentialJson, json),
                device_id=device.device_id,
                notify_on_use=notification is not None and notification.active,
            ),
        )

    def to_json(self) -> dict[str, Any]:
        """Returns a JSON dict with this Credential's mutable properties.

        :meta private:
        """
        return credential_to_json(
            credential_id=self.credential_id or "",
            name=self.name,
            credential=self.credential,
            credential_length=self.credential_length,
            credential_type=self.credential_type,
            schedule=self.schedule,
            notify_on_use=self.notify_on_use,
            disabled=self.disabled,
            user_id=self._auth.user_id if self._auth is not None else None,
        )

    def save(self) -> None:
        """Saves changes to an existing credential.

        Adding new credentials over the cloud API is not supported; this
        credential must already have a :attr:`credential_id`.

        :raise ValueError: When :attr:`credential_id` is not set.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth or self._device is None:
            raise NotAuthenticatedError
        if not self.credential_id:
            raise ValueError(
                "Adding new credentials over the cloud API is not supported; "
                "credential_id must be set."
            )

        old_credential_id = self.credential_id
        resp = self._device.send_command(UPDATE_FOB, self.to_json())
        resp_json = response_json_or_none(resp)
        check_command_error(resp_json, "Failed to save credential")
        if isinstance(resp_json, dict):
            resp_fob_id = resp_json.get("fobId")
            if isinstance(resp_fob_id, str) and resp_fob_id:
                self.credential_id = resp_fob_id

        self.device_id = self._device.device_id
        device_credentials = getattr(self._device, "credentials", None)
        if isinstance(device_credentials, dict):
            if old_credential_id != self.credential_id:
                device_credentials.pop(old_credential_id, None)
            device_credentials[self.credential_id] = self

        if self._notification is None:
            self._notification = Notification(
                _auth=self._auth,
                notification_id=id_for_access_code(
                    self._auth.user_id, self.credential_id
                ),
                user_id=self._auth.user_id,
                device_id=self.device_id,
                device_type=self._device.device_type,
                notification_type=ON_UNLOCK_ACTION,
            )
        self._notification.filter_value = self.name
        self._notification.active = self.notify_on_use
        self._notification.save()

    def delete(self) -> None:
        """Deletes the credential.

        :raise ValueError: When :attr:`credential_id` is not set.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if self._auth is None or self._device is None:
            raise NotAuthenticatedError
        if not self.credential_id:
            raise ValueError("Cannot delete a credential without a credential_id.")

        old_credential_id = self.credential_id
        resp = self._device.send_command(DELETE_FOB, {"fobId": old_credential_id})
        check_command_error(response_json_or_none(resp), "Failed to delete credential")
        if self._notification is not None:
            try:
                self._notification.delete()
            except UnknownError as ex:
                if ex.status_code != HTTPStatus.NOT_FOUND:
                    raise
        device_credentials = getattr(self._device, "credentials", None)
        if isinstance(device_credentials, dict):
            device_credentials.pop(old_credential_id, None)
        self._auth = None
        self._json = {}
        self._device = None
        self._notification = None
        self.credential_id = None
        self.disabled = True
