"""Objects and functions for Schlage Sense WiFi Bridges (``br400``)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from typing import Any, TypedDict, cast

from . import payload, request
from .auth import Auth
from .common import fromisoformat, send
from .device import Device, DeviceType, response_json_or_none
from .exceptions import NotAuthenticatedError, UnknownError
from .firmware import (
    Firmware,
    firmware_endpoint_for,
    firmware_sni_for,
    parse_firmware_manifest,
)
from .lock import RelatedDevice, _parse_related_devices, check_command_error
from .user import User


def _optional_str(value: Any) -> str | None:
    """Returns a non-empty string, or None for empty/non-string values."""
    return value if isinstance(value, str) and value else None


def _parse_iso_datetime(value: Any) -> datetime | None:
    """Parses an ISO-8601 timestamp string resiliently, returning None on failure."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        return fromisoformat(stripped)
    except ValueError:
        return None


def validate_bridge_id(device_id: str) -> str:
    """Validates and normalizes a bridge device ID.

    :raise ValueError: When ``device_id`` is not a non-empty string.
    :meta private:
    """
    if not isinstance(device_id, str) or not device_id.strip():
        raise ValueError("bridge_device_id must be a non-empty string")
    return device_id.strip()


def validate_bridge_name(name: str) -> str:
    """Validates and normalizes a bridge display name.

    :raise ValueError: When ``name`` is not a non-empty string.
    :meta private:
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a non-empty string")
    return name.strip()


def validate_bridge_firmware_url(firmware_url: str) -> str:
    """Validates and normalizes a firmware URL for ``fwupdatebridge``.

    :raise TypeError: When ``firmware_url`` is not a string.
    :raise ValueError: When ``firmware_url`` is empty or whitespace-only.
    :meta private:
    """
    if not isinstance(firmware_url, str):
        raise TypeError("firmware_url must be a string")
    if not firmware_url.strip():
        raise ValueError("firmware_url must be a non-empty string")
    return firmware_url.strip()


def is_complete_bridge_json(body: Any) -> bool:
    """Returns whether ``body`` has the required keys for a full bridge document.

    :meta private:
    """
    return (
        isinstance(body, dict)
        and isinstance(body.get("deviceId"), str)
        and bool(body["deviceId"].strip())
        and isinstance(body.get("name"), str)
        and isinstance(body.get("attributes"), dict)
    )


def bridge_owner_user_id(
    users: Mapping[str, User] | None, fallback_user_id: str
) -> str:
    """Returns the bridge owner's user ID, falling back to the first user or caller.

    Matches Schlage Home 8.2.0 (``BridgeFirmwareUpdateUtilityRx.updateFirmware``),
    which reads a user ID from ``bridge.users``. Prefers an explicit ``"owner"``
    role when present, then the first user with a non-empty ``user_id``, then
    ``fallback_user_id``.

    :meta private:
    """
    if users:
        first_user_id: str | None = None
        for user in users.values():
            if not user.user_id:
                continue
            if first_user_id is None:
                first_user_id = user.user_id
            if (user.role or "").strip().lower() == "owner":
                return user.user_id
        if first_user_id is not None:
            return first_user_id
    return fallback_user_id


class BridgeFields(TypedDict):
    """The fields of a bridge, read from its JSON representation.

    The type checker checks ``**fields`` when it is given to a model
    constructor. Thus, a model that uses :func:`bridge_fields` must
    accept these fields with these types, and no others.

    :meta private:
    """

    device_id: str
    device_type: str
    name: str
    model_name: str
    physical_id: str | None
    serial_number: str | None
    role: str | None
    created: datetime | None
    last_updated: datetime | None
    firmware_version: str | None
    ble_firmware_version: str | None
    manufacturer_name: str | None
    users: dict[str, User]
    related_devices: list[RelatedDevice]


def bridge_fields(json: payload.BridgeJson) -> BridgeFields:
    """Maps the JSON representation of a bridge (``WebBridge``) to the field
    names of :class:`Bridge`.

    All bridge JSON from the cloud service is read here. Thus, the sync
    and async models use the same mapping, and there is no second copy.

    :meta private:
    """
    raw_device_id = json.get("deviceId")
    device_id = raw_device_id if isinstance(raw_device_id, str) else ""

    raw_device_type = json.get("devicetypeId")
    device_type = (
        raw_device_type
        if isinstance(raw_device_type, str) and raw_device_type
        else DeviceType.BRIDGE.value
    )

    raw_name = json.get("name")
    name = raw_name if isinstance(raw_name, str) else ""

    raw_model_name = json.get("modelName")
    model_name = raw_model_name if isinstance(raw_model_name, str) else ""

    raw_role = json.get("role")
    role = (
        raw_role.strip().lower()
        if isinstance(raw_role, str) and raw_role.strip()
        else None
    )

    raw_attrs = json.get("attributes")
    attrs: Mapping[str, Any] = raw_attrs if isinstance(raw_attrs, Mapping) else {}

    users: dict[str, User] = {}
    raw_users = json.get("users")
    if isinstance(raw_users, list):
        for user_json in raw_users:
            if not isinstance(user_json, dict):
                continue
            user = User.from_json(user_json)
            if user.user_id:
                users[user.user_id] = user

    related_devices = _parse_related_devices(json.get("relatedDevices"))

    return {
        "device_id": device_id,
        "device_type": device_type,
        "name": name,
        "model_name": model_name,
        "physical_id": _optional_str(json.get("physicalId")),
        "serial_number": _optional_str(json.get("serialNumber")),
        "role": role,
        "created": _parse_iso_datetime(json.get("created")),
        "last_updated": _parse_iso_datetime(json.get("lastUpdated")),
        "firmware_version": _optional_str(attrs.get("mainFirmwareVersion")),
        "ble_firmware_version": _optional_str(attrs.get("bleFirmwareVersion")),
        "manufacturer_name": _optional_str(attrs.get("manufacturerName")),
        "users": users,
        "related_devices": related_devices,
    }


@dataclass
class Bridge(Device):
    """A Schlage Sense WiFi Bridge (``br400``)."""

    device_type: str = DeviceType.BRIDGE.value
    """The device type of the bridge (typically ``"br400"``)."""

    name: str = ""
    """User-specified name of the bridge."""

    model_name: str = ""
    """The model name of the bridge."""

    physical_id: str | None = None
    """Physical identifier (typically MAC address) of the bridge."""

    serial_number: str | None = None
    """The serial number of the bridge."""

    role: str | None = None
    """The authenticated user's role for this bridge (e.g. ``"owner"``)."""

    created: datetime | None = None
    """When the bridge was registered, or None if not reported."""

    last_updated: datetime | None = None
    """When the bridge record was last updated, or None if not reported."""

    firmware_version: str | None = None
    """The main firmware version installed on the bridge, or None."""

    ble_firmware_version: str | None = None
    """The Bluetooth LE firmware version installed on the bridge, or None."""

    manufacturer_name: str | None = None
    """The manufacturer name of the bridge, or None."""

    users: dict[str, User] = field(default_factory=dict)
    """Users associated with this bridge, keyed by their ID."""

    related_devices: list[RelatedDevice] = field(default_factory=list)
    """Locks linked to this bridge (from ``relatedDevices``)."""

    _json: dict[Any, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_json(cls, auth: Auth, json: dict[str, Any]) -> Bridge:
        """Creates a Bridge from a JSON dict.

        :meta private:
        """
        return cls(
            _auth=auth,
            _json=json,
            **bridge_fields(cast(payload.BridgeJson, json)),
        )

    def _update_with_json(self, json: dict[str, Any]) -> None:
        fields = bridge_fields(cast(payload.BridgeJson, json))
        with self._mu:
            self._json = json
            for key, value in fields.items():
                setattr(self, key, value)

    def refresh(self) -> None:
        """Refreshes this bridge's state from the cloud service.

        :raise ValueError: When :attr:`device_id` is empty.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the bridge is
            not authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        device_id = validate_bridge_id(self.device_id)
        resp = send(self._auth, request.get_bridge(device_id))
        self._update_with_json(resp.json())

    def ping(self) -> bool:
        """Pings this bridge to check whether it is reachable.

        Sends the ``pingbridge`` command. Returns ``True`` on HTTP 2xx (with no
        command error) and ``False`` on HTTP 504 (Gateway Timeout); other
        errors propagate.

        :rtype: bool
        :raise ValueError: When :attr:`device_id` is empty.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the bridge is
            not authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other non-504 errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        device_id = validate_bridge_id(self.device_id)
        try:
            resp = send(self._auth, request.ping_bridge(device_id))
            check_command_error(response_json_or_none(resp), "Failed to ping bridge")
        except UnknownError as ex:
            if ex.status_code == HTTPStatus.GATEWAY_TIMEOUT:
                return False
            raise
        return True

    def set_name(self, name: str) -> None:
        """Renames this bridge via ``PUT devices/{id}``.

        :param name: The new display name for the bridge (non-blank).
        :type name: str
        :raise ValueError: When :attr:`device_id` or ``name`` is blank.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the bridge is
            not authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        device_id = validate_bridge_id(self.device_id)
        normalized_name = validate_bridge_name(name)
        resp = send(self._auth, request.put_bridge_name(device_id, normalized_name))
        body = response_json_or_none(resp)
        if is_complete_bridge_json(body):
            self._update_with_json(body)
        else:
            with self._mu:
                self.name = normalized_name

    def get_available_firmware(self) -> list[Firmware]:
        """Fetches available firmware releases for this bridge from the manifest service.

        :rtype: list[pyschlage.firmware.Firmware]
        :raise ValueError: When :attr:`device_type` is not a recognized device type.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the bridge is
            not authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        endpoint = firmware_endpoint_for(self.device_type)
        sni = firmware_sni_for(self.device_type, self.firmware_version)
        resp = send(
            self._auth,
            request.get_available_firmware(endpoint, sni=sni),
        )
        return parse_firmware_manifest(resp.json())

    def update_firmware(self, firmware_url: str) -> None:
        """Initiates a firmware update on this bridge via ``fwupdatebridge``.

        Sends ``POST devices/{id}/commands`` with ``name: "fwupdatebridge"``
        and ``data: {"firmwareVersionURL": firmware_url, "userId": ...}``.

        :param firmware_url: Download URL from :attr:`Firmware.url
            <pyschlage.firmware.Firmware.url>`.
        :type firmware_url: str
        :raise TypeError: When ``firmware_url`` is not a string.
        :raise ValueError: When :attr:`device_id` or ``firmware_url`` is blank.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the bridge is
            not authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not self._auth:
            raise NotAuthenticatedError
        device_id = validate_bridge_id(self.device_id)
        normalized_url = validate_bridge_firmware_url(firmware_url)
        user_id = bridge_owner_user_id(self.users, self._auth.user_id)
        resp = send(
            self._auth,
            request.update_bridge_firmware(
                device_id, user_id=user_id, firmware_url=normalized_url
            ),
        )
        check_command_error(
            response_json_or_none(resp), "Failed to update bridge firmware"
        )
