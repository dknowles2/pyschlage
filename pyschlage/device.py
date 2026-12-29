"""Schlage devices."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any

from requests import Response

from . import request
from .common import Mutable, send
from .exceptions import NotAuthenticatedError, UnknownError


class _MissingAsUnknown(IntEnum):
    """Base class for enums that map unknown values to UNKNOWN."""

    @classmethod
    def _missing_(cls, value: object) -> _MissingAsUnknown:
        return cls["UNKNOWN"]


class AlarmMode(_MissingAsUnknown):
    """The event that starts an armed lock alarm."""

    UNKNOWN = -1
    DISABLED = 0
    LOCK_UNLOCK = 1
    TAMPER = 2
    FORCED_ENTRY = 3


class BatteryState(_MissingAsUnknown):
    """General battery level that the lock reports."""

    UNKNOWN = -1
    NORMAL = 0
    LOW = 1
    CRITICALLY_LOW = 2


class DoorState(_MissingAsUnknown):
    """State of the door, for locks with a door position sensor."""

    UNKNOWN = 0
    OPEN = 1
    CLOSED = 2
    FAULTY = 3


class OperatingMode(_MissingAsUnknown):
    """The protocol that the lock uses."""

    UNKNOWN = 0
    SCHLAGE = 1
    HOMEKIT = 2
    SIMULTANEOUS = 3


class LockState(_MissingAsUnknown):
    """State of the bolt of a lock.

    Not all locks report all values. Only newer models report the states after
    ``JAMMED``. The Bluetooth LE protocol uses the same values.
    """

    INVALID = -1
    UNLOCKED = 0
    LOCKED = 1
    JAMMED = 2
    UNKNOWN = 3
    MOTOR_JAMMED = 4
    PASSAGE_MODE = 5
    DEADLOCKED = 6


class DeviceType(str, Enum):
    """Known device types.

    The values are the ``devicetypeId`` prefixes that the API reports. The
    full ``devicetypeId`` also has a transport suffix (``ble``, ``wifi`` or
    ``wb``). Newer hardware also has a generation number, for example
    ``be489wifi2``.
    """

    BRIDGE = "br400"
    ARRIVE = "be459"
    SENSE = "be479"
    ENCODE = "be489"
    ENCODE_PLUS = "be499"
    ENCODE_LEVER = "fe789"
    SENSE_PRO = "be889"
    GAINSBOROUGH_SELENE_ENTRANCE = "gselent"
    GAINSBOROUGH_SELENE_SECURE = "gselsec"
    SCHLAGE_SELENE_ENTRANCE = "sselent"
    SCHLAGE_SELENE_SECURE = "sselsec"


WIFI_DEVICE_TYPES = (
    DeviceType.ARRIVE,
    DeviceType.ENCODE,
    DeviceType.ENCODE_PLUS,
    DeviceType.ENCODE_LEVER,
    DeviceType.SENSE_PRO,
    DeviceType.GAINSBOROUGH_SELENE_ENTRANCE,
    DeviceType.GAINSBOROUGH_SELENE_SECURE,
    DeviceType.SCHLAGE_SELENE_ENTRANCE,
    DeviceType.SCHLAGE_SELENE_SECURE,
)
"""``devicetypeId`` prefixes of devices that connect to the cloud service
directly over WiFi. Other devices connect through a bridge. Writes to them use
a different method."""

SELENE_DEVICE_TYPES = (
    DeviceType.GAINSBOROUGH_SELENE_ENTRANCE,
    DeviceType.GAINSBOROUGH_SELENE_SECURE,
    DeviceType.SCHLAGE_SELENE_ENTRANCE,
    DeviceType.SCHLAGE_SELENE_SECURE,
)
"""``devicetypeId`` prefixes of Selene-family locks, which support key fob
credentials."""


def response_json_or_none(resp: Response) -> Any:
    """Decodes JSON from a requests Response, returning None on empty/non-JSON bodies.

    :meta private:
    """
    try:
        return resp.json()
    except ValueError:
        return None


def check_command_error(resp_json: Any, default_message: str) -> None:
    """Raises ``UnknownError`` if a command response carries an ``error`` object.

    Ignores the benign ``{"statusCode": 0, "message": ""}`` sentinel as well as
    ``statusCode == 0`` when a non-null ``result`` is present.

    :meta private:
    """
    if not isinstance(resp_json, dict):
        return
    error = resp_json.get("error")
    if not isinstance(error, dict) or not error:
        return
    message = error.get("message")
    status_code = error.get("statusCode")
    has_message = isinstance(message, str) and bool(message)
    valid_status = status_code if type(status_code) is int else None
    if valid_status == 0 and (not has_message or resp_json.get("result") is not None):
        return
    raise UnknownError(
        message if has_message else default_message,
        status_code=valid_status,
    )


@dataclass(frozen=True)
class AsyncCommandResponse:
    """Response returned by an asynchronous remote command.

    Callers should check :attr:`command_id` (and :attr:`error_status_code` /
    :attr:`error_message`) to confirm that the command was accepted; the
    Schlage Home app treats an absent or empty ``command_id`` as failure.
    """

    command_id: str | None = None
    """The command identifier returned by the cloud service, if any."""

    device_id: str | None = None
    """The device identifier associated with the command, if any."""

    name: str | None = None
    """The command name returned by the cloud service, if any."""

    user_id: str | None = None
    """The user identifier associated with the command, if any."""

    error_status_code: int | None = None
    """Error status code returned in the response body, if any."""

    error_message: str | None = None
    """Error message returned in the response body, if any."""

    @classmethod
    def from_json(cls, json: Any) -> AsyncCommandResponse:
        """Creates an AsyncCommandResponse from a JSON object.

        :meta private:
        """
        if not isinstance(json, dict):
            return cls()
        raw_id = json.get("id")
        raw_device_id = json.get("deviceId")
        raw_name = json.get("name")
        raw_user_id = json.get("userId")
        raw_error = json.get("error")

        error_status_code: int | None = None
        error_message: str | None = None
        if isinstance(raw_error, dict):
            raw_status = raw_error.get("statusCode")
            if isinstance(raw_status, int) and not isinstance(raw_status, bool):
                error_status_code = raw_status
            raw_message = raw_error.get("message")
            if isinstance(raw_message, str):
                error_message = raw_message

        return cls(
            command_id=raw_id if isinstance(raw_id, str) else None,
            device_id=raw_device_id if isinstance(raw_device_id, str) else None,
            name=raw_name if isinstance(raw_name, str) else None,
            user_id=raw_user_id if isinstance(raw_user_id, str) else None,
            error_status_code=error_status_code,
            error_message=error_message,
        )


@dataclass
class Device(Mutable):
    """Base class for Schlage devices."""

    device_id: str = ""
    """Schlage-generated unique device identifier."""

    device_type: str = ""
    """The device type of the lock."""

    def send_command(self, command: str, data: dict[Any, Any]) -> Response:
        """Sends a command to the device."""
        if not self._auth:
            raise NotAuthenticatedError
        return send(self._auth, request.send_command(self.device_id, command, data))

    def send_async_command(
        self, command: str, data: dict[str, Any] | None = None
    ) -> AsyncCommandResponse:
        """Sends an asynchronous command to the device.

        Callers should check :attr:`AsyncCommandResponse.command_id` (and
        :attr:`~AsyncCommandResponse.error_status_code`) to confirm that the
        command was accepted.

        :param command: The remote command name.
        :type command: str
        :param data: Optional command payload dictionary.
        :type data: dict[str, Any] | None
        :rtype: pyschlage.device.AsyncCommandResponse
        :raise pyschlage.exceptions.NotAuthenticatedError: When the device is
            not authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        resp = send(
            self._auth,
            request.send_async_command(self.device_id, command, data),
        )
        return AsyncCommandResponse.from_json(response_json_or_none(resp))

    def get_command_status(self, command_id: str) -> dict[str, Any]:
        """Queries a remote command by ID via ``POST devices/{id}/commands/{commandId}``.

        Note: This endpoint is declared in the Schlage Home 8.2.0 app (with no
        request body) but has zero callers in the app and returns a
        ``RemoteCommand`` dict rather than a status enum. The mobile app tracks
        asynchronous command completion via MQTT/WebSocket push updates and a
        fallback ``GET devices/{id}`` refresh instead.

        :param command_id: The command identifier to query.
        :type command_id: str
        :rtype: dict[str, Any]
        :raise ValueError: When ``command_id`` is empty or whitespace-only.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the device is
            not authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        if not isinstance(command_id, str) or not command_id.strip():
            raise ValueError("command_id must be a non-empty string")
        resp = send(
            self._auth,
            request.get_command_status(self.device_id, command_id.strip()),
        )
        body = response_json_or_none(resp)
        return body if isinstance(body, dict) else {}
