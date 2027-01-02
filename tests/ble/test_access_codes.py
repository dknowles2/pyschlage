"""Tests for the access codes of a Sense BE479 over Bluetooth."""

import asyncio
from datetime import datetime
from typing import Any
import uuid

import cbor2
import pytest

from pyschlage.aio import AccessCode, Lock, NewAccessCode
from pyschlage.ble import BleBackend, uweave
from pyschlage.code import (
    DaysOfWeek,
    MultiRecurringSchedule,
    RecurringSchedule,
    TemporarySchedule,
)
from pyschlage.exceptions import BleSessionError, InvalidCodeError, UWeaveError

from .test_backend import USER_ID
from .test_session import FakeLock, opened

LOCK = Lock("front-door")
ALL_DAY = bytes.fromhex("0000173b7f")
WEEKDAYS = RecurringSchedule(
    DaysOfWeek(sun=False, sat=False),
    start_hour=8,
    start_minute=30,
    end_hour=17,
    end_minute=45,
)
SUNDAY = RecurringSchedule(
    DaysOfWeek(mon=False, tue=False, wed=False, thu=False, fri=False, sat=False)
)

WEEKEND = TemporarySchedule(datetime(2027, 1, 2, 9), datetime(2027, 1, 3, 17, 30))


def stored(number: int, name: str, value: int, **extra: Any) -> dict[int, Any]:
    """A record as a BE479 sends it, without the key for more records."""
    return {
        0: uuid.UUID(int=number).bytes,
        1: name,
        2: value,
        3: ALL_DAY,
        4: bytes(5),
        5: 0,
    } | {int(key[1:]): item for key, item in extra.items()}


class FakeSense(FakeLock):
    """A lock that stores access codes and has one read position."""

    def __init__(self, *records: dict[int, Any], model: Any = "BE479CEN619") -> None:
        super().__init__()
        self.model = model
        self.length: Any = 4
        self.records = list(records)
        self.position = 0
        self.changes: list[int] = []
        self.fail_reads_after_change = False
        self.ignore_changes = False
        self.refuse_changes = False
        self.empty_reply: dict[int, Any] = {}

    async def write(self, record: bytes) -> None:
        if self._key:
            call = cbor2.loads(self._peek(record))
            if call[1] == uweave.API_TRAIT:
                self.queued_envelopes = [self._answer(call[16])]
        await super().write(record)

    def _peek(self, record: bytes) -> bytes:
        """Decrypts a record without moving the receive counter."""
        counter = self._to_lock
        try:
            return self._decrypt(record)
        finally:
            self._to_lock = counter

    def _answer(self, params: dict[int, Any]) -> dict[int, Any]:
        failed = self.fail_reads_after_change and bool(self.changes)
        result = self._result(params)
        if failed or (self.refuse_changes and params[1] in (0, 1)):
            return {1: 8, 2: 3, 3: {4: 7}}
        return {1: 8, 2: 3, 17: {17: result}}

    def _result(self, params: dict[int, Any]) -> Any:
        match (params[0], params[1]):
            case (1, 3):
                return self.model
            case (5, 15):
                return self.length
            case (4, 6):
                self.position = 0
                return int(len(self.records) > 1)
            case (4, 5):
                return self._next()
            case (4, 0):
                self.changes.append(0)
                if not self.ignore_changes:
                    self.records.append(params[2])
            case (4, 1):
                self.changes.append(1)
                if not self.ignore_changes:
                    self.records = [r for r in self.records if r[2] != params[2][2]]
        return {}

    def _next(self) -> Any:
        if not self.records:
            return self.empty_reply
        record = self.records[self.position]
        if not isinstance(record, dict):
            return record
        self.position += 1
        if self.position < len(self.records):
            return record | {10: 1}
        return record


async def backend_on(lock: FakeSense) -> BleBackend:
    return BleBackend(await opened(lock), USER_ID)


async def test_reads_all_codes() -> None:
    lock = FakeSense(stored(1, "Ann", 42), stored(2, "Bob", 9876, _5=1))
    assert await (await backend_on(lock)).get_access_codes(LOCK) == [
        AccessCode(
            access_code_id=str(uuid.UUID(int=1)),
            device_id="front-door",
            device_type="be479",
            name="Ann",
            code="0042",
        ),
        AccessCode(
            access_code_id=str(uuid.UUID(int=2)),
            device_id="front-door",
            device_type="be479",
            name="Bob",
            code="9876",
            disabled=True,
        ),
    ]
    assert lock.changes == []


async def test_reads_one_code() -> None:
    ble = await backend_on(FakeSense(stored(1, "Ann", 42)))
    assert [code.name for code in await ble.get_access_codes(LOCK)] == ["Ann"]


async def test_reads_the_dates_of_a_code() -> None:
    dates = WEEKEND.to_json()
    lock = FakeSense(
        stored(1, "Ann", 42, _6=dates["activationSecs"], _7=dates["expirationSecs"])
    )
    assert (await (await backend_on(lock)).get_access_codes(LOCK))[
        0
    ].schedule == WEEKEND


@pytest.mark.parametrize("reply", [{}, {4: 0}, {10: 0}])
async def test_reads_a_lock_without_codes(reply: dict[int, Any]) -> None:
    lock = FakeSense()
    lock.empty_reply = reply
    assert await (await backend_on(lock)).get_access_codes(LOCK) == []


async def test_reads_at_the_same_time_do_not_share_the_position() -> None:
    ble = await backend_on(FakeSense(stored(1, "Ann", 42), stored(2, "Bob", 9876)))
    first, second = await asyncio.gather(
        ble.get_access_codes(LOCK), ble.get_access_codes(LOCK)
    )
    assert first == second
    assert len(first) == 2


@pytest.mark.parametrize("model", ["BE499WB2", "BE459", None])
async def test_refuses_other_models(model: Any) -> None:
    lock = FakeSense(stored(1, "Ann", 42), model=model)
    ble = await backend_on(lock)
    code = AccessCode(str(uuid.UUID(int=1)), "front-door", "be479", "Ann", "0042")
    for call in (
        ble.get_access_codes(LOCK),
        ble.add_access_code(LOCK, NewAccessCode("Bob", "1234")),
        ble.delete_access_code(code),
    ):
        with pytest.raises(BleSessionError, match="need a BE479"):
            await call
    # The only calls are the authorization and the reads of the model.
    assert [cbor2.loads(p)[16] for p in lock.plaintexts[1:]] == [{0: 1, 1: 3}] * 3


@pytest.mark.parametrize("length", [0, None, True])
async def test_refuses_a_bad_code_length(length: Any) -> None:
    lock = FakeSense()
    lock.length = length
    with pytest.raises(BleSessionError, match="code length"):
        await (await backend_on(lock)).get_access_codes(LOCK)


@pytest.mark.parametrize(
    "record",
    [
        7,
        {10: 1},
        {1: "Ann", 2: 4271, 3: ALL_DAY, 4: bytes(5), 5: 0},
        {0: b"short", 1: "Ann", 2: 4271, 3: ALL_DAY, 4: bytes(5), 5: 0},
        {0: bytes(16), 1: "Ann", 2: 4271, 4: bytes(5), 5: 0},
        stored(1, "Ann", 4271) | {0: "sixteen letters."},
        stored(1, "Ann", 4271) | {1: None},
        stored(1, "Ann", 4271) | {2: "4271"},
        stored(1, "Ann", 4271) | {2: 4271.5},
        stored(1, "Ann", -4271),
        stored(1, "Ann", 4271, _7=2**80),
        {0: bytes(16), 1: "Ann", 2: 4271, 3: b"\x00", 4: bytes(5), 5: 0},
        stored(1, "Ann", 4271, _3=list(ALL_DAY)),
        stored(1, "Ann", 4271, _3=ALL_DAY + b"\x00"),
        stored(1, "Ann", 4271, _4=[0] * 5),
        stored(1, "Ann", 4271, _4=bytes(6)),
        stored(1, "Ann", 4271, _4=[0] * 5, _7=1),
        stored(1, "Ann", 4271, _5="0"),
        stored(1, "Ann", 4271, _5=2),
        stored(1, "Ann", 4271, _5=-1),
        stored(1, "Ann", 4271, _5=1.0),
        stored(1, "Ann", 4271, _5=None),
    ],
)
async def test_refuses_a_bad_record(record: Any) -> None:
    with pytest.raises(BleSessionError, match="not valid") as err:
        await (await backend_on(FakeSense(record))).get_access_codes(LOCK)
    assert "4271" not in str(err.value)


@pytest.mark.parametrize("disabled", [False, True, 0, 1])
async def test_reads_the_disabled_flag(disabled: Any) -> None:
    lock = FakeSense(stored(1, "Ann", 42, _5=disabled))
    (code,) = await (await backend_on(lock)).get_access_codes(LOCK)
    assert code.disabled is bool(disabled)


async def test_stops_when_the_lock_repeats_a_code() -> None:
    lock = FakeSense(stored(1, "Ann", 42), stored(1, "Ann", 42))
    with pytest.raises(BleSessionError, match="two times"):
        await (await backend_on(lock)).get_access_codes(LOCK)


@pytest.mark.parametrize(
    "schedule",
    [
        None,
        WEEKDAYS,
        MultiRecurringSchedule(WEEKDAYS, SUNDAY),
        MultiRecurringSchedule(RecurringSchedule(), SUNDAY),
    ],
)
async def test_add(schedule: Any) -> None:
    lock = FakeSense(stored(1, "Ann", 42))
    ble = await backend_on(lock)
    added = await ble.add_access_code(
        LOCK, NewAccessCode("Bob", "0123", schedule, notify_on_use=True, disabled=True)
    )
    assert (added.name, added.code, added.schedule) == ("Bob", "0123", schedule)
    assert added.disabled
    assert not added.notify_on_use
    assert (await ble.get_access_codes(LOCK))[1] == added
    assert lock.changes == [0]


async def test_add_sends_the_record_of_the_app() -> None:
    lock = FakeSense()
    added = await (await backend_on(lock)).add_access_code(
        LOCK, NewAccessCode("Bob", "0123")
    )
    assert lock.records == [
        {
            0: uuid.UUID(added.access_code_id).bytes,
            1: "Bob",
            2: 123,
            3: ALL_DAY,
            4: bytes(5),
            5: 0,
        }
    ]


@pytest.mark.parametrize(
    ("digits", "message"),
    [("12345", "4 digits"), ("0042", "same digits"), ("12ab", "only the digits")],
)
async def test_add_refuses_bad_digits(digits: str, message: str) -> None:
    lock = FakeSense(stored(1, "Ann", 42))
    with pytest.raises(InvalidCodeError, match=message):
        await (await backend_on(lock)).add_access_code(
            LOCK, NewAccessCode("Bob", digits)
        )
    assert lock.changes == []


async def test_add_refuses_a_name_that_the_lock_would_cut() -> None:
    lock = FakeSense()
    ble = await backend_on(lock)
    # The limit is in bytes, and "ë" has two.
    with pytest.raises(InvalidCodeError, match="48 bytes"):
        await ble.add_access_code(LOCK, NewAccessCode("ë" + "x" * 47, "0123"))
    assert lock.changes == []
    assert (
        await ble.add_access_code(LOCK, NewAccessCode("ë" + "x" * 46, "0123"))
    ).code == "0123"


async def test_add_refuses_a_temporary_code() -> None:
    lock = FakeSense()
    with pytest.raises(InvalidCodeError, match="temporary"):
        await (await backend_on(lock)).add_access_code(
            LOCK, NewAccessCode("Bob", "0123", WEEKEND)
        )
    assert lock.changes == []


@pytest.mark.parametrize(
    "bad",
    [
        RecurringSchedule(start_hour=24),
        RecurringSchedule(end_hour=99),
        RecurringSchedule(end_hour=300),
        RecurringSchedule(start_minute=60),
        RecurringSchedule(end_minute=-1),
    ],
)
@pytest.mark.parametrize("second", [False, True])
async def test_add_refuses_a_time_that_does_not_exist(bad: Any, second: bool) -> None:
    lock = FakeSense()
    schedule = MultiRecurringSchedule(SUNDAY, bad) if second else bad
    with pytest.raises(InvalidCodeError, match="time"):
        await (await backend_on(lock)).add_access_code(
            LOCK, NewAccessCode("Bob", "0123", schedule)
        )
    assert lock.changes == []


async def test_delete_uses_the_digits_that_the_lock_has_now() -> None:
    lock = FakeSense(stored(1, "Ann", 42), stored(2, "Bob", 9876))
    ble = await backend_on(lock)
    old = (await ble.get_access_codes(LOCK))[0]
    # Ann gets new digits, and Bob gets the digits that Ann had.
    lock.records = [stored(1, "Ann", 1111), stored(2, "Bob", 42)]
    await ble.delete_access_code(old)
    assert lock.records == [stored(2, "Bob", 42)]


async def test_delete_refuses_digits_that_two_codes_have() -> None:
    lock = FakeSense(stored(1, "Ann", 42), stored(2, "Bob", 42))
    ble = await backend_on(lock)
    ann = (await ble.get_access_codes(LOCK))[0]
    with pytest.raises(BleSessionError, match="same digits"):
        await ble.delete_access_code(ann)
    assert lock.changes == []


async def test_delete_ignores_a_code_that_is_gone() -> None:
    lock = FakeSense(stored(1, "Ann", 42))
    ble = await backend_on(lock)
    code = (await ble.get_access_codes(LOCK))[0]
    lock.records = [stored(2, "Bob", 42)]
    await ble.delete_access_code(code)
    assert lock.changes == []


async def test_reports_a_change_that_cannot_be_confirmed() -> None:
    lock = FakeSense(stored(1, "Ann", 42))
    lock.fail_reads_after_change = True
    ble = await backend_on(lock)
    with pytest.raises(BleSessionError, match="could not be confirmed"):
        await ble.add_access_code(LOCK, NewAccessCode("Bob", "0123"))


async def test_reports_a_change_that_did_not_happen() -> None:
    lock = FakeSense(stored(1, "Ann", 42))
    lock.ignore_changes = True
    ble = await backend_on(lock)
    ann = (await ble.get_access_codes(LOCK))[0]
    with pytest.raises(BleSessionError, match="not as expected"):
        await ble.add_access_code(LOCK, NewAccessCode("Bob", "0123"))
    with pytest.raises(BleSessionError, match="not as expected"):
        await ble.delete_access_code(ann)
    assert lock.changes == [0, 1]


async def test_a_refused_change_raises_the_error_of_the_lock() -> None:
    lock = FakeSense(stored(1, "Ann", 42))
    lock.refuse_changes = True
    ble = await backend_on(lock)
    ann = (await ble.get_access_codes(LOCK))[0]
    with pytest.raises(UWeaveError):
        await ble.add_access_code(LOCK, NewAccessCode("Bob", "0123"))
    with pytest.raises(UWeaveError):
        await ble.delete_access_code(ann)
    assert lock.changes == [0, 1]
