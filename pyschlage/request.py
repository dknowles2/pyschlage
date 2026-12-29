"""Requests to the Schlage WiFi cloud service.

Only this module knows the paths, query parameters and command names of the
service. It does not import other modules of the package. Thus, the sync and
async APIs use the same requests, and there is no second copy.

:meta private:
"""

from __future__ import annotations

from typing import Any, NamedTuple

CATSTAR_BASE_URL = "https://catstar.allegion.yonomi.cloud/v1"
"""Root URL of the service that makes a CAT for each BLE session.

The main API root URL is :data:`pyschlage.auth.BASE_URL`. This one is here
because only requests use it.
"""

ADD_ACCESS_CODE = "addaccesscode"
"""Command that adds an access code to a lock."""

CHANGE_LOCK_STATE = "changelockstate"
"""Command that locks or unlocks a lock connected through a bridge."""

CLEAR_HISTORY = "clearhistory"
"""Command that clears activity logs on a lock connected through a bridge."""

DELETE_ACCESS_CODE = "deleteaccesscode"
"""Command that deletes an access code from a lock."""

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

UPDATE_FOB = "updatefob"
"""Command that updates an existing key fob credential."""

UPDATE_LOCK_DATETIME = "updatelockdatetime"
"""Command that synchronizes the clock of a lock connected through a bridge."""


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
        return kwargs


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


def put_lock_attributes(device_id: str, attributes: dict[str, Any]) -> Request:
    """Returns a request that writes the attributes of a lock.

    :meta private:
    """
    return Request("put", f"devices/{device_id}", json={"attributes": attributes})


def send_command(device_id: str, command: str, data: dict[str, Any]) -> Request:
    """Returns a request that sends a command to a device.

    :meta private:
    """
    return Request(
        "post", f"devices/{device_id}/commands", json={"data": data, "name": command}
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
