"""API for interacting with the Schlage WiFi cloud service."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from requests import Response

from . import request
from .auth import Auth
from .bridge import Bridge
from .common import send
from .exceptions import UnknownError
from .invitation import Invitation, parse_accepted_invitation
from .lock import (
    Lock,
    check_command_error,
    link_lock_to_bridge_request,
    unlink_lock_from_bridge_request,
)
from .user import User


def _response_json_or_none(resp: Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return None


class Schlage:
    """API for interacting with the Schlage WiFi cloud service."""

    def __init__(self, auth: Auth) -> None:
        """Instantiates a Schlage API object.

        :param auth: Authentication and transport for the API.
        :type auth: pyschlage.Auth
        """
        self._auth = auth

    def locks(
        self,
        include_access_codes: bool = False,
        include_credentials: bool = False,
    ) -> list[Lock]:
        """Retrieves all locks associated with this account.

        :param include_access_codes: Whether to also refresh access codes.
        :param include_credentials: Whether to also refresh key fob credentials
            on locks that support them (:attr:`~pyschlage.lock.Lock.supports_credentials`).
            Unsupported locks are skipped and keep ``credentials=None``.
        :rtype: list[pyschlage.lock.Lock]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        response = send(self._auth, request.get_locks())
        locks = []
        for lock_json in response.json():
            lock = Lock.from_json(self._auth, lock_json)
            if include_access_codes:
                lock.refresh_access_codes()
            if include_credentials and lock.supports_credentials:
                lock.refresh_credentials()
            locks.append(lock)
        return locks

    def bridges(self) -> list[Bridge]:
        """Retrieves all Sense WiFi Bridges (``br400``) associated with this account.

        :rtype: list[pyschlage.bridge.Bridge]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        response = send(self._auth, request.get_bridges())
        return [Bridge.from_json(self._auth, b) for b in response.json()]

    def users(self) -> list[User]:
        """Retrieves all users associated with this account's locks.

        :rtype: list[User]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        response = send(self._auth, request.get_users())
        return [User.from_json(u) for u in response.json()]

    def ping_bridge(self, bridge_device_id: Bridge | str) -> bool:
        """Pings a Wi-Fi bridge (adapter) to check whether it is reachable.

        Sends the ``pingbridge`` command. Returns ``True`` on HTTP 2xx and
        ``False`` on HTTP 504 (Gateway Timeout); other errors propagate.

        :param bridge_device_id: The Wi-Fi bridge or its device ID.
        :type bridge_device_id: pyschlage.bridge.Bridge or str
        :rtype: bool
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other non-504 HTTP errors.
        """
        target_id = (
            bridge_device_id.device_id
            if isinstance(bridge_device_id, Bridge)
            else bridge_device_id
        )
        try:
            resp = send(self._auth, request.ping_bridge(target_id))
            check_command_error(_response_json_or_none(resp), "Failed to ping bridge")
        except UnknownError as ex:
            if ex.status_code == HTTPStatus.GATEWAY_TIMEOUT:
                return False
            raise
        return True

    def link_lock_to_bridge(self, bridge_device_id: str, lock: Lock) -> None:
        """Links a Schlage Sense lock to a Sense WiFi Bridge (``br400``).

        Sends a ``linklock`` command to ``POST devices/{bridge_device_id}/commands``.
        Only Schlage Sense (``be479``) locks are supported; this is for Sense <->
        Sense WiFi Bridge pairing, not Selene dual-door linking. Uses the lock
        owner's user ID from :attr:`~pyschlage.lock.Lock.users`, falling back to
        the authenticated user's ID when no owner is present. Does not refresh
        ``lock``; call :meth:`~pyschlage.lock.Lock.refresh` to update
        :attr:`~pyschlage.lock.Lock.related_devices`.

        :param bridge_device_id: The device ID of the Sense WiFi Bridge.
        :type bridge_device_id: str
        :param lock: The Sense lock to link to the bridge.
        :type lock: pyschlage.lock.Lock
        :raise ValueError: When ``bridge_device_id`` is empty, ``lock`` is not a
            Sense (``be479``) lock, or ``lock`` is missing required fields
            (``device_id``, ``mac_address``, CAT, or SAT).
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        req = link_lock_to_bridge_request(
            bridge_device_id,
            device_id=lock.device_id,
            device_type=lock.device_type,
            mac_address=lock.mac_address,
            cat=lock._cat,
            sat=lock._sat,
            users=lock.users,
            fallback_user_id=self._auth.user_id,
        )
        resp = send(self._auth, req)
        check_command_error(
            _response_json_or_none(resp), "Failed to link lock to bridge"
        )

    def unlink_lock_from_bridge(self, bridge_device_id: str, lock: Lock) -> None:
        """Unlinks a Schlage Sense lock from a Sense WiFi Bridge (``br400``).

        Sends an ``unlinklock`` command to
        ``POST devices/{bridge_device_id}/commands``. Only Schlage Sense
        (``be479``) locks are supported; this is for Sense <-> Sense WiFi Bridge
        unpairing, not Selene dual-door unlinking. Uses the lock owner's user ID
        from :attr:`~pyschlage.lock.Lock.users`, falling back to the
        authenticated user's ID when no owner is present. Does not refresh
        ``lock``; call :meth:`~pyschlage.lock.Lock.refresh` to update
        :attr:`~pyschlage.lock.Lock.related_devices`.

        :param bridge_device_id: The device ID of the Sense WiFi Bridge.
        :type bridge_device_id: str
        :param lock: The Sense lock to unlink from the bridge.
        :type lock: pyschlage.lock.Lock
        :raise ValueError: When ``bridge_device_id`` is empty, ``lock`` is not a
            Sense (``be479``) lock, or ``lock`` is missing required fields
            (``device_id`` or ``mac_address``).
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        req = unlink_lock_from_bridge_request(
            bridge_device_id,
            device_id=lock.device_id,
            device_type=lock.device_type,
            mac_address=lock.mac_address,
            users=lock.users,
            fallback_user_id=self._auth.user_id,
        )
        resp = send(self._auth, req)
        check_command_error(
            _response_json_or_none(resp), "Failed to unlink lock from bridge"
        )

    def invitations(self, device_id: str | None = None) -> list[Invitation]:
        """Retrieves sharing invitations for this account.

        Calls ``GET invitations/`` (matching the Schlage mobile app). When
        ``device_id`` is provided, filters the returned invitations to that
        lock.

        :param device_id: Optional lock device ID to filter invitations by.
        :type device_id: str | None
        :rtype: list[pyschlage.invitation.Invitation]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        response = send(self._auth, request.get_invitations())
        invitations = [Invitation.from_json(self._auth, i) for i in response.json()]
        if device_id is not None:
            return [inv for inv in invitations if inv.device_id == device_id]
        return invitations

    def delete_invitation(self, invite_id: str) -> None:
        """Revokes and deletes an invitation by its ID.

        :param invite_id: Unique identifier of the invitation to revoke.
        :type invite_id: str
        :raise ValueError: When ``invite_id`` is blank.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        if not isinstance(invite_id, str) or not invite_id.strip():
            raise ValueError("invite_id must be a non-empty string")
        send(self._auth, request.delete_invitation(invite_id.strip()))

    def accept_invitation(self, token: str) -> Lock:
        """Accepts a lock sharing invitation using its invitation token.

        Sends ``POST devices`` with ``{"invitationToken": token}`` and returns
        the newly added :class:`~pyschlage.lock.Lock`. If the response omits
        full device attributes, fetches the lock with ``GET devices/{id}``.

        :param token: Invitation token received from the lock owner.
        :type token: str
        :rtype: pyschlage.lock.Lock
        :raise ValueError: When ``token`` is blank.
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors or an
            unexpected response body.
        """
        if not isinstance(token, str) or not token.strip():
            raise ValueError("token must be a non-empty string")
        response = send(self._auth, request.accept_invitation(token.strip()))
        body = _response_json_or_none(response)
        device_id, is_complete = parse_accepted_invitation(body)
        if not is_complete:
            body = send(self._auth, request.get_lock(device_id)).json()
        return Lock.from_json(self._auth, body)
