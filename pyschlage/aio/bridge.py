"""Immutable snapshots of Schlage Sense WiFi Bridges (``br400``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from .. import payload
from ..bridge import bridge_fields
from ..device import DeviceType
from ..lock import RelatedDevice
from ..user import User


@dataclass(frozen=True, slots=True)
class Bridge:
    """A Schlage Sense WiFi Bridge (``br400``).

    This is a frozen snapshot of the bridge when it was last fetched or
    updated. Methods on :class:`pyschlage.aio.Schlage` that change the bridge
    return a new ``Bridge``. They do not change this one.
    """

    device_id: str
    """Schlage-generated unique device identifier."""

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

    _json: dict[Any, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_json(cls, json: dict[str, Any]) -> Bridge:
        """Creates a Bridge from a JSON dict.

        :meta private:
        """
        return cls(
            _json=json,
            **bridge_fields(cast(payload.BridgeJson, json)),
        )
