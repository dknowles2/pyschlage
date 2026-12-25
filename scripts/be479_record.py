"""Private, read-only BE479 reconnect capture and offline replay."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
from time import monotonic_ns
from typing import Any
from unittest.mock import patch

from bleak import BleakClient

from pyschlage.ble import AuthMode, GattChannel, Session, uweave
from pyschlage.ble.crypto import RANDOM_LEN
from pyschlage.ble.session import RecordChannel


class Recorder:
    def __init__(self, channel: RecordChannel, events: list[dict[str, Any]]) -> None:
        self.channel = channel
        self.events = events
        self.start = monotonic_ns()

    def record(self, op: str, data: bytes) -> None:
        self.events.append(
            {"op": op, "ns": monotonic_ns() - self.start, "data": data.hex()}
        )

    async def write_connection_request(self, body: bytes) -> None:
        self.record("hello", body)
        await self.channel.write_connection_request(body)

    async def write(self, record: bytes) -> None:
        self.record("write", record)
        await self.channel.write(record)

    async def read(self) -> bytes:
        data = await self.channel.read()
        self.record("read", data)
        return data


class Replay:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.index = 0

    def take(self, op: str) -> bytes:
        if self.index >= len(self.events) or self.events[self.index]["op"] != op:
            raise ValueError(f"unexpected {op} at record {self.index}")
        data = bytes.fromhex(self.events[self.index]["data"])
        self.index += 1
        return data

    async def write_connection_request(self, body: bytes) -> None:
        if self.take("hello") != body:
            raise ValueError("connection request differs")

    async def write(self, record: bytes) -> None:
        if self.take("write") != record:
            raise ValueError(f"request differs at record {self.index - 1}")

    async def read(self) -> bytes:
        return self.take("read")


def protect(data: bytes) -> bytes:
    if sys.platform == "win32":
        import win32crypt

        return win32crypt.CryptProtectData(data, "BE479", None, None, None, 1)
    return data


def load_trace(path: Path) -> dict[str, Any]:
    with path.open("rb") as source:
        if sys.platform != "win32" and os.fstat(source.fileno()).st_mode & 0o077:
            raise PermissionError("trace must be private")
        data = source.read()
    if sys.platform == "win32":
        import win32crypt

        _, data = win32crypt.CryptUnprotectData(data, None, None, None, 1)
    return json.loads(data)


def validate(owner: dict[str, Any]) -> None:
    if owner.get("stage") != "ready":
        raise ValueError("need ready owner")
    for key in ("sat", "cat"):
        value = owner.get(key)
        if not isinstance(value, str) or not bytes.fromhex(value):
            raise ValueError("invalid owner")


async def read_state(channel: RecordChannel, owner: dict[str, Any]) -> dict[int, Any]:
    session = Session(channel)
    await session.open(owner["sat"], owner["cat"], auth_mode=AuthMode.PAIRING)
    report = await session.read_lock_state()
    state = report[uweave.REPORT_LOCK_STATE]
    if type(state) is not int:
        raise ValueError("invalid state")
    return report


async def capture(
    path: Path,
    owner: dict[str, Any],
    firmware: str,
    *,
    address: str | None = None,
    client: BleakClient | None = None,
) -> None:
    """Borrow a dedicated connected client or make a direct connection."""
    validate(owner)
    if (client is None) == (address is None) or not firmware.strip() or address == "":
        raise ValueError("need firmware and exactly one connection source")
    events: list[dict[str, Any]] = []
    trace: dict[str, Any] = {
        "model": "BE479",
        "firmware": firmware,
        "client": version("pyschlage"),
        "utc": datetime.now(UTC).isoformat(),
        "action": "record",
        "initial_stage": "ready",
        "sessions": [events],
        "checkpoints": [],
        "complete": False,
    }
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as output:
        try:
            if client is None:
                assert address
                connection = BleakClient(address)
            async with (
                nullcontext(client) if client is not None else connection
            ) as radio:
                channel = GattChannel(radio)
                await channel.start()
                try:
                    report = await read_state(Recorder(channel, events), owner)
                    trace["state"] = report[uweave.REPORT_LOCK_STATE]
                finally:
                    await channel.stop()
            trace["complete"] = True
        except BaseException as error:
            trace["error"] = type(error).__name__
            raise
        finally:
            output.write(protect(json.dumps(trace).encode()))


async def replay(trace: dict[str, Any], owner: dict[str, Any]) -> dict[int, Any]:
    """Run in a dedicated offline process with the recorded client nonce."""
    validate(owner)
    if (
        trace["complete"] is not True
        or trace["model"] != "BE479"
        or trace["initial_stage"] != "ready"
        or trace["action"] != "record"
        or trace["checkpoints"] != []
        or len(trace["sessions"]) != 1
        or "error" in trace
        or type(trace["state"]) is not int
    ):
        raise ValueError("need a complete reconnect trace")
    events = trace["sessions"][0]
    if not events or events[0]["op"] != "hello":
        raise ValueError("missing connection request")
    last = 0
    for event in events:
        if type(event["ns"]) is not int or event["ns"] < last:
            raise ValueError("invalid timing")
        last = event["ns"]
    hello = bytes.fromhex(events[0]["data"])
    if len(hello) < RANDOM_LEN:
        raise ValueError("truncated connection request")
    channel = Replay(events)
    with patch("pyschlage.ble.session.secrets") as randomness:
        randomness.token_bytes.side_effect = [hello[-RANDOM_LEN:]]
        report = await read_state(channel, owner)
        randomness.token_bytes.assert_called_once_with(RANDOM_LEN)
    if report[uweave.REPORT_LOCK_STATE] != trace["state"] or channel.index != len(
        events
    ):
        raise ValueError("state differs or unconsumed records")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    record = actions.add_parser("record")
    record.add_argument("--address", required=True)
    record.add_argument("--firmware", required=True)
    record.add_argument("trace", type=Path)
    actions.add_parser("replay").add_argument("trace", type=Path)
    args = parser.parse_args()
    if sys.stdin.isatty():
        parser.error("supply the owner via a private pipe")
    try:
        owner = json.load(sys.stdin.buffer)
        if args.action == "record":
            asyncio.run(capture(args.trace, owner, args.firmware, address=args.address))
        else:
            asyncio.run(replay(load_trace(args.trace), owner))
    except Exception as error:  # noqa: BLE001 - keep private error details off stderr
        raise SystemExit(f"{args.action} failed ({type(error).__name__})") from None
    print(f"{args.action} complete")


if __name__ == "__main__":
    main()
