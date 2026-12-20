# Diagnosing interrupted BE479 pairing

When a pairing run is interrupted, the last acknowledged save can be
compared with the checkpoint on disk. The timeline records the order and
duration of Bluetooth operations and saves without retaining packet contents.

## Recording

Live capture requires [the commissioning API](https://github.com/dknowles2/pyschlage/pull/686).
Existing timelines can be reviewed without it. For a state read on a paired
lock, see [reconnect replay](be479_record.md).

Calling `capture` pairs an unpaired lock and claims ownership. For an already
paired lock, use the existing credentials to reconnect.

A new, started `RecordChannel` must be supplied by each call to `connect`.
The `save` callback must persist each checkpoint atomically before returning.
Only one commissioning task may run per lock. The latest saved checkpoint
must be checked before starting a new pairing.

```python
from scripts.be479_commission import capture, replay

trace = {}
owner = await capture(connect, save, programming_code=code, trace=trace)
```

Capture fills the caller's fresh dictionary in memory and returns the real
Pairing separately. On failure or cancellation the original exception propagates.
The trace is JSON serializable. The caller handles private storage and records
the observed firmware separately. No trace survives process death automatically.
Trace persistence must never delay a checkpoint or mask the original failure.

## Offline review

```python
acknowledged = replay(trace)
```

The replay checks the order of channel opens, connection requests, reads,
writes, checkpoint saves and closes, plus monotonic operation intervals.
It returns acknowledged checkpoint names in order. For a complete run expect
pairing, paired, claiming, ready. Failed or cancelled runs can have a shorter
prefix or a completed save even after cancellation was requested. Inspect
outcome and event statuses together. Acknowledgement means the callback returned.
The durable store alone establishes what was saved. Never restore from a trace.

Only operation names, timings, record lengths, statuses and scenario metadata
are captured. No packet contents, token material, keys, codes, device identifiers
or exception text are retained. Replay cannot run the protocol, validate message
contents, reproduce radio timing, prove lock state or independently authenticate
the owner. Use a separate reconnect recording for session regression.

## Offline tests

```sh
uv run --extra ble --group dev python -m pytest -q scripts/test_be479_commission.py
```
