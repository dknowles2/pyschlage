"""Offline checks of recorder boundaries. No lock replies or live connections."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import sys
from unittest.mock import AsyncMock

import be479_record as tool
import pytest

from pyschlage.ble import crypto, session


async def test_outbound_nonce_and_missing_reply() -> None:
    channel = AsyncMock(spec=session.RecordChannel)
    channel.read.side_effect = TimeoutError
    sat = crypto.Macaroon(caveats=[], tag=bytes(16)).encode().hex()
    owner = {"stage": "ready", "sat": sat, "cat": "00"}
    events: list[dict[str, object]] = []
    with pytest.raises(TimeoutError):
        await tool.read_state(tool.Recorder(channel, events), owner)
    assert len(events) == 1
    assert events[0]["op"] == "hello"
    assert (
        events[0]["data"] == channel.write_connection_request.await_args.args[0].hex()
    )
    # Exercise replay up to the first missing record. There is no peer.
    trace = {
        "model": "BE479",
        "action": "record",
        "initial_stage": "ready",
        "complete": True,
        "state": 0,
        "sessions": [events],
        "checkpoints": [],
    }
    invalid: Mapping[str, object]
    for invalid in (
        {"complete": False},
        {"sessions": []},
        {"sessions": [events, events]},
        {"checkpoints": ["claiming"]},
        {"state": True},
    ):
        with pytest.raises(ValueError, match="complete reconnect"):
            await tool.replay({**trace, **invalid}, owner)
    randomness = session.secrets
    with pytest.raises(ValueError, match="unexpected read at record 1"):
        await tool.replay(trace, owner)
    assert session.secrets is randomness
    events[0]["data"] = "00" * len(channel.write_connection_request.await_args.args[0])
    with pytest.raises(ValueError, match="connection request differs"):
        await tool.replay(trace, owner)


async def test_preflight(tmp_path: Path) -> None:
    path = tmp_path / "trace"
    owner = {"stage": "ready", "sat": "00", "cat": "00"}
    with pytest.raises(FileNotFoundError):
        tool.load_trace(path)
    with pytest.raises(ValueError, match="ready"):
        await tool.capture(path, {"stage": "paired"}, "test", address="unused")
    assert not path.exists()
    path.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        await tool.capture(path, owner, "test", address="unused")
    assert path.read_bytes() == b"existing"


def test_private_file(tmp_path: Path) -> None:
    path = tmp_path / "private"
    if sys.platform == "win32":
        pytest.importorskip("win32crypt")
    path.touch(mode=0o600)
    path.write_bytes(tool.protect(b'{"complete":false}'))
    assert tool.load_trace(path) == {"complete": False}
    if sys.platform == "win32":
        assert b"complete" not in path.read_bytes()
    else:
        path.chmod(0o644)
        with pytest.raises(PermissionError):
            tool.load_trace(path)
