"""Observation tests with no incoming lock records."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, Mock

import be479_commission as tool
import pytest

from pyschlage import ble
from pyschlage.ble.session import RecordChannel


class Pairing(NamedTuple):
    stage: str
    sat: str = ""
    cat: str = ""


def test_interrupted_timeline_without_pairing_api() -> None:
    trace = {
        "source": "pyschlage/commission-v1",
        "scenario": "BE479-first-pairing",
        "outcome": "failed",
        "events": [{"op": "open", "status": "failed", "ns": 0, "end_ns": 1}],
    }
    assert tool.replay(trace) == ()


async def test_missing_pairing_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(ble, "commission", raising=False)
    connect, save = Mock(), AsyncMock()
    with pytest.raises(RuntimeError, match="pyschlage.ble.commission"):
        await tool.capture(connect, save, programming_code="123456", trace={})
    connect.assert_not_called()
    save.assert_not_awaited()


requires_commission = pytest.mark.skipif(
    not hasattr(ble, "commission"), reason="requires the commissioning API"
)


@requires_commission
@pytest.mark.parametrize("cancel", [False, True])
async def test_interrupted_first_read(cancel: bool) -> None:
    channel = AsyncMock(spec=RecordChannel)
    entered = asyncio.Event()
    closed = False
    save = AsyncMock()
    trace: dict[str, Any] = {}

    async def read() -> bytes:
        entered.set()
        if cancel:
            await asyncio.Future[None]()
        raise TimeoutError("private exception details")

    channel.read.side_effect = read

    @asynccontextmanager
    async def connect() -> AsyncIterator[RecordChannel]:
        nonlocal closed
        try:
            yield channel
        finally:
            closed = True

    task = asyncio.create_task(
        tool.capture(connect, save, programming_code="123456", trace=trace)
    )
    await entered.wait()
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
        await task
    assert closed
    assert trace["outcome"] == ("cancelled" if cancel else "failed")
    assert [entry["op"] for entry in trace["events"]] == [
        "open",
        "hello",
        "read",
        "close",
    ]
    assert trace["events"][2]["status"] == trace["outcome"]
    assert tool.replay(json.loads(json.dumps(trace))) == ()
    assert "private exception details" not in json.dumps(trace)
    assert set(trace["events"][1]) == {"op", "ns", "end_ns", "size", "status"}
    channel.write.assert_not_called()
    save.assert_not_called()
    with pytest.raises(ValueError, match="incomplete"):
        tool.replay({**trace, "outcome": "complete"})
    trace["events"][2]["op"] = "claiming"
    with pytest.raises(ValueError, match="order"):
        tool.replay(trace)


@requires_commission
async def test_validation_and_reuse() -> None:
    connect, save = Mock(), AsyncMock()
    trace: dict[str, Any] = {}
    with pytest.raises(ValueError, match="six-digit"):
        await tool.capture(connect, save, programming_code="not-a-code", trace=trace)
    assert trace["outcome"] == "failed" and trace["events"] == []
    assert "not-a-code" not in json.dumps(trace)
    with pytest.raises(ValueError, match="fresh"):
        await tool.capture(connect, save, programming_code="123456", trace=trace)
    connect.assert_not_called()
    save.assert_not_called()


@pytest.mark.parametrize("failure", range(4))
async def test_checkpoint_ack_only_after_save(failure: int) -> None:
    events: list[dict[str, Any]] = []
    timeline = tool._Timeline(events)
    records = [
        Pairing("pairing"),
        Pairing("paired", "private-sat", "private-cat"),
        Pairing("claiming", "private-sat", "private-cat"),
        Pairing("ready", "private-sat", "private-cat"),
    ]
    saved: list[Pairing] = []

    async def persist(record: Pairing) -> None:
        assert record is records[len(saved)]
        assert events[-1]["status"] == "pending"
        if len(saved) == failure:
            raise OSError("private storage details")
        saved.append(record)

    with pytest.raises(OSError, match="storage"):
        for value in records:
            await timeline.checkpoint(persist, value)
    assert saved == records[:failure]
    assert [e["status"] for e in events] == ["ok"] * failure + ["failed"]
    assert [e["op"] for e in events] == [r.stage for r in records[: failure + 1]]
    assert "private" not in json.dumps(events)


@requires_commission
async def test_cancellation_during_protected_save() -> None:
    commissioning = pytest.importorskip("pyschlage.ble.commissioning")
    events: list[dict[str, Any]] = []
    timeline = tool._Timeline(events)
    entered, release = asyncio.Event(), asyncio.Event()

    async def persist(record: Pairing) -> None:
        entered.set()
        await release.wait()

    async def change() -> Pairing:
        marker = Pairing("paired")
        await timeline.checkpoint(persist, marker)
        return marker

    task = asyncio.create_task(commissioning._finish(change()))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert events[0]["status"] == "pending"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events[0]["status"] == "ok"
