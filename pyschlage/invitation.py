"""Objects and functions for Schlage WiFi lock sharing invitations."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypedDict, cast

from . import payload, request
from .auth import Auth
from .common import Mutable, fromisoformat, send
from .exceptions import NotAuthenticatedError, UnknownError
from .user import normalize_assignable_role


def parse_accepted_invitation(body: Any) -> tuple[str, bool]:
    """Validates a ``POST devices`` accept-invitation response body.

    Returns ``(device_id, is_complete_lock)``, where ``is_complete_lock`` is
    ``True`` when ``body`` has the required keys for :func:`lock_fields`
    (``deviceId``, ``name``, ``devicetypeId``, and a ``dict`` ``attributes``).

    :raise pyschlage.exceptions.UnknownError: When ``body`` is not a dict or
        does not contain a non-empty string ``deviceId``.
    :meta private:
    """
    if not isinstance(body, dict):
        raise UnknownError("Unexpected response accepting invitation")
    device_id = body.get("deviceId")
    if not isinstance(device_id, str) or not device_id.strip():
        raise UnknownError("Unexpected response accepting invitation: missing deviceId")
    is_complete = (
        isinstance(body.get("name"), str)
        and isinstance(body.get("devicetypeId"), str)
        and isinstance(body.get("attributes"), dict)
    )
    return device_id.strip(), is_complete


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


def invitation_to_json(
    *,
    name: str,
    device_id: str,
    access_level: str = "guest",
) -> dict[str, str]:
    """Validates and serializes an invitation request body for ``POST invitations/``.

    Matches the Schlage Home 8.2.0 ``Invite`` Gson payload, which includes all
    9 keys with unpopulated fields set to ``""``.

    :meta private:
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a non-empty string")
    if not isinstance(device_id, str) or not device_id.strip():
        raise ValueError("device_id must be a non-empty string")
    normalized_level = normalize_assignable_role(access_level)
    return {
        "name": name.strip(),
        "inviteId": "",
        "token": "",
        "deviceId": device_id.strip(),
        "accessLevel": normalized_level,
        "state": "",
        "expiresAt": "",
        "created": "",
        "lastUpdated": "",
    }


class InvitationFields(TypedDict):
    """The fields of an invitation, read from its JSON representation.

    The type checker checks ``**fields`` when it is given to a model
    constructor. Thus, a model that uses :func:`invitation_fields` must
    accept these fields with these types, and no others.

    :meta private:
    """

    name: str
    invite_id: str | None
    token: str | None
    device_id: str | None
    access_level: str
    state: str | None
    expires_at: datetime | None
    created: datetime | None
    last_updated: datetime | None


def invitation_fields(json: payload.InvitationJson) -> InvitationFields:
    """Maps the JSON representation of an invitation to the field names of
    :class:`Invitation`.

    All invitation JSON from the cloud service is read here. Thus, the sync
    and async models use the same mapping, and there is no second copy.

    :meta private:
    """
    raw_name = json.get("name")
    name = raw_name if isinstance(raw_name, str) else ""

    raw_level = json.get("accessLevel")
    access_level = (
        raw_level.strip().lower()
        if isinstance(raw_level, str) and raw_level.strip()
        else ""
    )

    raw_state = json.get("state")
    state = (
        raw_state.strip().lower()
        if isinstance(raw_state, str) and raw_state.strip()
        else None
    )

    return {
        "name": name,
        "invite_id": _optional_str(json.get("inviteId")),
        "token": _optional_str(json.get("token")),
        "device_id": _optional_str(json.get("deviceId")),
        "access_level": access_level,
        "state": state,
        "expires_at": _parse_iso_datetime(json.get("expiresAt")),
        "created": _parse_iso_datetime(json.get("created")),
        "last_updated": _parse_iso_datetime(json.get("lastUpdated")),
    }


@dataclass
class Invitation(Mutable):
    """A lock sharing invitation."""

    name: str = ""
    """The invitee's display name."""

    invite_id: str | None = None
    """Unique identifier for the invitation."""

    token: str | None = field(default=None, repr=False)
    """The invitation token used to accept the invite."""

    device_id: str | None = None
    """Unique identifier for the lock this invitation grants access to."""

    access_level: str = ""
    """The access level granted by the invitation (e.g. ``"admin"`` or ``"guest"``)."""

    state: str | None = None
    """The invitation state (e.g. ``"pending"`` or ``"accepted"``)."""

    expires_at: datetime | None = None
    """When the invitation expires, or None if not reported."""

    created: datetime | None = None
    """When the invitation was created, or None if not reported."""

    last_updated: datetime | None = None
    """When the invitation was last updated, or None if not reported."""

    _json: dict[Any, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_json(cls, auth: Auth, json: dict[str, Any]) -> Invitation:
        """Creates an Invitation from a JSON dict.

        :meta private:
        """
        return cls(
            _auth=auth,
            _json=json,
            **invitation_fields(cast(payload.InvitationJson, json)),
        )

    def delete(self) -> None:
        """Revokes and deletes this invitation.

        :raise ValueError: When :attr:`invite_id` is not set.
        :raise pyschlage.exceptions.NotAuthenticatedError: When the user is not
            authenticated.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if self._auth is None:
            raise NotAuthenticatedError
        if not isinstance(self.invite_id, str) or not self.invite_id.strip():
            raise ValueError("Cannot delete an invitation without an invite_id.")
        send(self._auth, request.delete_invitation(self.invite_id.strip()))
        self._auth = None
        self._json = {}
        self.invite_id = None
        self.token = None
