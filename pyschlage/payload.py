"""Shapes of the JSON the Schlage WiFi cloud service returns.

These types describe the responses of the service as the library reads them.
With them, mypy checks the key names and value types that the parsing code
uses. They document an API that we reverse engineered. They do not validate
it. The service can send different data. Each ``from_json()`` does a ``cast``,
and that is where we accept this risk.

A key is required here only if the parsing code reads it directly, with no
check. All keys that the code reads with :meth:`dict.get` or after an ``in``
check are :data:`~typing.NotRequired`.

:meta private:
"""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict


class UserJson(TypedDict, total=False):
    """A user, as returned by ``GET /users``, nested in a lock, or returned by
    ``PUT /devices/{id}/users/{userId}``.

    :meta private:
    """

    email: str
    identityId: str
    userId: str
    friendlyName: str | None
    name: str | None
    role: str | None
    accessRole: str | None


class InvitationJson(TypedDict, total=False):
    """An invitation, as returned by ``GET /invitations/`` or ``POST /invitations/``.

    :meta private:
    """

    name: str
    inviteId: str
    token: str
    deviceId: str
    accessLevel: str
    state: str
    expiresAt: str
    created: str
    lastUpdated: str


class LockStateMetadataJson(TypedDict):
    """The ``lockStateMetadata`` attribute of a lock.

    :meta private:
    """

    actionType: str
    UUID: str | None
    name: str | None


class ScheduleParamJson(TypedDict, total=False):
    """A scheduled-locking entry in ``attributes.scheduleParams``.

    :meta private:
    """

    scheduleNum: int
    startHour: int
    startMinute: int
    daysOfWeek: str
    disabled: int


class DualDoorCommJson(TypedDict, total=False):
    """The ``attributes.dualDoorComm`` map of a Selene lock.

    :meta private:
    """

    pairingStatus: bool | int
    linkedDevMacAddr: str | None
    config: int


class RelatedDeviceJson(TypedDict, total=False):
    """A related device entry in ``relatedDevices`` (Sense <-> Bridge).

    :meta private:
    """

    deviceId: str
    devicetypeId: str
    name: str
    physicalId: str
    role: str | None


class LockAttributesJson(TypedDict, total=False):
    """The ``attributes`` map of a lock.

    The service reports different keys for each model and each connection
    state, so no key is required.

    :meta private:
    """

    lockState: int
    lockStateMetadata: dict[str, Any]
    lastTalkedTime: str | list[str] | None
    batteryLevel: int
    beeperEnabled: int
    lockAndLeaveEnabled: int
    autoLockTime: int
    mainFirmwareVersion: str
    bleFirmwareVersion: str
    wifiFirmwareVersion: str
    keypadFirmwareVersion: str
    macAddress: str
    deviceUid: str
    serialNumber: str
    manufacturerName: str
    accessCodeLength: int
    maxUserCodes: int
    batteryLowState: int
    doorState: int
    dualDoorComm: DualDoorCommJson | None
    alarmSelection: int
    alarmSensitivity: int
    actAlarmBuzzerEnabled: int
    opMode: int
    maxSchedule: str | int | None
    scheduleParams: list[ScheduleParamJson] | None
    supportedFeatures: dict[str, Any] | None
    diagnostics: dict[str, Any] | None
    timezone: int | float | None
    SAT: str


class LockJson(TypedDict):
    """A lock, as returned by ``GET /devices``.

    :meta private:
    """

    deviceId: str
    name: str
    devicetypeId: str
    attributes: LockAttributesJson
    modelName: NotRequired[str]
    connected: NotRequired[bool]
    users: NotRequired[list[dict[str, Any]]]
    relatedDevices: NotRequired[list[Any]]
    role: NotRequired[str | None]
    CAT: NotRequired[str]
    SAT: NotRequired[str]


class BridgeAttributesJson(TypedDict, total=False):
    """The ``attributes`` map of a Sense WiFi Bridge (``br400``).

    :meta private:
    """

    mainFirmwareVersion: str
    bleFirmwareVersion: str
    manufacturerName: str


class BridgeJson(TypedDict, total=False):
    """A Sense WiFi Bridge, as returned by ``GET /devices?devicetypeId=br400``
    or ``GET /devices/{id}``.

    :meta private:
    """

    deviceId: str
    devicetypeId: str
    name: str
    modelName: str
    physicalId: str
    serialNumber: str
    role: str | None
    created: str
    lastUpdated: str
    users: list[dict[str, Any]]
    relatedDevices: list[Any]
    attributes: BridgeAttributesJson | None


class RecurringScheduleJson(TypedDict, total=False):
    """A recurring schedule of an access code.

    The service sends an empty map for an access code with no schedule, so
    none of these are required.

    :meta private:
    """

    daysOfWeek: str
    startHour: int
    startMinute: int
    endHour: int
    endMinute: int


class AccessCodeJson(TypedDict):
    """An access code, as returned by ``GET /devices/{id}/storage/accesscode``.

    :meta private:
    """

    accesscodeId: str
    friendlyName: str
    accessCode: int
    activationSecs: int
    expirationSecs: int
    schedule1: RecurringScheduleJson | None
    schedule2: NotRequired[RecurringScheduleJson | None]
    accessCodeLength: NotRequired[int]
    accessCodeSource: NotRequired[int | None]
    disabled: NotRequired[int | None]


class CredentialJson(TypedDict, total=False):
    """A credential (key fob), as returned by ``GET /devices/{id}/storage/fob/``.

    :meta private:
    """

    fobId: str
    accesscodeId: str
    friendlyName: str
    credential: str | int | None
    credentialLength: int | None
    credType: int | None
    disabled: int | bool | None
    activationSecs: int | None
    expirationSecs: int | None
    schedule1: RecurringScheduleJson | None
    schedule2: RecurringScheduleJson | None


class LogMessageJson(TypedDict):
    """The ``message`` object of a log entry.

    :meta private:
    """

    eventCode: int
    accessorUuid: str
    keypadUuid: str
    action: NotRequired[int | None]
    fobId: NotRequired[str | None]
    linkedDeviceSn: NotRequired[str | None]


class LogJson(TypedDict):
    """A log entry, as returned by ``GET /devices/{id}/logs``.

    When the history of the lock was cleared, ``message`` is only the string
    ``"RESET_LOGS"``, not an object.

    :meta private:
    """

    createdAt: str
    message: NotRequired[dict[str, Any] | str]


class NotificationJson(TypedDict):
    """A notification, as returned by ``GET /notifications``.

    :meta private:
    """

    notificationId: str
    userId: str
    deviceId: str
    notificationDefinitionId: str
    active: bool
    createdAt: str
    updatedAt: str
    filterValue: NotRequired[str | None]
    subType: NotRequired[str | None]
    elapsedTimeMinutes: NotRequired[int | None]
