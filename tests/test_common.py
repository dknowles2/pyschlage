from __future__ import annotations

from pickle import dumps, loads
from typing import Any
from unittest.mock import Mock

import pytest

from pyschlage import common
from pyschlage.auth import Auth
from pyschlage.exceptions import NotAuthenticatedError
from pyschlage.request import Request


class MutableImpl(common.Mutable):
    @classmethod
    def from_json(cls, auth: Auth, json: dict[str, Any]) -> MutableImpl:
        return MutableImpl()


def test_pickle_unpickle() -> None:
    mut = MutableImpl()
    mut2 = loads(dumps(mut))
    assert mut2._mu is not None
    assert mut2._mu != mut._mu
    assert mut2._auth == mut._auth


def test_from_json_is_abstract(mock_auth: Mock) -> None:
    with pytest.raises(NotImplementedError):
        common.Mutable.from_json(mock_auth, {})


def test_update_with_not_authenticated() -> None:
    with pytest.raises(NotAuthenticatedError):
        MutableImpl()._update_with({})


@pytest.fixture
def json_dict() -> dict[Any, Any]:
    return {
        "a": "foo",
        "b": 1,
        "c": {
            "c0": "foo",
            "c1": 1,
            "c2": {
                "c20": "foo",
            },
            "c3": ["foo"],
        },
        "d": ["foo"],
    }


def test_redact_allow_asterisk(json_dict: dict[Any, Any]):
    assert common.redact(json_dict, allowed=["*"]) == json_dict


def test_redact_allow_all(json_dict: dict[Any, Any]):
    assert common.redact(json_dict, allowed=["a", "b", "c.*", "d"]) == json_dict
    assert (
        common.redact(
            json_dict, allowed=["a", "b", "c.c0", "c.c1", "c.c2", "c.c3", "d"]
        )
        == json_dict
    )
    assert common.redact(json_dict, allowed=["a", "b", "c", "d"]) == json_dict


def test_redact_all(json_dict: dict[Any, Any]):
    want = {
        "a": "<REDACTED>",
        "b": "<REDACTED>",
        "c": {
            "c0": "<REDACTED>",
            "c1": "<REDACTED>",
            "c2": {
                "c20": "<REDACTED>",
            },
            "c3": ["<REDACTED>"],
        },
        "d": ["<REDACTED>"],
    }
    assert common.redact(json_dict, allowed=[]) == want


def test_redact_partial(json_dict: dict[Any, Any]):
    want = {
        "a": "foo",
        "b": 1,
        "c": {
            "c0": "foo",
            "c1": "<REDACTED>",
            "c2": {
                "c20": "<REDACTED>",
            },
            "c3": ["<REDACTED>"],
        },
        "d": ["<REDACTED>"],
    }
    assert common.redact(json_dict, allowed=["a", "b", "c.c0"]) == want


def test_redact_wildcard_with_other_keys(json_dict: dict[Any, Any]) -> None:
    assert common.redact(json_dict, allowed=["*", "a"]) == json_dict


def test_redact_parent_and_child_allowed(json_dict: dict[Any, Any]) -> None:
    want = {
        "a": "<REDACTED>",
        "b": "<REDACTED>",
        "c": json_dict["c"],
        "d": ["<REDACTED>"],
    }
    assert common.redact(json_dict, allowed=["c", "c.c0"]) == want


def test_redact_dotted_path_does_not_leak_non_dict(json_dict: dict[Any, Any]) -> None:
    want = {
        "a": "<REDACTED>",
        "b": "<REDACTED>",
        "c": {
            "c0": "<REDACTED>",
            "c1": "<REDACTED>",
            "c2": {
                "c20": "<REDACTED>",
            },
            "c3": ["<REDACTED>"],
        },
        "d": ["<REDACTED>"],
    }
    assert common.redact(json_dict, allowed=["a.subkey", "d.subkey"]) == want


def test_redact_deepcopies_allowed_lists(json_dict: dict[Any, Any]) -> None:
    redacted = common.redact(json_dict, allowed=["d"])
    redacted["d"].append("bar")
    assert json_dict["d"] == ["foo"]


def test_send(mock_auth: Mock) -> None:
    req = Request("get", "devices", params={"archetype": "lock"})
    assert common.send(mock_auth, req) == mock_auth.request.return_value
    mock_auth.request.assert_called_once_with(
        "get", "devices", params={"archetype": "lock"}
    )


def test_send_to_an_alternate_base_url(mock_auth: Mock) -> None:
    req = Request(
        "post", "catstar/abc", json={"value": "ff"}, base_url="https://x.test"
    )
    common.send(mock_auth, req)
    mock_auth.request.assert_called_once_with(
        "post", "catstar/abc", json={"value": "ff"}, base_url="https://x.test"
    )
