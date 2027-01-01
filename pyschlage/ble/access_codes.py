"""Access codes of a Sense BE479 over Bluetooth LE.

The Schlage app uses these calls only on a BE479. On other models, similar
calls added codes or deleted all codes. Thus, :class:`SenseAccessCodes` asks
the lock for its model before it does anything else.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
import uuid

from .. import payload
from ..aio.code import AccessCode, NewAccessCode
from ..code import MultiRecurringSchedule, RecurringSchedule, TemporarySchedule
from ..exceptions import BleSessionError, InvalidCodeError, UWeaveError
from . import uweave
from .session import Session

_MODEL = "BE479"
_DEVICE_TYPE = "be479"

# The lock drops the rest of a longer name.
_MAX_NAME_BYTES = 48

_NO_SCHEDULE = bytes(5)

_RECORD_KEYS = {uweave.CODE_ID, uweave.CODE_NAME, uweave.CODE_VALUE}


def _schedule_to_bytes(schedule: dict[str, Any]) -> bytes:
    """Returns the five bytes that the lock stores for a recurring schedule."""
    return bytes(
        (
            schedule["startHour"],
            schedule["startMinute"],
            schedule["endHour"],
            schedule["endMinute"],
            int(schedule["daysOfWeek"], 16),
        )
    )


def _schedule_from_bytes(value: bytes) -> payload.RecurringScheduleJson:
    """Returns the JSON dict of a recurring schedule that the lock stores."""
    start_hour, start_minute, end_hour, end_minute, days = value
    return {
        "daysOfWeek": f"{days:02X}",
        "startHour": start_hour,
        "startMinute": start_minute,
        "endHour": end_hour,
        "endMinute": end_minute,
    }


def _to_record(json: dict[str, Any]) -> dict[int, Any]:
    """Maps the JSON dict of an access code to the record that the lock stores."""
    record = {
        uweave.CODE_ID: uuid.UUID(json["accesscodeId"]).bytes,
        uweave.CODE_NAME: json["friendlyName"],
        uweave.CODE_VALUE: json["accessCode"],
        uweave.CODE_SCHEDULE_1: _schedule_to_bytes(json["schedule1"]),
        uweave.CODE_SCHEDULE_2: _NO_SCHEDULE,
        uweave.CODE_DISABLED: json["disabled"],
    }
    if "schedule2" in json:
        record[uweave.CODE_SCHEDULE_2] = _schedule_to_bytes(json["schedule2"])
    return record


def _from_record(record: dict[int, Any], length: int, device_id: str) -> AccessCode:
    """Maps a record that the lock stores to an access code."""
    activation, expiration = uweave.CODE_ALWAYS
    try:
        code_id = record[uweave.CODE_ID]
        name = record[uweave.CODE_NAME]
        value = record[uweave.CODE_VALUE]
        if not (
            isinstance(code_id, bytes)
            and isinstance(name, str)
            and type(value) is int
            and value >= 0
        ):
            raise TypeError("a field has the wrong type")
        json = {
            "accesscodeId": str(uuid.UUID(bytes=code_id)),
            "friendlyName": name,
            "accessCode": value,
            "accessCodeLength": length,
            "disabled": record[uweave.CODE_DISABLED],
            "activationSecs": record.get(uweave.CODE_ACTIVATION, activation),
            "expirationSecs": record.get(uweave.CODE_EXPIRATION, expiration),
            "schedule1": _schedule_from_bytes(record[uweave.CODE_SCHEDULE_1]),
        }
        code = AccessCode.from_json(json, device_id=device_id, device_type=_DEVICE_TYPE)
        schedule2 = record[uweave.CODE_SCHEDULE_2]
        if schedule2 == _NO_SCHEDULE or isinstance(code.schedule, TemporarySchedule):
            return code
        # from_json() returns None for a schedule that is always on, but a second
        # schedule needs a first one.
        first, second = (
            RecurringSchedule.from_json(schedule) or RecurringSchedule()
            for schedule in (json["schedule1"], _schedule_from_bytes(schedule2))
        )
        return replace(code, schedule=MultiRecurringSchedule(first, second))
    except (KeyError, OverflowError, TypeError, ValueError) as ex:
        # The record holds the digits of a code. Keep it out of the message.
        raise BleSessionError("the lock sent an access code that is not valid") from ex


class SenseAccessCodes:
    """Manages the access codes of a Sense BE479 over Bluetooth.

    A locally paired Sense has no cloud service to manage its codes.

    The lock does not store :attr:`~pyschlage.aio.AccessCode.notify_on_use`.
    Codes that this class returns always have it set to False.

    Use one instance for each session. The lock keeps one read position, so
    two reads at the same time would each get only some of the codes.

    A session can send only 255 records, and each read of the codes uses one
    for each code. Thus, open a new session regularly.

    If the connection fails during :meth:`add` or :meth:`delete`, the lock can
    have made the change. Open a new session and call :meth:`get_all` to see.
    """

    def __init__(self, session: Session, device_id: str) -> None:
        """Initializes a SenseAccessCodes.

        :param session: An open session with the lock.
        :type session: pyschlage.ble.Session
        :param device_id: The ID to put in the access codes.
        :type device_id: str
        """
        self._session = session
        self._device_id = device_id
        self._length: int | None = None
        self._turn = asyncio.Lock()

    async def get_all(self) -> list[AccessCode]:
        """Reads all access codes from the lock.

        :rtype: list[pyschlage.aio.AccessCode]
        :raise pyschlage.exceptions.BleSessionError: When the session is not
            open, the lock is not a BE479, or a record is not valid.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        async with self._turn:
            return list((await self._read(await self._code_length())).values())

    async def add(self, code: NewAccessCode) -> AccessCode:
        """Adds an access code, then reads the codes again to confirm it.

        :param code: The access code to add.
        :type code: pyschlage.aio.NewAccessCode
        :rtype: pyschlage.aio.AccessCode
        :raise pyschlage.exceptions.InvalidCodeError: When the code is not
            digits only, does not have the number of digits that the lock
            uses, or has the same digits as another code. Also when the
            name is longer than 48 bytes in UTF-8, or the schedule is a
            :class:`~pyschlage.code.TemporarySchedule`.
        :raise pyschlage.exceptions.BleSessionError: When the session is not
            open or the connection fails, the lock is not a BE479, or the lock
            accepted the code but it could not be confirmed.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        if isinstance(code.schedule, TemporarySchedule):
            # A BE479 accepts the dates but does not keep them. The code could
            # then work at all times.
            raise InvalidCodeError("A Sense BE479 does not support temporary codes")
        if len(code.name.encode()) > _MAX_NAME_BYTES:
            raise InvalidCodeError(f"Name must be at most {_MAX_NAME_BYTES} bytes long")
        json = code.to_json() | {"accesscodeId": str(uuid.uuid4())}
        record = _to_record(json)
        async with self._turn:
            length = await self._code_length()
            if len(code.code) != length:
                raise InvalidCodeError(f"Access code must be {length} digits long")
            codes = await self._read(length)
            # The lock deletes a code by its digits, so they must be unique.
            if any(existing.code == code.code for existing in codes.values()):
                raise InvalidCodeError("Another access code has the same digits")
            added = _from_record(record, length, self._device_id)
            await self._session.call(uweave.add_access_code(record))
            await self._confirm(codes | {added.access_code_id: added}, length)
        return added

    async def delete(self, code: AccessCode) -> None:
        """Deletes an access code, then reads the codes again to confirm it.

        The lock deletes a code by its digits. Thus, this method first reads
        the digits that the code has now. If the lock does not have the code,
        this method does nothing.

        :param code: The access code to delete.
        :type code: pyschlage.aio.AccessCode
        :raise pyschlage.exceptions.BleSessionError: When the session is not
            open or the connection fails, the lock is not a BE479, another
            code has the same digits, or the lock accepted the command but it
            could not be confirmed.
        :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure.
        """
        async with self._turn:
            length = await self._code_length()
            codes = await self._read(length)
            current = codes.pop(code.access_code_id, None)
            if current is None:
                return
            if any(other.code == current.code for other in codes.values()):
                raise BleSessionError("another access code has the same digits")
            await self._session.call(uweave.delete_access_code(int(current.code)))
            await self._confirm(codes, length)

    async def _code_length(self) -> int:
        """Returns the length of the codes, after a check of the lock's model."""
        if self._length is None:
            model = await self._session.read_trait(
                uweave.TRAIT_LOCK_DATA, uweave.MODEL_NAME
            )
            if not isinstance(model, str) or not model.startswith(_MODEL):
                raise BleSessionError(
                    f"access codes over Bluetooth need a {_MODEL}, not {model!r}"
                )
            length = await self._session.read_trait(
                uweave.TRAIT_LOCK_CONFIG, uweave.ACCESS_CODE_LENGTH[0], uweave.METHOD_2
            )
            if not isinstance(length, int) or length < 1:
                raise BleSessionError(f"the lock sent a code length of {length!r}")
            self._length = length
        return self._length

    async def _read(self, length: int) -> dict[str, AccessCode]:
        """Reads all access codes, keyed by ID."""
        # The reply does not tell if there are codes to read. Ignore it.
        await self._session.call(uweave.select_access_codes())
        codes: dict[str, AccessCode] = {}
        more = True
        while more:
            record = await self._session.call(uweave.read_access_code())
            if not isinstance(record, dict):
                raise BleSessionError("the lock sent an access code that is not valid")
            more = bool(record.get(uweave.CODE_MORE))
            if not codes and not more and _RECORD_KEYS.isdisjoint(record):
                # A lock with no codes sends a map that is not a record.
                break
            code = _from_record(record, length, self._device_id)
            if code.access_code_id in codes:
                raise BleSessionError("the lock sent the same access code two times")
            codes[code.access_code_id] = code
        return codes

    async def _confirm(self, expected: dict[str, AccessCode], length: int) -> None:
        """Makes sure that the lock has the expected access codes."""
        try:
            codes = await self._read(length)
        except (BleSessionError, UWeaveError) as ex:
            raise BleSessionError(
                "the lock accepted the change, but it could not be confirmed"
            ) from ex
        if codes != expected:
            raise BleSessionError(
                "the lock accepted the change, but its access codes are not as expected"
            )
