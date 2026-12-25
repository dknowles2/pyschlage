"""Private BE479 commissioning observation. No CLI, persistence or payloads."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from datetime import UTC, datetime
from time import monotonic_ns
from typing import Any, Protocol, TypeVar

from pyschlage import ble
from pyschlage.ble.session import RecordChannel

_CONNECT = Callable[[], AbstractAsyncContextManager[RecordChannel]]


class _Checkpoint(Protocol):
    @property
    def stage(self) -> str: ...


_Pairing = TypeVar("_Pairing", bound=_Checkpoint)
_SAVE = Callable[[_Pairing], Awaitable[None]]
_STAGES = ("pairing", "paired", "claiming", "ready")
# Both sessions start with a connection request and its confirmation.
_RPC = ("write", "read")
_OPEN = ("open", "hello", "read")
_STEPS = (
    *_OPEN,
    *_RPC,
    "pairing",
    *_RPC,
    "paired",
    "close",
    *_OPEN,
    *_RPC,
    *_RPC,
    "claiming",
    *_RPC,
    *_RPC,
    "ready",
    "close",
)


class _Timeline:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.start = monotonic_ns()

    @contextmanager
    def step(self, op: str) -> Iterator[dict[str, Any]]:
        event: dict[str, Any] = {
            "op": op,
            "ns": monotonic_ns() - self.start,
            "status": "pending",
        }
        self.events.append(event)
        try:
            yield event
        except asyncio.CancelledError:
            event["status"] = "cancelled"
            raise
        except BaseException:
            event["status"] = "failed"
            raise
        else:
            event["status"] = "ok"
        finally:
            event["end_ns"] = monotonic_ns() - self.start

    async def checkpoint(self, save: _SAVE[_Pairing], value: _Pairing) -> None:
        if value.stage not in _STAGES:
            raise ValueError("unexpected checkpoint")
        with self.step(value.stage):
            await save(value)


class _Channel:
    def __init__(self, channel: RecordChannel, timeline: _Timeline) -> None:
        self.channel = channel
        self.timeline = timeline

    async def write_connection_request(self, body: bytes) -> None:
        with self.timeline.step("hello") as event:
            event["size"] = len(body)
            await self.channel.write_connection_request(body)

    async def write(self, record: bytes) -> None:
        with self.timeline.step("write") as event:
            event["size"] = len(record)
            await self.channel.write(record)

    async def read(self) -> bytes:
        with self.timeline.step("read") as event:
            data = await self.channel.read()
            event["size"] = len(data)
            return data


async def capture(
    connect: _CONNECT,
    save: _SAVE[_Pairing],
    *,
    programming_code: str,
    trace: dict[str, Any],
) -> _Pairing:
    """Run first-time commissioning once. The caller owns the empty trace and storage."""
    if trace:
        raise ValueError("need a fresh trace")
    commission = getattr(ble, "commission", None)
    if commission is None:
        raise RuntimeError("Pairing capture requires pyschlage.ble.commission")
    events: list[dict[str, Any]] = []
    trace.update(
        source="pyschlage/commission-v1",
        scenario="BE479-first-pairing",
        utc=datetime.now(UTC).isoformat(),
        outcome="pending",
        events=events,
    )
    timeline = _Timeline(events)

    @asynccontextmanager
    async def observed() -> AsyncIterator[RecordChannel]:
        with timeline.step("open"):
            context = connect()
            channel = await context.__aenter__()
        try:
            yield _Channel(channel, timeline)
        except BaseException as error:
            with timeline.step("close"):
                await context.__aexit__(type(error), error, error.__traceback__)
            raise
        else:
            with timeline.step("close"):
                await context.__aexit__(None, None, None)

    async def persist(value: _Pairing) -> None:
        await timeline.checkpoint(save, value)

    try:
        result: _Pairing = await commission(
            observed, persist, programming_code=programming_code
        )
    except asyncio.CancelledError:
        trace["outcome"] = "cancelled"
        raise
    except BaseException:
        trace["outcome"] = "failed"
        raise
    trace["outcome"] = "complete"
    return result


def replay(trace: dict[str, Any]) -> tuple[str, ...]:
    """Validate operation ordering and reconstruct acknowledged saves only."""
    if (
        trace["source"] != "pyschlage/commission-v1"
        or trace["scenario"] != "BE479-first-pairing"
    ):
        raise ValueError("unexpected trace")
    if trace["outcome"] not in ("failed", "cancelled", "complete"):
        raise ValueError("unfinished capture")
    saved = []
    index = end = 0
    stopped = opened = False
    for event in trace["events"]:
        op, status = event["op"], event["status"]
        if (
            type(event["ns"]) is not int
            or type(event["end_ns"]) is not int
            or not end <= event["ns"] <= event["end_ns"]
        ):
            raise ValueError("invalid operation timing")
        end = event["end_ns"]
        if status not in ("ok", "failed", "cancelled"):
            raise ValueError("unfinished operation")
        if op == "close" and opened:
            if _STEPS[index] != "close":
                stopped = True
            opened = False
        elif stopped or index >= len(_STEPS) or op != _STEPS[index]:
            raise ValueError("unexpected operation order")
        if status != "ok":
            stopped = True
        elif op == "open":
            opened = True
        elif op in _STAGES:
            saved.append(op)
        elif op in ("hello", "write", "read") and (
            type(event["size"]) is not int or event["size"] <= 0
        ):
            raise ValueError("invalid record length")
        index += 1
    if opened or (trace["outcome"] == "complete" and (stopped or index != len(_STEPS))):
        raise ValueError("incomplete operation sequence")
    return tuple(saved)
