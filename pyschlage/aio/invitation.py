"""Immutable snapshots of Schlage WiFi lock sharing invitations."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from .. import payload
from ..invitation import invitation_fields


@dataclass(frozen=True, slots=True)
class Invitation:
    """A lock sharing invitation.

    This is a frozen snapshot of the invitation when it was last fetched or
    created. To revoke it, pass its :attr:`invite_id` (or the snapshot itself)
    to :meth:`pyschlage.aio.Schlage.delete_invitation`.
    """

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

    _json: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_json(cls, json: dict[str, Any]) -> Invitation:
        """Creates an Invitation from a JSON dict.

        :meta private:
        """
        return cls(
            _json=json,
            **invitation_fields(cast(payload.InvitationJson, json)),
        )
