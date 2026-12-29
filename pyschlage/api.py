"""API for interacting with the Schlage WiFi cloud service."""

from __future__ import annotations

from http import HTTPStatus

from . import request
from .auth import Auth
from .common import send
from .exceptions import UnknownError
from .lock import Lock
from .user import User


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

    def users(self) -> list[User]:
        """Retrieves all users associated with this account's locks.

        :rtype: list[User]
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other errors.
        """
        response = send(self._auth, request.get_users())
        return [User.from_json(u) for u in response.json()]

    def ping_bridge(self, bridge_device_id: str) -> bool:
        """Pings a Wi-Fi bridge (adapter) to check whether it is reachable.

        Sends the ``pingbridge`` command. Returns ``True`` on HTTP 2xx and
        ``False`` on HTTP 504 (Gateway Timeout); other errors propagate.

        :param bridge_device_id: The device ID of the Wi-Fi bridge.
        :type bridge_device_id: str
        :rtype: bool
        :raise pyschlage.exceptions.NotAuthorizedError: When authentication fails.
        :raise pyschlage.exceptions.UnknownError: On other non-504 HTTP errors.
        """
        try:
            send(self._auth, request.ping_bridge(bridge_device_id))
        except UnknownError as ex:
            if ex.status_code == HTTPStatus.GATEWAY_TIMEOUT:
                return False
            raise
        return True
