"""Requests to the Schlage WiFi cloud service.

Only this module knows the paths, query parameters and command names of the
service. It does not import other modules of the package. Thus, the sync and
async APIs use the same requests, and there is no second copy.

:meta private:
"""

from __future__ import annotations

from typing import Any, NamedTuple
from urllib.parse import quote

CATSTAR_BASE_URL = "https://catstar.allegion.yonomi.cloud/v1"
"""Root URL of the service that makes a CAT for each BLE session.

The main API root URL is :data:`pyschlage.auth.BASE_URL`. This one is here
because only requests use it.
"""

FIRMWARE_BASE_URL = "https://api.allegionengage.com/api"
"""Root URL of the Allegion firmware manifest service."""

FIRMWARE_ACCEPT_HEADER = "application/json; version=3"
"""``Accept`` header required by the Allegion firmware manifest service."""

ADD_ACCESS_CODE = "addaccesscode"
"""Command that adds an access code to a lock."""

CHANGE_LOCK_STATE = "changelockstate"
"""Command that locks or unlocks a lock connected through a bridge."""

CLEAR_HISTORY = "clearhistory"
"""Command that clears activity logs on a lock connected through a bridge."""

DELETE_ACCESS_CODE = "deleteaccesscode"
"""Command that deletes an access code from a lock."""

DELETE_ALL_ACCESS_CODES = "deleteallaccesscodes"
"""Command that deletes all access codes from a WiFi lock."""

DELETE_ALL_FOBS = "deleteallfobs"
"""Command that deletes all key fob credentials from a lock."""

DELETE_FOB = "deletefob"
"""Command that deletes a key fob credential from a lock."""

LINK_LOCK = "linklock"
"""Command that links a Sense lock to a Sense WiFi Bridge."""

PING_BRIDGE = "pingbridge"
"""Command that checks whether a Wi-Fi bridge is reachable."""

PING_LOCK = "pinglock"
"""Command that checks whether a WiFi lock is reachable."""

UNLINK_LOCK = "unlinklock"
"""Command that unlinks a Sense lock from a Sense WiFi Bridge."""

UPDATE_ACCESS_CODE = "updateaccesscode"
"""Command that updates an existing access code."""

UPDATE_BRIDGE_FIRMWARE = "fwupdatebridge"
"""Command that triggers a firmware update on a Sense WiFi Bridge."""

UPDATE_FOB = "updatefob"
"""Command that updates an existing key fob credential."""

UPDATE_LOCK_DATETIME = "updatelockdatetime"
"""Command that synchronizes the clock of a lock connected through a bridge."""

UPDATE_LOCK_FIRMWARE = "updatelockfirmware"
"""Command that triggers a WiFi firmware update on a lock."""


class Request(NamedTuple):
    """A request to the Schlage WiFi cloud service.

    :meta private:
    """

    method: str
    """The HTTP method to use."""

    path: str
    """The request path, relative to the API root."""

    params: dict[str, Any] | None = None
    """Query parameters, if any."""

    json: Any = None
    """The JSON request body, if any."""

    base_url: str | None = None
    """The API root URL for this request.

    None means the main API root URL. Almost all requests use it.
    """

    headers: dict[str, str] | None = None
    """Additional HTTP headers for this request, if any."""

    authenticated: bool = True
    """Whether to attach Cognito authentication and the thinCloud API key."""

    @property
    def kwargs(self) -> dict[str, Any]:
        """The optional arguments of this request, as keyword arguments.

        :meta private:
        """
        kwargs: dict[str, Any] = {}
        if self.params is not None:
            kwargs["params"] = self.params
        if self.json is not None:
            kwargs["json"] = self.json
        if self.base_url is not None:
            kwargs["base_url"] = self.base_url
        if self.headers is not None:
            kwargs["headers"] = self.headers
        if not self.authenticated:
            kwargs["authenticated"] = False
        return kwargs


def get_devices() -> Request:
    """Returns a request that fetches every device in the account.

    Unlike :func:`get_locks`, this includes bridges and devices of unknown
    types.

    :meta private:
    """
    return Request("get", "devices")


def get_locks() -> Request:
    """Returns a request that fetches all locks in the account.

    :meta private:
    """
    return Request("get", "devices", params={"archetype": "lock"})


def get_lock(device_id: str) -> Request:
    """Returns a request that fetches a single lock.

    :meta private:
    """
    return Request("get", f"devices/{device_id}")


def get_bridges() -> Request:
    """Returns a request that fetches all Sense WiFi Bridges in the account.

    :meta private:
    """
    return Request("get", "devices", params={"devicetypeId": "br400"})


def get_bridge(device_id: str) -> Request:
    """Returns a request that fetches a single Sense WiFi Bridge.

    :meta private:
    """
    return Request("get", f"devices/{quote(device_id, safe='')}")


def put_bridge_name(device_id: str, name: str) -> Request:
    """Returns a request that renames a Sense WiFi Bridge.

    :meta private:
    """
    return Request(
        "put",
        f"devices/{quote(device_id, safe='')}",
        json={"name": name},
    )


def update_bridge_firmware(
    bridge_device_id: str,
    *,
    user_id: str,
    firmware_url: str,
) -> Request:
    """Returns a request that triggers a firmware update on a Sense WiFi Bridge.

    :meta private:
    """
    return send_command(
        bridge_device_id,
        UPDATE_BRIDGE_FIRMWARE,
        {
            "firmwareVersionURL": firmware_url,
            "userId": user_id,
        },
    )


def put_lock_attributes(device_id: str, attributes: dict[str, Any]) -> Request:
    """Returns a request that writes the attributes of a lock.

    :meta private:
    """
    return Request("put", f"devices/{device_id}", json={"attributes": attributes})


def put_lock_name(device_id: str, name: str) -> Request:
    """Returns a request that renames a lock.

    :meta private:
    """
    return Request("put", f"devices/{device_id}", json={"name": name})


def send_command(device_id: str, command: str, data: dict[str, Any]) -> Request:
    """Returns a request that sends a command to a device.

    :meta private:
    """
    return Request(
        "post", f"devices/{device_id}/commands", json={"data": data, "name": command}
    )


def send_async_command(
    device_id: str, command: str, data: dict[str, Any] | None = None
) -> Request:
    """Returns a request that sends an asynchronous command to a device.

    :meta private:
    """
    return Request(
        "post",
        f"devices/{device_id}/commands",
        params={"async": "true"},
        json={"data": {} if data is None else data, "name": command},
    )


def get_command_status(device_id: str, command_id: str) -> Request:
    """Returns a request that queries a remote command by ID.

    Note that the Schlage Home 8.2.0 app declares this endpoint as ``POST``
    with no request body and has zero callers for it; it returns a
    ``RemoteCommand`` dict rather than a status enum.

    :meta private:
    """
    return Request("post", f"devices/{device_id}/commands/{command_id}")


def get_available_firmware(lock_type: str, *, sni: int) -> Request:
    """Returns a request that fetches available firmware manifests for a lock type.

    :meta private:
    """
    return Request(
        "get",
        f"firmware/{lock_type}",
        params={"v": 3, "page": 1, "sni": sni},
        base_url=FIRMWARE_BASE_URL,
        headers={"Accept": FIRMWARE_ACCEPT_HEADER},
        authenticated=False,
    )


def update_lock_firmware(
    device_id: str,
    *,
    user_id: str,
    firmware_url: str,
    delay_update: bool = False,
) -> Request:
    """Returns a request that initiates a WiFi firmware update on a lock.

    :meta private:
    """
    return send_async_command(
        device_id,
        UPDATE_LOCK_FIRMWARE,
        {
            "userId": user_id,
            "firmwareVersionURL": firmware_url,
            "delayUpdate": 1 if delay_update else 0,
        },
    )


def change_lock_state(
    device_id: str, *, cat: str, user_id: str, lock_state: int
) -> Request:
    """Returns a request that locks or unlocks a lock connected through a bridge.

    :meta private:
    """
    return send_command(
        device_id,
        CHANGE_LOCK_STATE,
        {
            "CAT": cat,
            "deviceId": device_id,
            "state": lock_state,
            "userId": user_id,
        },
    )


def link_lock(
    bridge_device_id: str,
    *,
    device_id: str,
    device_type: str,
    mac_address: str,
    cat: str,
    sat: str,
    user_id: str,
) -> Request:
    """Returns a request that links a Sense lock to a Sense WiFi Bridge.

    :meta private:
    """
    return send_command(
        bridge_device_id,
        LINK_LOCK,
        {
            "deviceId": device_id,
            "devicetypeId": device_type,
            "physicalId": mac_address,
            "macAddress": mac_address,
            "CAT": cat,
            "SAT": sat,
            "userId": user_id,
        },
    )


def unlink_lock(
    bridge_device_id: str,
    *,
    device_id: str,
    device_type: str,
    mac_address: str,
    user_id: str,
) -> Request:
    """Returns a request that unlinks a Sense lock from a Sense WiFi Bridge.

    :meta private:
    """
    return send_command(
        bridge_device_id,
        UNLINK_LOCK,
        {
            "deviceId": device_id,
            "devicetypeId": device_type,
            "physicalId": mac_address,
            "macAddress": mac_address,
            "userId": user_id,
        },
    )


def get_logs(
    device_id: str, *, limit: int | None = None, sort_desc: bool = False
) -> Request:
    """Returns a request that fetches the activity logs of a lock.

    :meta private:
    """
    params: dict[str, Any] = {}
    if limit:
        params["limit"] = limit
    if sort_desc:
        params["sort"] = "desc"
    return Request("get", f"devices/{device_id}/logs", params=params)


def delete_logs(device_id: str) -> Request:
    """Returns a request that clears the activity logs of a WiFi lock.

    :meta private:
    """
    return Request("delete", f"devices/{device_id}/logs")


def delete_all_access_codes(device_id: str) -> Request:
    """Returns a request that deletes all access codes from a WiFi lock.

    :meta private:
    """
    return send_command(device_id, DELETE_ALL_ACCESS_CODES, {"deviceId": device_id})


def clear_history(device_id: str, *, cat: str, user_id: str) -> Request:
    """Returns a request that clears the activity logs of a bridged lock.

    :meta private:
    """
    return send_command(
        device_id,
        CLEAR_HISTORY,
        {
            "CAT": cat,
            "deviceId": device_id,
            "userId": user_id,
        },
    )


def update_lock_datetime(device_id: str, *, cat: str, user_id: str) -> Request:
    """Returns a request that synchronizes the clock of a bridged lock.

    :meta private:
    """
    return send_command(
        device_id,
        UPDATE_LOCK_DATETIME,
        {
            "CAT": cat,
            "deviceId": device_id,
            "userId": user_id,
        },
    )


def ping_lock(device_id: str) -> Request:
    """Returns a request that pings a lock to check reachability.

    :meta private:
    """
    return send_command(device_id, PING_LOCK, {})


def ping_bridge(bridge_device_id: str) -> Request:
    """Returns a request that pings a Wi-Fi bridge to check reachability.

    :meta private:
    """
    return send_command(bridge_device_id, PING_BRIDGE, {})


def mint_cat(device_id: str, value: str) -> Request:
    """Returns a request that gets a new CAT for one BLE session.

    During the BLE handshake, a lock can ask for a new token and not accept
    the token in the device attributes. ``value`` is the hex of the flag byte
    from the lock, followed by its random nonce. The response is
    ``{"CAT": "<hex>"}``.

    The returned token is a macaroon, like the token in the device
    attributes, but it is much larger. For a BE489WB, the new token had 99
    bytes and 13 caveats. The token in the attributes had 46 bytes and 6
    caveats. Do not assume the size of a CAT.

    The service makes a token for any value, also for a flag byte of 0 and a
    nonce that we made up. It cannot know what the lock asked for. The lock
    does check the token. We gave a BE489WB a token made for a nonce that the
    lock did not send. The lock disconnected and did not authorize the
    session. Thus, the token is bound to the challenge, and the lock (not this
    endpoint) enforces it. Do not trust a new CAT only because the service
    made it.

    We do not know when a lock asks for a new token. The lock sets the flag
    before the app sends more than its nonce, and no app operation asks for a
    challenge. Thus, we cannot cause this request. The CAT in the attributes
    changes in each pushed device document, because the service makes a new
    one for each document. The client does not take part in this. The most
    probable cause is that the token of the lock is older than the tokens
    that the service now issues.

    :meta private:
    """
    return Request(
        "post",
        f"catstar/{device_id}",
        json={"value": value},
        base_url=CATSTAR_BASE_URL,
    )


def get_current_user() -> Request:
    """Returns a request that fetches the authenticated user.

    :meta private:
    """
    return Request("get", "users/@me")


def get_users() -> Request:
    """Returns a request that fetches all users of the account's locks.

    :meta private:
    """
    return Request("get", "users")


def get_access_codes(device_id: str, *, limit: int) -> Request:
    """Returns a request that fetches the access codes of a lock.

    ``limit`` is required and has no default. Thus, all callers must send it,
    as the app does.

    :meta private:
    """
    return Request(
        "get", f"devices/{device_id}/storage/accesscode", params={"limit": limit}
    )


def get_credentials(device_id: str, *, limit: int = 250) -> Request:
    """Returns a request that fetches the key fob credentials of a lock.

    :meta private:
    """
    return Request("get", f"devices/{device_id}/storage/fob/", params={"limit": limit})


def get_notifications(device_id: str) -> Request:
    """Returns a request that fetches the notifications of a device.

    :meta private:
    """
    return Request("get", "notifications", params={"deviceId": device_id})


def create_notification(
    device_id: str | None, notification_json: dict[str, Any]
) -> Request:
    """Returns a request that creates a notification.

    :meta private:
    """
    return Request(
        "post",
        "notifications",
        params={"deviceId": device_id},
        json=notification_json,
    )


def update_notification(
    notification_id: str, notification_json: dict[str, Any]
) -> Request:
    """Returns a request that updates an existing notification.

    The service finds the notification to update by its id. If the service
    does not have the notification, it returns 404. Callers then make the
    notification.

    :meta private:
    """
    return Request("put", f"notifications/{notification_id}", json=notification_json)


def delete_notification(notification_id: str) -> Request:
    """Returns a request that deletes a notification.

    :meta private:
    """
    return Request("delete", f"notifications/{notification_id}")


def get_invitations() -> Request:
    """Returns a request that fetches all invitations for the account.

    :meta private:
    """
    return Request("get", "invitations/")


def create_invitation(invitation_json: dict[str, Any]) -> Request:
    """Returns a request that creates a lock sharing invitation.

    :meta private:
    """
    return Request("post", "invitations/", json=invitation_json)


def delete_invitation(invite_id: str) -> Request:
    """Returns a request that revokes/deletes an invitation.

    :meta private:
    """
    return Request("delete", f"invitations/{quote(invite_id, safe='')}")


def accept_invitation(token: str) -> Request:
    """Returns a request that accepts a lock sharing invitation.

    :meta private:
    """
    return Request("post", "devices", json={"invitationToken": token})


def update_lock_user(
    device_id: str, user_id: str, user_json: dict[str, Any]
) -> Request:
    """Returns a request that updates a user's role on a lock.

    :meta private:
    """
    return Request(
        "put",
        f"devices/{quote(device_id, safe='')}/users/{quote(user_id, safe='')}",
        json=user_json,
    )


def remove_lock_user(device_id: str, user_id: str) -> Request:
    """Returns a request that removes a user from a lock.

    :meta private:
    """
    return Request(
        "delete",
        f"devices/{quote(device_id, safe='')}/users/{quote(user_id, safe='')}",
    )
