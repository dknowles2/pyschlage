from __future__ import annotations

from typing import Any
from unittest import mock

import pytest

from pyschlage import api
from pyschlage.exceptions import NotAuthorizedError, UnknownError


def test_locks(mock_auth: mock.Mock, lock_json: dict[str, Any]) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(json=mock.Mock(return_value=[lock_json]))
    locks = schlage.locks()
    assert len(locks) == 1
    mock_auth.request.assert_called_once_with(
        "get", "devices", params={"archetype": "lock"}
    )


def test_locks_with_access_codes(
    mock_auth: mock.Mock,
    lock_json: dict[str, Any],
    access_code_json: dict[str, Any],
    notification_json: dict[str, Any],
) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = [
        mock.Mock(json=mock.Mock(return_value=[lock_json])),
        mock.Mock(json=mock.Mock(return_value=[notification_json])),
        mock.Mock(json=mock.Mock(return_value=[access_code_json])),
    ]
    locks = schlage.locks(include_access_codes=True)
    assert len(locks) == 1
    mock_auth.request.assert_has_calls(
        [
            mock.call("get", "devices", params={"archetype": "lock"}),
            mock.call(
                "get", "notifications", params={"deviceId": lock_json["deviceId"]}
            ),
            mock.call(
                "get",
                "devices/__wifi_uuid__/storage/accesscode",
                params={"limit": 100},
            ),
        ]
    )


def test_locks_with_credentials(
    mock_auth: mock.Mock,
    lock_json: dict[str, Any],
    credential_json: dict[str, Any],
    notification_json: dict[str, Any],
) -> None:
    encode_json = dict(lock_json, deviceId="__encode_uuid__", devicetypeId="be489wifi")
    selene_json = dict(
        lock_json, deviceId="__selene_uuid__", devicetypeId="gselentwifi"
    )
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = [
        mock.Mock(json=mock.Mock(return_value=[encode_json, selene_json])),
        mock.Mock(json=mock.Mock(return_value=[notification_json])),
        mock.Mock(json=mock.Mock(return_value=[credential_json])),
    ]
    locks = schlage.locks(include_credentials=True)
    assert len(locks) == 2
    assert locks[0].credentials is None
    assert locks[1].credentials is not None
    assert credential_json["fobId"] in locks[1].credentials
    mock_auth.request.assert_has_calls(
        [
            mock.call("get", "devices", params={"archetype": "lock"}),
            mock.call("get", "notifications", params={"deviceId": "__selene_uuid__"}),
            mock.call(
                "get",
                "devices/__selene_uuid__/storage/fob/",
                params={"limit": 250},
            ),
        ]
    )


def test_users(mock_auth: mock.Mock, lock_users_json: list[dict]) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.return_value = mock.Mock(
        json=mock.Mock(return_value=lock_users_json)
    )

    users = schlage.users()
    assert len(users) == 2
    mock_auth.request.assert_called_once_with("get", "users")


def test_ping_bridge_reachable(mock_auth: mock.Mock) -> None:
    schlage = api.Schlage(mock_auth)
    assert schlage.ping_bridge("__bridge_uuid__") is True
    mock_auth.request.assert_called_once_with(
        "post",
        "devices/__bridge_uuid__/commands",
        json={"name": "pingbridge", "data": {}},
    )


def test_ping_bridge_timeout_returns_false(mock_auth: mock.Mock) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = UnknownError("Gateway Timeout", status_code=504)
    assert schlage.ping_bridge("__bridge_uuid__") is False


@pytest.mark.parametrize("status_code", [401, 403, 500, None])
def test_ping_bridge_propagates_non_504_unknown_error(
    mock_auth: mock.Mock, status_code: int | None
) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = UnknownError("boom", status_code=status_code)
    with pytest.raises(UnknownError, match="boom"):
        schlage.ping_bridge("__bridge_uuid__")


def test_ping_bridge_propagates_not_authorized(mock_auth: mock.Mock) -> None:
    schlage = api.Schlage(mock_auth)
    mock_auth.request.side_effect = NotAuthorizedError("denied")
    with pytest.raises(NotAuthorizedError, match="denied"):
        schlage.ping_bridge("__bridge_uuid__")
