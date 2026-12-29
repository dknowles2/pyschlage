"""Notifications for Schlage WiFi devices."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
import math
from typing import Any, TypedDict, cast

import requests

from . import payload, request
from .auth import Auth
from .common import Mutable, fromisoformat, send
from .exceptions import NotAuthenticatedError, UnknownError

ON_ACTIVITY_ALARM = "onactalarmstate"
ON_ALARM = "onalarmstate"
ON_BATTERY_LIFE_WARNING = "batterylifewarning"
ON_BATTERY_LOW = "onbatterylowstate"
ON_DEADLOCKED = "onstatedeadlocked"
ON_DOOR_CLOSED_LOCK_UNLOCKED = "ondoorclosedlockunlocked"
ON_DOOR_OPENED_LOCK_DEADLOCKED = "ondooropenedlockdeadlocked"
ON_DOOR_OPENED_LOCK_LOCKED = "ondooropenedlocklocked"
ON_LOCKED = "onstatelocked"
OFFLINE_24_HOURS = "offline24hours"
ON_UNLOCK_ACTION = "onunlockstateaction"
ON_UNLOCKED = "onstateunlocked"
UNKNOWN = "__unknown__"


class NotificationFields(TypedDict):
    """The fields of a notification, read from its JSON representation.

    The type checker checks ``**fields`` when it is given to a model
    constructor. Thus, a model that uses :func:`notification_fields` must
    accept these fields with these types, and no others.

    :meta private:
    """

    notification_id: str
    user_id: str
    device_id: str
    notification_type: str
    active: bool
    filter_value: str | None
    sub_type: str | None
    elapsed_time_minutes: int | None
    created_at: datetime
    updated_at: datetime


def _parse_elapsed_time_minutes(raw: Any) -> int | None:
    """Parses ``elapsedTimeMinutes`` as an int, rejecting bools and non-integers."""
    if type(raw) is int:
        return raw
    if type(raw) is float and math.isfinite(raw) and raw.is_integer():
        return int(raw)
    return None


def notification_fields(json: payload.NotificationJson) -> NotificationFields:
    """Maps the JSON representation of a notification to the field names of
    :class:`Notification`.

    All notification JSON from the cloud service is read here. Thus, the sync
    and async models use the same mapping, and there is no second copy.

    :meta private:
    """
    raw_sub_type = json.get("subType")
    sub_type = raw_sub_type if isinstance(raw_sub_type, str) and raw_sub_type else None
    return {
        "notification_id": json["notificationId"],
        "user_id": json["userId"],
        "device_id": json["deviceId"],
        "notification_type": json["notificationDefinitionId"],
        "active": json["active"],
        "filter_value": json.get("filterValue", None),
        "sub_type": sub_type,
        "elapsed_time_minutes": _parse_elapsed_time_minutes(
            json.get("elapsedTimeMinutes")
        ),
        "created_at": fromisoformat(json["createdAt"]),
        "updated_at": fromisoformat(json["updatedAt"]),
    }


def id_for_access_code(user_id: str, access_code_id: str | None) -> str:
    """Returns the id of the notification for an access code.

    In the cloud service, an access code has no direct link to the
    notification that is sent when the code is used. Only this id format
    connects them.

    :meta private:
    """
    return f"{user_id}_{access_code_id}"


def notification_to_json(
    *,
    notification_id: str,
    device_type: str | None,
    notification_type: str,
    active: bool,
    filter_value: str | None,
    sub_type: str | None = None,
    elapsed_time_minutes: int | None = None,
) -> dict[str, Any]:
    """Returns the JSON representation of a notification.

    All notification JSON for the cloud service is made here. Thus, the sync
    and async models use the same mapping, and there is no second copy.

    :meta private:
    """
    json: dict[str, Any] = {
        "notificationId": notification_id,
        "devicetypeId": device_type,
        "notificationDefinitionId": notification_type,
        "active": active,
    }
    if filter_value is not None:
        json["filterValue"] = filter_value
    if sub_type is not None:
        json["subType"] = sub_type
    if elapsed_time_minutes is not None:
        json["elapsedTimeMinutes"] = elapsed_time_minutes
    return json


@dataclass
class Notification(Mutable):
    """A Schlage WiFi lock notification."""

    notification_id: str = ""
    """Unique identifier for the notification."""

    user_id: str | None = None
    """Unique identifier for the user that this notification is for."""

    device_id: str | None = None
    """Unique identifier for the device that this notification is for."""

    device_type: str | None = None
    """The device type of the device that this notification is for."""

    notification_type: str = UNKNOWN
    """The type of event that sends this notification, e.g. :data:`ON_UNLOCK_ACTION`."""

    active: bool = False
    """Whether the notification is currently enabled."""

    filter_value: str | None = None
    """Optional value that limits which events send the notification."""

    sub_type: str | None = None
    """Optional notification subtype, e.g. ``"moderate"``, ``"limited"``, or ``"early"``
    for :data:`ON_BATTERY_LIFE_WARNING`.
    """

    elapsed_time_minutes: int | None = None
    """Optional delay in minutes for door-position sensor (DPS) alerts."""

    created_at: datetime | None = None
    """The UTC time at which the notification was created."""

    updated_at: datetime | None = None
    """The UTC time at which the notification was last updated."""

    _json: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_json(cls, auth: Auth, json: dict[str, Any]) -> Notification:
        """Creates a Notification from a JSON dict.

        :meta private:
        """
        return cls(
            _auth=auth,
            _json=json,
            **notification_fields(cast(payload.NotificationJson, json)),
        )

    def to_json(self) -> dict[str, Any]:
        """Returns a JSON dict with the mutable properties of this Notification."""
        return notification_to_json(
            notification_id=self.notification_id,
            device_type=self.device_type,
            notification_type=self.notification_type,
            active=self.active,
            filter_value=self.filter_value,
            sub_type=self.sub_type,
            elapsed_time_minutes=self.elapsed_time_minutes,
        )

    def _post(self) -> requests.Response:
        assert self._auth is not None
        return send(
            self._auth, request.create_notification(self.device_id, self.to_json())
        )

    def _create(self) -> requests.Response:
        assert self._auth is not None
        try:
            return self._post()
        except UnknownError as ex:
            if ex.status_code != HTTPStatus.CONFLICT or not self.notification_id:
                raise
            send(self._auth, request.delete_notification(self.notification_id))
            return self._post()

    def save(self) -> None:
        """Saves the Notification.

        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        if self.created_at:
            try:
                resp = send(
                    self._auth,
                    request.update_notification(self.notification_id, self.to_json()),
                )
            except UnknownError as ex:
                if ex.status_code != HTTPStatus.NOT_FOUND:
                    raise
                resp = self._create()
        else:
            resp = self._create()
        self._update_with(resp.json())

    def delete(self):
        """Deletes the notification."""
        if not self._auth:
            raise NotAuthenticatedError
        send(self._auth, request.delete_notification(self.notification_id))
        self._auth = None
        self._json = {}
        self.notification_id = ""
        self.active = False
