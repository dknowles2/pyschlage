"""Immutable snapshots of Schlage WiFi lock credentials (key fobs)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from .. import payload
from ..code import MultiRecurringSchedule, RecurringSchedule, TemporarySchedule
from ..credential import CredentialType, credential_fields, credential_to_json
from .notification import Notification


@dataclass(frozen=True, slots=True)
class Credential:
    """A key fob or NFC credential for a lock.

    This is a frozen snapshot of the credential when it was last fetched. Its
    schedule is a usual object that you can change. Do not change it. To
    change the credential, make a copy with :func:`dataclasses.replace` and
    save it with :meth:`pyschlage.aio.Schlage.update_credential`.
    """

    credential_id: str
    """Unique identifier for the credential (``fobId``)."""

    device_id: str
    """Unique identifier for the device that has the credential."""

    device_type: str
    """The device type of the lock that has the credential."""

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

    _notification: Notification | None = field(default=None, repr=False, compare=False)

    _json: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_json(
        cls,
        json: dict[str, Any],
        *,
        device_id: str,
        device_type: str,
        notification: Notification | None = None,
    ) -> Credential:
        """Creates a Credential from a JSON dict.

        :meta private:
        """
        return cls(
            device_type=device_type,
            _notification=notification,
            _json=json,
            **credential_fields(
                cast(payload.CredentialJson, json),
                device_id=device_id,
                notify_on_use=notification is not None and notification.active,
            ),
        )

    def to_json(self, *, user_id: str | None = None) -> dict[str, Any]:
        """Returns a JSON dict with this credential's properties.

        :meta private:
        """
        return credential_to_json(
            credential_id=self.credential_id,
            name=self.name,
            credential=self.credential,
            credential_length=self.credential_length,
            credential_type=self.credential_type,
            schedule=self.schedule,
            notify_on_use=self.notify_on_use,
            disabled=self.disabled,
            user_id=user_id,
        )
