"""Objects related to Schlage API users."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from . import payload

VALID_ASSIGNABLE_ROLES = frozenset({"admin", "guest"})
"""Roles that can be assigned when inviting or updating a lock user."""


def normalize_assignable_role(role: str) -> str:
    """Validates and normalizes a role for invitation or lock user updates.

    Only ``"admin"`` and ``"guest"`` are permitted (case-insensitive);
    ``"owner"`` cannot be assigned via the cloud API.

    :meta private:
    """
    if not isinstance(role, str):
        raise TypeError(f"role must be a str, got {type(role).__name__}")
    normalized = role.strip().lower()
    if normalized not in VALID_ASSIGNABLE_ROLES:
        raise ValueError(f"role must be 'admin' or 'guest', got {role!r}")
    return normalized


def lock_user_to_json(
    *,
    user_id: str,
    role: str,
    name: str | None = None,
    email: str = "",
) -> dict[str, str]:
    """Builds the ``LockUser`` JSON payload for ``PUT devices/{id}/users/{userId}``.

    :meta private:
    """
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")
    normalized_role = normalize_assignable_role(role)
    return {
        "identityId": user_id.strip(),
        "role": normalized_role,
        "friendlyName": name if isinstance(name, str) else "",
        "email": email if isinstance(email, str) else "",
    }


@dataclass
class User:
    """A Schlage API user account."""

    name: str | None = None
    """The username associated with the account."""

    email: str = ""
    """The email associated with the account."""

    user_id: str = field(default="", repr=False)
    """Unique identifier for the user."""

    role: str | None = None
    """The role of the user for the lock (e.g. ``"owner"``, ``"admin"``, or ``"guest"``)."""

    @classmethod
    def from_json(cls, json: dict[str, Any]) -> User:
        """Creates a User from a JSON dict.

        Accepts both primary field names (``identityId``, ``role``,
        ``friendlyName``) and the alternates accepted by the Schlage mobile
        app (``userId``, ``accessRole``, ``name``).

        :meta private:
        """
        user_json = cast(payload.UserJson, json)
        raw_name = user_json.get("friendlyName")
        if not isinstance(raw_name, str) or not raw_name:
            alt_name = user_json.get("name")
            if isinstance(alt_name, str) and alt_name:
                raw_name = alt_name
        name = raw_name if isinstance(raw_name, str) else None

        raw_email = user_json.get("email")
        email = raw_email if isinstance(raw_email, str) else ""

        raw_id = user_json.get("identityId")
        if not isinstance(raw_id, str) or not raw_id:
            raw_id = user_json.get("userId")
        user_id = raw_id if isinstance(raw_id, str) else ""

        raw_role = user_json.get("role")
        if not isinstance(raw_role, str) or not raw_role.strip():
            raw_role = user_json.get("accessRole")
        role = (
            raw_role.strip().lower()
            if isinstance(raw_role, str) and raw_role.strip()
            else None
        )

        return cls(
            name=name,
            email=email,
            user_id=user_id,
            role=role,
        )
