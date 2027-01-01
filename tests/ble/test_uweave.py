"""Tests for the uWeave RPC envelope."""

import re
from typing import Any
from uuid import UUID

import cbor2
import pytest

from pyschlage.ble import uweave
from pyschlage.device import LockState
from pyschlage.exceptions import UWeaveError

USER_ID = "8b1a9953-c461-1296-a827-abf8c47804d7"


class TestUserIdBytes:
    def test_is_sixteen_big_endian_bytes(self) -> None:
        got = uweave.user_id_bytes(USER_ID)
        assert len(got) == 16
        assert got == UUID(USER_ID).bytes
        assert got[:4] == bytes([0x8B, 0x1A, 0x99, 0x53])

    def test_rejects_a_non_uuid(self) -> None:
        with pytest.raises(ValueError):
            uweave.user_id_bytes("not-a-uuid")


class TestEncodeRequest:
    def test_without_params(self) -> None:
        record = uweave.encode_request(uweave.API_LOCK_STATE, 3)
        assert cbor2.loads(record) == {1: 6, 2: 3}

    def test_with_params(self) -> None:
        record = uweave.encode_request(uweave.API_TRAIT, 4, {0: 1})
        assert cbor2.loads(record) == {1: 8, 2: 4, 16: {0: 1}}

    def test_method_ids_are_the_app_s_constants(self) -> None:
        # Key 2 is the method in the API, not a counter, so these values are
        # fixed.
        assert uweave.METHOD_AUTHORIZE == 1
        assert uweave.METHOD_2 == 2
        assert uweave.METHOD_3 == 3
        assert uweave.METHOD_GET == 4
        assert uweave.METHOD_5 == 5
        assert uweave.METHOD_SET == 7


class TestAccessCodeCalls:
    """The ids decide if a call reads, adds or deletes, so pin each one."""

    def test_select(self) -> None:
        assert cbor2.loads(uweave.select_access_codes()) == {
            1: 8,
            2: 3,
            16: {0: 4, 1: 6, 2: {0: 0}},
        }

    def test_read(self) -> None:
        assert cbor2.loads(uweave.read_access_code()) == {1: 8, 2: 4, 16: {0: 4, 1: 5}}

    def test_add(self) -> None:
        assert cbor2.loads(uweave.add_access_code({1: "Ann", 2: 42})) == {
            1: 8,
            2: 3,
            16: {0: 4, 1: 0, 2: {1: "Ann", 2: 42}},
        }

    def test_delete(self) -> None:
        assert cbor2.loads(uweave.delete_access_code(42)) == {
            1: 8,
            2: 2,
            16: {0: 4, 1: 1, 2: {2: 42}},
        }


class TestDecodeResponse:
    def test_matches_the_expected_request_id(self) -> None:
        record = cbor2.dumps({1: 6, 2: 1, 17: {0: 1, 21: 95}})
        assert uweave.decode_response(record, request_id=1) == {0: 1, 21: 95}
        with pytest.raises(UWeaveError, match="unexpected response ID"):
            uweave.decode_response(record, request_id=2)

    def test_returns_the_result(self) -> None:
        record = cbor2.dumps({1: 6, 2: 1, 17: {0: 1, 21: 95}})
        assert uweave.decode_response(record) == {0: 1, 21: 95}

    def test_leaves_a_trait_payload_nested(self) -> None:
        # A trait read puts its payload under a second result key. The caller
        # gets the payload, because a lock-state reply uses a different path.
        record = cbor2.dumps({1: 8, 2: 1, 17: {17: "BE489CEN619"}})
        assert uweave.decode_response(record) == {17: "BE489CEN619"}

    def test_missing_result_is_none(self) -> None:
        assert uweave.decode_response(cbor2.dumps({1: 5, 2: 1})) is None

    def test_raises_on_an_error_map(self) -> None:
        record = cbor2.dumps({1: 8, 2: 1, 3: {4: 42}})
        with pytest.raises(UWeaveError, match="error 42") as caught:
            uweave.decode_response(record)
        assert caught.value.code == 42

    def test_raises_without_an_error_code(self) -> None:
        record = cbor2.dumps({1: 8, 2: 1, 3: {}})
        with pytest.raises(UWeaveError) as caught:
            uweave.decode_response(record)
        assert caught.value.code is None

    def test_raises_when_the_error_is_not_a_map(self) -> None:
        record = cbor2.dumps({1: 8, 2: 1, 3: "broken"})
        with pytest.raises(UWeaveError) as caught:
            uweave.decode_response(record)
        assert caught.value.code is None

    @pytest.mark.parametrize("record", [b"", b"\xa1\x01"])
    def test_raises_when_the_response_is_not_cbor(self, record: bytes) -> None:
        with pytest.raises(UWeaveError, match="not valid CBOR"):
            uweave.decode_response(record)

    def test_raises_when_the_response_is_not_a_map(self) -> None:
        with pytest.raises(UWeaveError, match="not a map"):
            uweave.decode_response(cbor2.dumps([1, 2, 3]))


class TestCommandResult:
    @pytest.mark.parametrize("command", [{17: "x"}, {4: 0, 17: "x"}])
    def test_returns_what_a_finished_command_produced(self, command: Any) -> None:
        assert uweave.command_result(command) == "x"

    @pytest.mark.parametrize("result", [None, 95, {}, {12: 1}])
    def test_passes_through_what_is_not_a_command(self, result: Any) -> None:
        assert uweave.command_result(result) == result

    @pytest.mark.parametrize("command", [{4: 2, 18: {4: 5}}, {18: {4: 5}}])
    def test_raises_on_a_failed_command(self, command: Any) -> None:
        with pytest.raises(UWeaveError, match="command error 5") as caught:
            uweave.command_result(command)
        assert caught.value.code == 5

    @pytest.mark.parametrize("state", [1, 2, 3, 4])
    def test_raises_on_any_state_but_done(self, state: int) -> None:
        with pytest.raises(UWeaveError, match=f"state {state}") as caught:
            uweave.command_result({4: state})
        assert caught.value.code is None


class TestAuthorizeCat:
    def test_matches_the_documented_record(self) -> None:
        record = uweave.authorize_cat(b"\xca\xfe")
        assert cbor2.loads(record) == {1: 5, 2: 1, 16: {0: 2, 1: 0, 2: b"\xca\xfe"}}

    def test_keeps_the_bytes_real_locks_accepted(self) -> None:
        # This also checks key order. A comparison of decoded maps would not.
        record = uweave.authorize_cat(b"\xca\xfe")
        assert record.hex() == "a30105020110a3000201000242cafe"

    def test_is_the_same_record_every_time(self) -> None:
        # Each call gives the same bytes, because the envelope has no counter.
        first = uweave.authorize_cat(b"\xca\xfe")
        assert first == uweave.authorize_cat(b"\xca\xfe")


class TestLockState:
    def test_request_has_no_params(self) -> None:
        record = uweave.read_lock_state()
        assert cbor2.loads(record) == {1: 6, 2: 3}

    def test_method_is_scoped_to_its_api(self) -> None:
        # 3 reads the lock state under API 6. Under API 8 it does other things.
        assert uweave.METHOD_READ_LOCK_STATE == uweave.METHOD_3 == 3

    def test_every_level_is_a_map(self) -> None:
        # Not arrays. The app uses five Map.get(UnsignedInteger) calls, and in
        # the CBOR library of the app, only maps have get.
        report = {uweave.REPORT_BATTERY_LEVEL: 42}
        assert uweave.lock_state_report({1: {0: {0: {1: report}}}}) == report

    @pytest.mark.parametrize(
        ("result", "message"),
        [
            (None, "NoneType at result, expected a map"),
            ({}, "no key 1 at result"),
            ({1: {}}, "no key 0 at result[1]"),
            ({1: {0: {}}}, "no key 0 at result[1][0]"),
            ({1: {0: {0: {}}}}, "no key 1 at result[1][0][0]"),
        ],
    )
    def test_names_the_level_that_did_not_fit(
        self, result: object, message: str
    ) -> None:
        with pytest.raises(UWeaveError, match=re.escape(message)):
            uweave.lock_state_report(result)

    def test_rejects_an_array_level(self) -> None:
        # An array where a map should be means that the path is wrong. We do
        # not accept it.
        with pytest.raises(UWeaveError, match=re.escape("list at result[1]")):
            uweave.lock_state_report({1: [[{1: "report"}]]})

    def test_rejects_a_trait_shaped_reply(self) -> None:
        with pytest.raises(UWeaveError, match="no key 1 at result"):
            uweave.lock_state_report({17: {17: "a trait reply"}})

    def test_no_report_key_can_satisfy_the_first_lookup(self) -> None:
        # No report key is 1. Thus, a report cannot look like the top of the
        # path. If a new REPORT_* constant were 1, a report could look like
        # the path, and no error would occur.
        report_keys = {
            value for name, value in vars(uweave).items() if name.startswith("REPORT_")
        }
        assert uweave._LOCK_STATE_REPORT_PATH[0] not in report_keys


class TestTraits:
    def test_read_uses_the_get_method(self) -> None:
        record = uweave.read_trait(uweave.TRAIT_LOCK_DATA, uweave.SERIAL_NUMBER)
        assert cbor2.loads(record) == {1: 8, 2: 4, 16: {0: 1, 1: 4}}

    def test_read_takes_another_method(self) -> None:
        # Single-value reads of the lock config group use METHOD_2.
        record = uweave.read_trait(
            uweave.TRAIT_LOCK_CONFIG,
            uweave.ACCESS_CODE_LENGTH[0],
            uweave.METHOD_2,
        )
        assert cbor2.loads(record) == {1: 8, 2: 2, 16: {0: 5, 1: 15}}

    def test_write_uses_the_set_method(self) -> None:
        record = uweave.write_trait(
            uweave.TRAIT_LOCK_CONFIG, uweave.BEEPER_ENABLED[1], 1, USER_ID
        )
        assert cbor2.loads(record) == {
            1: 8,
            2: 7,
            16: {0: 5, 1: 2, 2: {0: 1, 1: UUID(USER_ID).bytes}},
        }

    def test_access_codes_are_their_own_trait(self) -> None:
        assert uweave.TRAIT_ACCESS_CODE == 4

    def test_operating_mode_breaks_the_getter_minus_one_rule(self) -> None:
        read, write = uweave.OPERATING_MODE
        assert (read, write) == (27, 23)
        assert write != read - 1
        assert uweave.OPERATING_MODE_SIMULTANEOUS_WRITE == 26
        assert uweave.OPERATING_MODE_SENSE_PRO_WRITE == 27

    def test_config_setters_are_one_below_their_getter(self) -> None:
        for read, write in (
            uweave.BEEPER_ENABLED,
            uweave.AUTO_LOCK_TIME,
            uweave.ALARM_SELECTION,
            uweave.ALARM_SENSITIVITY,
            uweave.LOCK_AND_LEAVE_ENABLED,
            uweave.TIMEZONE,
        ):
            assert read is not None and write is not None
            assert write == read - 1


class TestSetLocked:
    def test_lock(self) -> None:
        record = uweave.set_locked(True, USER_ID)
        params = cbor2.loads(record)[16]
        assert params[0] == uweave.TRAIT_LOCK_DATA
        assert params[1] == uweave.LOCK_STATE_WRITE
        assert params[2][0] == LockState.LOCKED

    def test_unlock(self) -> None:
        record = uweave.set_locked(False, USER_ID)
        assert cbor2.loads(record)[16][2][0] == LockState.UNLOCKED

    def test_value_is_a_plain_int(self) -> None:
        # cbor2 encodes an IntEnum as its int. But we send a plain int, so the
        # record does not depend on this.
        value = cbor2.loads(uweave.set_locked(True, USER_ID))[16][2][0]
        assert type(value) is int

    def test_ordinal_and_value_coincide(self) -> None:
        # The app sends the ordinal of the enum. The ordinals are equal to the
        # values only because the app declares INVALID last. This test checks
        # the two values that the library sends.
        assert int(LockState.UNLOCKED) == 0
        assert int(LockState.LOCKED) == 1
