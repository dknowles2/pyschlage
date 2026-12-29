"""Firmware manifest lookup and WiFi firmware update helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Mapping from normalized devicetypeId to the firmware manifest service's
# {lock_type} path segment (FirmwareApiService.endpointOf in Schlage Home 8.2.0).
_FIRMWARE_ENDPOINTS: dict[str, str] = {
    "br400": "sensegateway",
    "be479": "sense2",
    "be459": "be459wifi",
    "be459ble": "be459wifi",
    "be459wifi": "be459wifi",
    "be489": "be489wifi",
    "be489ble": "be489wifi",
    "be489wifi": "be489wifi",
    "be489ble2": "be489wifi2",
    "be489wb2": "be489wifi2",
    "be489wifi2": "be489wifi2",
    "be489ble3": "be489wifi3",
    "be489wb3": "be489wifi3",
    "be489wifi3": "be489wifi3",
    "be499": "be499wifi",
    "be499ble": "be499wifi",
    "be499wifi": "be499wifi",
    "be499ble2": "be499wifi2",
    "be499wb2": "be499wifi2",
    "be499wifi2": "be499wifi2",
    "fe789": "fe789wifi",
    "fe789ble": "fe789wifi",
    "fe789wifi": "fe789wifi",
    "fe789ble2": "fe789wifi2",
    "fe789wb2": "fe789wifi2",
    "fe789wifi2": "fe789wifi2",
    "be889": "be889wifi",
    "be889ble": "be889wifi",
    "be889wifi": "be889wifi",
    "gselent": "gselentwifi",
    "gselentble": "gselentwifi",
    "gselentwifi": "gselentwifi",
    "gselsec": "gselsecwifi",
    "gselsecble": "gselsecwifi",
    "gselsecwifi": "gselsecwifi",
    "sselent": "sselentwifi",
    "sselentble": "sselentwifi",
    "sselentwifi": "sselentwifi",
    "sselsec": "sselsecwifi",
    "sselsecble": "sselsecwifi",
    "sselsecwifi": "sselsecwifi",
}

# Minimum firmware version (as a numeric tuple) required for sni=1 on the two
# WiFi lock types that need sni=0 on older firmware.
_SNI_MIN_FIRMWARE: dict[str, tuple[int, ...]] = {
    "be489wifi": (11, 0, 0),
    "be499wifi": (3, 0, 0),
}


@dataclass(frozen=True)
class Firmware:
    """A firmware release returned by the Allegion firmware manifest service."""

    version: str
    """The firmware version string (for example ``"11.00.000000"``)."""

    name: str = ""
    """The display name of the firmware release."""

    description: str = ""
    """Release notes or description for the firmware."""

    device_type: str = ""
    """The device type string reported by the manifest service."""

    is_public: bool = False
    """Whether the firmware release is publicly available."""

    is_mandatory: bool = False
    """Whether the firmware release is mandatory (``"M"`` in ``extendedVersion``)."""

    url: str | None = None
    """The download URL (``href`` of the ``rel == "self"`` link), if present."""

    @classmethod
    def from_json(cls, json: Any) -> Firmware:
        """Creates a Firmware from a JSON object.

        :meta private:
        """
        if not isinstance(json, dict):
            return cls(version="")
        raw_version = json.get("version")
        raw_name = json.get("name")
        raw_description = json.get("description")
        raw_device_type = json.get("deviceType")
        raw_is_public = json.get("isPublic")
        raw_extended = json.get("extendedVersion")
        raw_links = json.get("links")

        url: str | None = None
        if isinstance(raw_links, list):
            for link in raw_links:
                if not isinstance(link, dict):
                    continue
                rel = link.get("rel")
                href = link.get("href")
                if (
                    isinstance(rel, str)
                    and rel.lower() == "self"
                    and isinstance(href, str)
                    and href
                ):
                    url = href
                    break

        return cls(
            version=raw_version if isinstance(raw_version, str) else "",
            name=raw_name if isinstance(raw_name, str) else "",
            description=raw_description if isinstance(raw_description, str) else "",
            device_type=raw_device_type if isinstance(raw_device_type, str) else "",
            is_public=raw_is_public if isinstance(raw_is_public, bool) else False,
            is_mandatory=isinstance(raw_extended, str) and "M" in raw_extended,
            url=url,
        )


def parse_firmware_manifest(raw: Any) -> list[Firmware]:
    """Parses a firmware manifest response list into Firmware objects.

    :meta private:
    """
    if not isinstance(raw, list):
        return []
    return [Firmware.from_json(item) for item in raw if isinstance(item, dict)]


def firmware_endpoint_for(device_type: str) -> str:
    """Returns the firmware manifest path segment for a ``devicetypeId``.

    :param device_type: The device's ``devicetypeId`` (for example ``"be489wifi"``).
    :type device_type: str
    :rtype: str
    :raise ValueError: When ``device_type`` is not a recognized device type.
    :meta private:
    """
    normalized = device_type.strip().lower()
    endpoint = _FIRMWARE_ENDPOINTS.get(normalized)
    if endpoint is None:
        raise ValueError(
            f"Unsupported device type for firmware lookup: {device_type!r}"
        )
    return endpoint


def _parse_version(version: str | None) -> tuple[int, ...] | None:
    if not isinstance(version, str) or not version.strip():
        return None
    parts = version.strip().split(".")
    if not all(part.isascii() and part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def firmware_sni_for(device_type: str, firmware_version: str | None) -> int:
    """Returns the ``sni`` query parameter (``0`` or ``1``) for a firmware lookup.

    Returns ``0`` only for ``be489wifi`` running firmware older than
    ``11.00.000000`` or ``be499wifi`` running firmware older than
    ``3.00.000000``; returns ``1`` otherwise.

    :param device_type: The device's ``devicetypeId``.
    :type device_type: str
    :param firmware_version: The lock's current ``mainFirmwareVersion``, if known.
    :type firmware_version: str | None
    :rtype: int
    :meta private:
    """
    threshold = _SNI_MIN_FIRMWARE.get(device_type.strip().lower())
    if threshold is None:
        return 1
    parsed = _parse_version(firmware_version)
    if parsed is None:
        return 1
    length = max(len(parsed), len(threshold))
    padded_version = parsed + (0,) * (length - len(parsed))
    padded_threshold = threshold + (0,) * (length - len(threshold))
    return 0 if padded_version < padded_threshold else 1


def validate_firmware_update_args(firmware_url: str, delay_update: bool) -> None:
    """Validates arguments for ``updatelockfirmware``.

    :raise TypeError: When ``firmware_url`` is not a string or ``delay_update``
        is not a ``bool``.
    :raise ValueError: When ``firmware_url`` is empty or whitespace-only.
    :meta private:
    """
    if not isinstance(firmware_url, str):
        raise TypeError("firmware_url must be a string")
    if not firmware_url.strip():
        raise ValueError("firmware_url must be a non-empty string")
    if not isinstance(delay_update, bool):
        raise TypeError("delay_update must be a bool")
