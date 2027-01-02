"""Tests for the access codes of a Sense BE479 over Bluetooth."""

import asyncio
from dataclasses import replace
from datetime import datetime
from typing import Any
from unittest import mock
import uuid

import cbor2
import pytest

from pyschlage.aio import AccessCode, Lock, NewAccessCode
from pyschlage.ble import BleBackend, Session, uweave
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


# FakeSense sends this as the first byte of "ë", as a BE479 does when it cuts a
# name inside that character.
CUT = "\x1a"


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


# The reply of a BE479 when you delete digits that no code has.
NOT_FOUND = {2: 2, 17: {4: 2, 18: {4: 2563, 5: ""}}}

# The reply of a BE479 when you read a code and it has none.
NO_CODES = {2: 4, 17: {4: 2, 18: {4: 2567, 5: ""}}}


class FakeSense(FakeLock):
    """A lock that stores access codes and has one read position.

    The replies have the same form as the replies of a BE479CEN619 with firmware
    4.31.0.
    """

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
        if (
            failed
            or result is NOT_FOUND
            or (self.refuse_changes and params[1] in (0, 1))
        ):
            return NOT_FOUND
        if result is NO_CODES:
            return NO_CODES
        return {2: 3, 17: {4: 0, 17: result}}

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
                if all(r[2] != params[2][2] for r in self.records):
                    return NOT_FOUND
                if not self.ignore_changes:
                    self.records = [r for r in self.records if r[2] != params[2][2]]
        # A real BE479 replies to a change with its state.
        return {0: 1, 12: 0, 14: 0, 17: 1, 20: "004.031.000"}

    def _next(self) -> Any:
        if not self.records:
            return NO_CODES
        record = self.records[self.position]
        if not isinstance(record, dict):
            return record
        self.position += 1
        return {10: int(self.position < len(self.records))} | record

    def _encrypt(self, record: bytes) -> bytes:
        # cbor2 cannot encode text that is not valid UTF-8, so change it here.
        return super()._encrypt(record.replace(b"x" + CUT.encode(), b"x\xc3"))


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


async def test_reads_a_lock_without_codes() -> None:
    assert await (await backend_on(FakeSense())).get_access_codes(LOCK) == []


async def test_adds_the_first_code_and_deletes_the_last() -> None:
    ble = await backend_on(FakeSense())
    added = await ble.add_access_code(LOCK, NewAccessCode("Ann", "0042"))
    assert await ble.get_access_codes(LOCK) == [added]
    await ble.delete_access_code(added)
    assert await ble.get_access_codes(LOCK) == []


async def test_a_list_that_stops_early_is_not_an_empty_lock() -> None:
    lock = FakeSense(stored(1, "Ann", 42, _10=1))
    ble = await backend_on(lock)
    replies = [lock.records[0], NO_CODES]
    with (
        mock.patch.object(lock, "_next", side_effect=replies),
        pytest.raises(UWeaveError, match="2567"),
    ):
        await ble.get_access_codes(LOCK)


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
        {},
        {4: 0},
        {10: 0},
        {10: 1},
        {3: ALL_DAY, 4: bytes(5), 5: 0},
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


async def test_delete_finds_an_id_in_a_different_format() -> None:
    lock = FakeSense(stored(0xABC, "Ann", 42))
    ble = await backend_on(lock)
    (ann,) = await ble.get_access_codes(LOCK)
    await ble.delete_access_code(
        replace(ann, access_code_id=ann.access_code_id.upper())
    )
    assert lock.records == []


@pytest.mark.parametrize("code_id", ["", "ann", None])
async def test_delete_refuses_a_code_without_an_id(code_id: Any) -> None:
    lock = FakeSense(stored(1, "Ann", 42))
    ble = await backend_on(lock)
    (ann,) = await ble.get_access_codes(LOCK)
    with pytest.raises(InvalidCodeError, match="valid ID"):
        await ble.delete_access_code(replace(ann, access_code_id=code_id))
    assert lock.changes == []


async def test_two_backends_on_one_session_take_turns() -> None:
    lock = FakeSense(*(stored(n, f"Code {n}", n) for n in range(1, 7)))
    sess = await opened(lock)
    first, second = await asyncio.gather(
        BleBackend(sess, USER_ID).get_access_codes(LOCK),
        BleBackend(sess, USER_ID).get_access_codes(LOCK),
    )
    assert first == second
    assert len(first) == 6


@pytest.mark.parametrize("spare", [-1, 0])
@pytest.mark.parametrize("count", [1, 3])
@pytest.mark.parametrize("change", ["add", "delete"])
async def test_changes_only_what_it_can_confirm(
    change: str, count: int, spare: int
) -> None:
    lock = FakeSense(*(stored(n, f"Code {n}", n) for n in range(1, count + 1)))
    sess = await opened(lock)
    ble = BleBackend(sess, USER_ID)
    first = (await ble.get_access_codes(LOCK))[0]
    after = count + 1 if change == "add" else max(count - 1, 1)
    # A read before the change, the change, and a read after it.
    needed = (1 + count) + 1 + (1 + after)
    while sess.records_left > needed + spare:
        await sess.read_trait(uweave.TRAIT_LOCK_DATA, uweave.MODEL_NAME)
    call = (
        ble.add_access_code(LOCK, NewAccessCode("Bob", "9876"))
        if change == "add"
        else ble.delete_access_code(first)
    )
    if spare < 0:
        with pytest.raises(BleSessionError, match="nothing was changed"):
            await call
        assert lock.changes == []
    else:
        await call
        assert sess.records_left == 0
        assert len(lock.changes) == 1


async def test_a_closed_session_has_no_records_left() -> None:
    assert Session(FakeSense()).records_left == 0


async def test_a_name_that_the_lock_cut_does_not_hide_the_codes() -> None:
    lock = FakeSense(stored(1, "Ann", 42), stored(2, "x" * 47 + CUT, 9876))
    ble = await backend_on(lock)
    ann, bob = await ble.get_access_codes(LOCK)
    assert (ann.name, bob.name) == ("Ann", "x" * 47 + "\ufffd")
    await ble.delete_access_code(bob)
    assert lock.records == [stored(1, "Ann", 42)]
