from __future__ import annotations

from typing import Any

import pytest

from pyschlage.user import User, lock_user_to_json, normalize_assignable_role


def test_from_json(lock_users_json: list[dict]):
    owner = User(
        name="asdf",
        email="asdf@asdf.com",
        user_id="user-uuid",
        role="owner",
    )
    guest = User(
        name="Foo Bar",
        email="foo@bar.xyz",
        user_id="foo-bar-uuid",
        role="guest",
    )
    assert User.from_json(lock_users_json[0]) == owner
    assert User.from_json(lock_users_json[1]) == guest


def test_from_json_no_name(lock_users_json: list[dict]):
    for user_json in lock_users_json:
        user_json.pop("friendlyName")
        assert User.from_json(user_json).name is None


def test_from_json_no_role(lock_users_json: list[dict]):
    for user_json in lock_users_json:
        user_json.pop("role")
        assert User.from_json(user_json).role is None


def test_from_json_alternate_keys():
    user = User.from_json(
        {
            "userId": "alt-uuid",
            "name": "Alt Name",
            "accessRole": "admin",
            "email": "alt@example.com",
        }
    )
    assert user == User(
        name="Alt Name",
        email="alt@example.com",
        user_id="alt-uuid",
        role="admin",
    )


def test_from_json_alternate_keys_fallback_on_empty_or_non_str():
    user = User.from_json(
        {
            "identityId": "",
            "userId": "u1",
            "friendlyName": "",
            "name": "Alice",
            "role": "",
            "accessRole": "admin",
            "email": "alice@example.com",
        }
    )
    assert user == User(
        name="Alice",
        email="alice@example.com",
        user_id="u1",
        role="admin",
    )

    non_str = User.from_json(
        {
            "identityId": 1,
            "userId": "u2",
            "friendlyName": 2,
            "name": "Bob",
            "role": 3,
            "accessRole": "guest",
            "email": "bob@example.com",
        }
    )
    assert non_str == User(
        name="Bob",
        email="bob@example.com",
        user_id="u2",
        role="guest",
    )

    empty_only = User.from_json(
        {
            "identityId": "u3",
            "friendlyName": "",
            "email": "e@example.com",
            "role": " ADMIN ",
        }
    )
    assert empty_only.name == ""
    assert empty_only.role == "admin"


def test_from_json_empty_and_malformed():
    user = User.from_json(
        {"identityId": "", "email": None, "friendlyName": 123, "role": ""}
    )
    assert user == User(name=None, email="", user_id="", role=None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("admin", "admin"),
        ("guest", "guest"),
        ("  ADMIN ", "admin"),
        ("Guest", "guest"),
    ],
)
def test_normalize_assignable_role_valid(raw: str, expected: str):
    assert normalize_assignable_role(raw) == expected


@pytest.mark.parametrize("bad_role", ["owner", "OWNER", "", "invalid"])
def test_normalize_assignable_role_invalid(bad_role: str):
    with pytest.raises(ValueError):
        normalize_assignable_role(bad_role)


@pytest.mark.parametrize("bad_role", [None, 123])
def test_normalize_assignable_role_wrong_type(bad_role: Any):
    with pytest.raises(TypeError):
        normalize_assignable_role(bad_role)


def test_lock_user_to_json():
    assert lock_user_to_json(
        user_id=" user-1 ", role="Admin", name="Alice", email="alice@example.com"
    ) == {
        "identityId": "user-1",
        "role": "admin",
        "friendlyName": "Alice",
        "email": "alice@example.com",
    }
    assert lock_user_to_json(user_id="user-1", role="guest") == {
        "identityId": "user-1",
        "role": "guest",
        "friendlyName": "",
        "email": "",
    }


@pytest.mark.parametrize("bad_id", ["", "   ", None, 123])
def test_lock_user_to_json_invalid_user_id(bad_id: Any):
    with pytest.raises(ValueError, match="user_id"):
        lock_user_to_json(user_id=bad_id, role="guest")
