from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest

from pyschlage import Invitation
from pyschlage.aio import Invitation as AioInvitation
from pyschlage.exceptions import NotAuthenticatedError
from pyschlage.invitation import invitation_to_json


def test_from_json(mock_auth: Mock, invitation_json: dict[str, Any]) -> None:
    inv = Invitation.from_json(mock_auth, invitation_json)
    assert inv.name == "Alice"
    assert inv.invite_id == "invite-uuid-1"
    assert inv.token == "secret-invite-token"
    assert inv.device_id == "__wifi_uuid__"
    assert inv.access_level == "guest"
    assert inv.state == "pending"
    assert inv.expires_at == datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
    assert inv.created == datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    assert inv.last_updated == datetime(2026, 1, 2, 12, 0, 0, tzinfo=UTC)
    assert "secret-invite-token" not in repr(inv)


def test_from_json_normalizes_case_and_handles_malformed(mock_auth: Mock) -> None:
    inv = Invitation.from_json(
        mock_auth,
        {
            "name": 123,
            "inviteId": "",
            "token": None,
            "deviceId": 456,
            "accessLevel": "  ADMIN ",
            "state": " Accepted ",
            "expiresAt": "not-a-timestamp",
            "created": "   ",
            "lastUpdated": 999,
        },
    )
    assert inv.name == ""
    assert inv.invite_id is None
    assert inv.token is None
    assert inv.device_id is None
    assert inv.access_level == "admin"
    assert inv.state == "accepted"
    assert inv.expires_at is None
    assert inv.created is None
    assert inv.last_updated is None


def test_from_json_empty_dict(mock_auth: Mock) -> None:
    inv = Invitation.from_json(mock_auth, {})
    assert inv.name == ""
    assert inv.invite_id is None
    assert inv.token is None
    assert inv.device_id is None
    assert inv.access_level == ""
    assert inv.state is None
    assert inv.expires_at is None
    assert inv.created is None
    assert inv.last_updated is None


def test_aio_invitation_from_json(invitation_json: dict[str, Any]) -> None:
    inv = AioInvitation.from_json(invitation_json)
    assert inv.name == "Alice"
    assert inv.invite_id == "invite-uuid-1"
    assert inv.token == "secret-invite-token"
    assert inv.device_id == "__wifi_uuid__"
    assert inv.access_level == "guest"
    assert inv.state == "pending"
    assert inv.expires_at == datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
    assert "secret-invite-token" not in repr(inv)
    assert inv == AioInvitation.from_json(invitation_json)


def test_invitation_to_json() -> None:
    assert invitation_to_json(
        name="  Alice  ", device_id=" dev-1 ", access_level="ADMIN"
    ) == {
        "name": "Alice",
        "inviteId": "",
        "token": "",
        "deviceId": "dev-1",
        "accessLevel": "admin",
        "state": "",
        "expiresAt": "",
        "created": "",
        "lastUpdated": "",
    }


@pytest.mark.parametrize(
    ("name", "device_id", "access_level"),
    [
        ("", "dev-1", "guest"),
        ("   ", "dev-1", "guest"),
        (123, "dev-1", "guest"),
        ("Alice", "", "guest"),
        ("Alice", "   ", "guest"),
        ("Alice", None, "guest"),
        ("Alice", "dev-1", "owner"),
        ("Alice", "dev-1", "superuser"),
    ],
)
def test_invitation_to_json_invalid(
    name: Any, device_id: Any, access_level: Any
) -> None:
    with pytest.raises(ValueError):
        invitation_to_json(name=name, device_id=device_id, access_level=access_level)


def test_invitation_to_json_non_str_role() -> None:
    with pytest.raises(TypeError):
        invitation_to_json(name="Alice", device_id="dev-1", access_level=42)  # type: ignore[arg-type]


def test_delete(mock_auth: Mock, invitation: Invitation) -> None:
    invitation.delete()
    mock_auth.request.assert_called_once_with("delete", "invitations/invite-uuid-1")
    assert invitation._auth is None
    assert invitation._json == {}
    assert invitation.invite_id is None
    assert invitation.token is None


def test_delete_unauthenticated() -> None:
    inv = Invitation(invite_id="invite-uuid-1")
    with pytest.raises(NotAuthenticatedError):
        inv.delete()


@pytest.mark.parametrize("bad_id", [None, "", "   "])
def test_delete_without_invite_id(mock_auth: Mock, bad_id: Any) -> None:
    inv = Invitation(_auth=mock_auth, invite_id=bad_id)
    with pytest.raises(ValueError, match="invite_id"):
        inv.delete()


def test_delete_strips_invite_id(mock_auth: Mock) -> None:
    inv = Invitation(_auth=mock_auth, invite_id="  invite-uuid-1  ")
    inv.delete()
    mock_auth.request.assert_called_once_with("delete", "invitations/invite-uuid-1")
