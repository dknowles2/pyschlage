"""The uWeave RPC envelope.

A record is a CBOR map with small integer keys. The keys hold the API to
call, the method in that API, and the params or the result. If the call
fails, the record holds an error map and no result.

See :mod:`pyschlage.ble.commissioning` for pairing and ownership calls.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any
from uuid import UUID

import cbor2

from ..device import LockState
from ..exceptions import UWeaveError

API_ID = 1
"""Envelope key holding the id of the API being called."""

METHOD_ID = 2
"""Envelope key holding what this package calls the method.

libuweave calls this key the request id. The lock sends the same value back
in its reply. Thus, the lock probably ignores this value, and the trait and
attribute decide what a call does. We did not prove this, but it agrees with
what we saw on :data:`TRAIT_ACCESS_CODE`, where a "get" added a code.

The app uses one fixed value for each operation. It does not count up. This
package sends the same fixed values.
"""

ERROR = 3
"""Envelope key holding the error map, present only on a failure."""

ERROR_CODE = 4
"""Key of the error code, inside the error map."""

PARAMS = 16
"""Envelope key holding the call's params."""

RESULT = 17
"""Envelope key holding the call's result.

:data:`REPORT_OPERATING_MODE` also has the value ``17``. Thus, a rule such as
"use key 17 if it is there" is not always correct. See
:meth:`pyschlage.ble.session.Session.call` for why the rule is safe for the
replies that this library reads.
"""

COMMAND_STATE = 4
"""Key of a command's state, inside the result of an :data:`API_TRAIT` call."""

COMMAND_DONE = 0
"""The :data:`COMMAND_STATE` of a command that ran and succeeded.

libuweave also has these states: 1 in progress, 2 error, 3 queued, and 4
cancelled.
"""

COMMAND_ERROR = 18
"""Key of a failed command's error map, beside :data:`COMMAND_STATE`."""

API_AUTHORIZATION = 5
"""API that authorizes a session with a CAT."""

API_LOCK_STATE = 6
"""API that reads a lock's current state.

This is the only reply that does not put its payload at ``[17][17]``. The
report is in :data:`RESULT`, but four map levels down. Thus,
:meth:`pyschlage.ble.session.Session.call` cannot get it, and
:func:`lock_state_report` gets it instead.
"""

API_TRAIT = 8
"""API that reads and writes a trait's attributes."""


class AuthMode(IntEnum):
    """Where the tokens that authorize a session came from."""

    PAIRING = 1
    """The lock, for the CAT that it issued when it was paired locally.

    Use this mode only to claim ownership. We tested it on a Sense BE479.
    """

    TOKEN = 2
    """The cloud service, or the ownership claim of a locally paired lock."""


METHOD_AUTHORIZE = 1
"""Method that authorizes a session."""

# Methods 2, 3 and 5 do different things on different traits, so they have no
# names. Their old names were METHOD_ADD, METHOD_UPDATE and METHOD_LIST. These
# names came from traits other than TRAIT_ACCESS_CODE. On that trait, all
# three names are dangerously wrong: 2 deletes a code, 3 adds or overwrites a
# code, and 5 deletes all codes on the lock. A name that is correct on one
# trait and dangerous on another is worse than a number. The name goes where
# the constant goes, but a warning stays where it was written.

METHOD_2 = 2
"""Method id 2. What it does depends on the trait.

On :data:`TRAIT_LOCK_CONFIG` it reads a single value. On
:data:`TRAIT_ACCESS_CODE` it deletes the access code that has the given value.
Do not send it to a trait where nobody has seen it used.
"""

METHOD_3 = 3
"""Method id 3. What it does depends on the trait.

On :data:`TRAIT_ACCESS_CODE` it adds a code, overwrites a code, or selects a
code to read. Only the attribute decides which. Under :data:`API_LOCK_STATE`
the same id reads the lock state (:data:`METHOD_READ_LOCK_STATE`).
"""

METHOD_GET = 4
"""Method that reads an attribute of a trait, on all traits except one.

On :data:`TRAIT_ACCESS_CODE` only the attribute decides what a call does. This
id reads a code with attribute 5, but on two locks it added a code with
attribute 0. On each other trait where we sent it intentionally, it read the
attribute. That does not prove that it reads on all traits.
"""

METHOD_5 = 5
"""Method id 5. What it does depends on the trait.

On :data:`TRAIT_ACCESS_CODE` with attribute 2 it deletes all access codes on
the lock. It does not ask for confirmation, and you cannot undo it.
"""

METHOD_SET = 7
"""Method that writes a trait's attribute.

This id and :data:`METHOD_GET` are the only ids that seem to do the same thing
on all the traits we saw.
"""

METHOD_READ_LOCK_STATE = 3
"""Method that reads the lock state, under :data:`API_LOCK_STATE`.

Each API has its own method ids. Thus, this is not :data:`METHOD_3`, although
the two have the same number.
"""

TRAIT_LOCK_DATA = 1
"""Trait holding a lock's identity, firmware, time and bolt state."""

TRAIT_ACCESS_CODE = 4
"""Trait holding a lock's access codes and credentials.

The calls that this module builds for this trait are only for a BE479. Use them
through :class:`pyschlage.ble.BleBackend`, which checks the model. Do not add
more unless you have a good reason.

.. danger::

   Do not try different ids to find how to read this trait. We tried this.
   The lock sent replies that looked like normal replies. But the calls added
   an access code to two locks and deleted all codes on one lock. We only
   found this in the lock's event log, because all the replies looked like
   reads.

   ``METHOD_GET`` does not make a call a read on this trait. Both added codes
   occurred after that method with attribute 0. These are the calls from the Android
   app. Know them, and do not send them to other models:

   .. code-block:: text

      delete every code  {1: 8, 2: 5, 16: {0: 4, 1: 2}}
      delete one code    {1: 8, 2: 2, 16: {0: 4, 1: 1, 2: {2: <code>}}}
      add a code         {1: 8, 2: 3, 16: {0: 4, 1: 0, 2: {...}}}
      overwrite a code   {1: 8, 2: 3, 16: {0: 4, 1: 4, 2: {...}}}

   To delete one code, you send the value of the code, not its UUID. If the
   value is out of date, the call deletes the code that has that value now.

On all other models, only the cloud service manages access codes.
:class:`pyschlage.aio.LockBackend` has only the operations that all backends can
do. Access codes are not one of them.
"""

TRAIT_LOCK_CONFIG = 5
"""Trait holding a lock's configurable settings."""

TRAIT_ACCESS_POINT = 6
"""Trait holding the WiFi access point parameters."""

# Attributes of TRAIT_LOCK_DATA. You can read or write each one, not both.
LOCK_STATE_WRITE = 0
MANUFACTURER_NAME = 2
MODEL_NAME = 3
SERIAL_NUMBER = 4
FIRMWARE_VERSION = 5
CURRENT_TIME_WRITE = 6
CURRENT_TIME = 7
BATTERY_LEVEL = 12
EXTENDED_FIRMWARE_VERSIONS = 15

# Attributes of TRAIT_LOCK_CONFIG, as (read, write) pairs. The write
# attribute is always the read attribute minus one.
BEEPER_ENABLED = (3, 2)
AUTO_LOCK_TIME = (5, 4)
ALARM_SELECTION = (9, 8)
ALARM_SENSITIVITY = (11, 10)
LOCK_AND_LEAVE_ENABLED = (13, 12)
ACCESS_CODE_LENGTH = (15, None)
# A BE489WB sends -16 here. If the unit is quarter hours, that is -4 hours,
# which agrees with the location of the lock. But we do not know the unit,
# and the app does not use the value.
TIMEZONE = (21, 20)
MAX_USER_CODES = (None, 28)
# Operating mode does not follow the "read minus one" rule. The write id
# depends on the request: 23 sets the mode, 26 enables simultaneous mode, and
# a Sense Pro uses 27.
OPERATING_MODE = (27, 23)
OPERATING_MODE_SIMULTANEOUS_WRITE = 26
OPERATING_MODE_SENSE_PRO_WRITE = 27

# Attributes of TRAIT_ACCESS_CODE. The attribute selects the operation, and the
# method does not protect you. Attribute 2 deletes all codes, so it has no name.
_ACCESS_CODE_ADD = 0
_ACCESS_CODE_DELETE = 1
_ACCESS_CODE_READ = 5
_ACCESS_CODE_SELECT = 6

# Keys of an access code record.
CODE_ID = 0
CODE_NAME = 1
CODE_VALUE = 2
CODE_SCHEDULE_1 = 3
CODE_SCHEDULE_2 = 4
CODE_DISABLED = 5
CODE_ACTIVATION = 6
CODE_EXPIRATION = 7
CODE_MORE = 10

# A BE479 with no access codes sends this error when you read one.
ERROR_NO_ACCESS_CODES = 2567

CODE_ALWAYS = (0, 0xFFFFFFFF)
"""The activation and expiration of an access code that has no dates."""

# Keys of a lock-state report. A trait read puts its payload one level below
# RESULT. A lock-state report uses a different path (see
# _LOCK_STATE_REPORT_PATH).
REPORT_LOCK_STATE = 0
REPORT_BATTERY_STATE = 12
REPORT_ALARM_SELECTION = 14
REPORT_OPERATING_MODE = 17  # Same number as RESULT; see its docstring.
REPORT_BATTERY_LEVEL = 21
REPORT_DOOR_STATE = 25
REPORT_DUAL_DOOR_PAIRING = 128
REPORT_DUAL_DOOR_MAC = 129
REPORT_DUAL_DOOR_CONFIG = 130

# Real locks also send keys that are not in the list above. The app does not
# read these keys, so the app does not tell us what they mean. We do not map
# them, because a map would be a guess.
#
#   BE489WB  {13: 0, 15: 0, 16: 0, 18: 1, 19: 17, 20: '15.00.01367012'}
#   BE499WB2 {13: 0, 15: 3, 16: 0, 18: 1, 19: 2, 20: '05.00.01300215', 22: 2}
#
# Key 19 is a counter that increases between sessions. The BE489WB sent 17
# and then 18 on two connections a few minutes apart. Nothing else on the
# lock changed. The BE499WB2 had far fewer connections and sent 2 both times.
# Thus, key 19 is a counter, not a fixed value, so it is not a state or a
# mode. We do not know what it counts.
#
# Key 20 is probably the main firmware version. On both locks it is equal to
# the value from trait 1, attribute 5. The app reads the firmware version from
# that attribute and ignores key 20. "Probably" is not sufficient to map it.
#
# Keys 15 and 19 are different on the two models, and only one model sends
# key 22. On each lock, these keys kept the same value on all reads. Thus,
# they probably describe the lock (a capability or a configuration), not its
# current state. Two locks do not tell us more than that.
#
# Neither lock sends key 25. For this reason, the code checks each key and
# does not assume that it is present. This applies also to models that
# possibly have a door sensor.

# The path to the report in a lock-state reply, from the result of the
# envelope. All other replies that this library reads put the payload one
# level down, under RESULT again. This reply puts it four map levels down.
_LOCK_STATE_REPORT_PATH = (1, 0, 0, 1)

# Params of an authorization call.
_AUTH_KIND = 0
_AUTH_ROLE = 1
_AUTH_TOKEN = 2
_AUTH_ROLE_DEFAULT = 0

# Params of a trait call.
_PARAM_TRAIT = 0
_PARAM_ATTRIBUTE = 1
_PARAM_WRITE = 2
_WRITE_VALUE = 0
_WRITE_USER_ID = 1


def user_id_bytes(user_id: str) -> bytes:
    """Returns an account id as the 16 big-endian bytes a write carries.

    :param user_id: The account's UUID, as the cloud service reports it.
    :type user_id: str
    :rtype: bytes
    :raise ValueError: When the id is not a UUID.
    """
    return UUID(user_id).bytes


def encode_request(api_id: int, method_id: int, params: Any = None) -> bytes:
    """Encodes a request record.

    :param api_id: The API to call.
    :type api_id: int
    :param method_id: The method within that API.
    :type method_id: int
    :param params: The call's params, omitted when None.
    :rtype: bytes
    """
    record: dict[int, Any] = {API_ID: api_id, METHOD_ID: method_id}
    if params is not None:
        record[PARAMS] = params
    return cbor2.dumps(record)


def decode_response(record: bytes, *, request_id: int | None = None) -> Any:
    """Decodes a response record and returns its result.

    A trait read puts its payload one level down, under a second
    :data:`RESULT` key. A lock-state reply puts its report at a different
    path. The caller knows which call it made, so the caller gets the payload.

    :param record: The CBOR response record.
    :type record: bytes
    :param request_id: The ID to check in a pairing or ownership reply.
    :type request_id: int or None
    :rtype: Any
    :raise pyschlage.exceptions.UWeaveError: When the lock reports a failure,
        or when the record is not a response.
    """
    try:
        # A BE479 cuts a long name after 48 bytes, possibly inside a character.
        # Without "replace", one such name makes all access codes unreadable.
        response = cbor2.loads(record, str_errors="replace")
    except cbor2.CBORDecodeError as ex:
        raise UWeaveError(f"response is not valid CBOR: {ex}") from ex
    if not isinstance(response, dict):
        raise UWeaveError(f"response is not a map: {type(response).__name__}")
    if request_id is not None and response.get(METHOD_ID) != request_id:
        raise UWeaveError("unexpected response ID")
    if ERROR in response:
        code = _error_code(response[ERROR])
        raise UWeaveError(f"lock reported error {code}", code=code)
    return response.get(RESULT)


def _error_code(error: Any) -> Any:
    """Returns the code in an error map, or None if it holds none."""
    return error.get(ERROR_CODE) if isinstance(error, dict) else None


def command_result(result: Any) -> Any:
    """Returns what a trait call produced, from the result of its envelope.

    The result is an object that has a state. A lock can accept a request, so
    the envelope has no error, and then report in this object that the command
    failed or did not finish.

    A BE479 does this when you read or delete an access code that it does not
    have. If the result has no state, the command is done. If the result is not a command
    object, this function returns it unchanged.

    :param result: The envelope's result, as :func:`decode_response` returns
        it for an :data:`API_TRAIT` call.
    :rtype: Any
    :raise pyschlage.exceptions.UWeaveError: When the command failed or is not
        done.
    """
    if not isinstance(result, dict):
        return result
    if COMMAND_ERROR in result:
        code = _error_code(result[COMMAND_ERROR])
        raise UWeaveError(f"lock reported command error {code}", code=code)
    state = result.get(COMMAND_STATE, COMMAND_DONE)
    if state != COMMAND_DONE:
        raise UWeaveError(f"lock did not complete the command: state {state}")
    return result.get(RESULT, result)


def read_lock_state() -> bytes:
    """Encodes the call that reads a lock's current state.

    The record carries no params at all.

    :rtype: bytes
    """
    return encode_request(API_LOCK_STATE, METHOD_READ_LOCK_STATE)


def _path_to(depth: int) -> str:
    """Names the position a walk down the lock-state path has reached."""
    return "result" + "".join(f"[{k}]" for k in _LOCK_STATE_REPORT_PATH[:depth])


def lock_state_report(result: Any) -> Any:
    """Gets the report from a lock-state reply.

    Each level is a map with unsigned integer keys. No level is an array. The
    app gets the report with five ``Map.get(UnsignedInteger)`` calls. In the
    CBOR library that the app uses, only maps have ``get``, so the app code
    could not compile if a level were an array.

    :param result: The envelope's result, as :func:`decode_response` returns
        it.
    :rtype: Any
    :raise pyschlage.exceptions.UWeaveError: When the reply is not shaped like
        a lock-state reply.
    """
    value = result
    for depth, key in enumerate(_LOCK_STATE_REPORT_PATH):
        if not isinstance(value, dict):
            raise UWeaveError(
                f"lock state reply holds {type(value).__name__} at "
                f"{_path_to(depth)}, expected a map"
            )
        if key not in value:
            raise UWeaveError(f"lock state reply has no key {key} at {_path_to(depth)}")
        value = value[key]
    return value


def authorize_cat(cat: bytes, mode: AuthMode = AuthMode.TOKEN) -> bytes:
    """Encodes the call that authorizes a session with a CAT.

    This is the first encrypted record of a session.

    :param cat: The Cloud Access Token, decoded to bytes.
    :type cat: bytes
    :param mode: Where the token came from.
    :type mode: pyschlage.ble.AuthMode
    :rtype: bytes
    """
    params: dict[int, Any] = {_AUTH_KIND: int(mode)}
    if mode is AuthMode.TOKEN:
        # The app sends this key with a cloud token. schlage-uweave says that
        # the key is deprecated, and does not send it to a paired lock.
        params[_AUTH_ROLE] = _AUTH_ROLE_DEFAULT
    params[_AUTH_TOKEN] = cat
    return encode_request(API_AUTHORIZATION, METHOD_AUTHORIZE, params)


def read_trait(trait: int, attribute: int, method_id: int = METHOD_GET) -> bytes:
    """Encodes a read of one attribute of a trait.

    :param trait: The trait to read, e.g. :data:`TRAIT_LOCK_DATA`.
    :type trait: int
    :param attribute: The attribute of that trait.
    :type attribute: int
    :param method_id: The method to call. Use the default for a trait read.
        For single-value reads of the lock config group, use
        :data:`METHOD_2`.
    :type method_id: int
    :rtype: bytes
    """
    return encode_request(
        API_TRAIT, method_id, {_PARAM_TRAIT: trait, _PARAM_ATTRIBUTE: attribute}
    )


def _access_code_call(method_id: int, attribute: int, value: dict[int, Any]) -> bytes:
    """Encodes a call on :data:`TRAIT_ACCESS_CODE` that has a value."""
    return encode_request(
        API_TRAIT,
        method_id,
        {
            _PARAM_TRAIT: TRAIT_ACCESS_CODE,
            _PARAM_ATTRIBUTE: attribute,
            _PARAM_WRITE: value,
        },
    )


def select_access_codes() -> bytes:
    """Encodes the call that moves the read position to the first access code.

    :rtype: bytes
    """
    return _access_code_call(METHOD_3, _ACCESS_CODE_SELECT, {0: 0})


def read_access_code() -> bytes:
    """Encodes the call that reads an access code and moves to the next one.

    :rtype: bytes
    """
    return read_trait(TRAIT_ACCESS_CODE, _ACCESS_CODE_READ)


def add_access_code(record: dict[int, Any]) -> bytes:
    """Encodes the call that adds an access code.

    :param record: The access code, keyed by the ``CODE_*`` constants.
    :type record: dict[int, Any]
    :rtype: bytes
    """
    return _access_code_call(METHOD_3, _ACCESS_CODE_ADD, record)


def delete_access_code(value: int) -> bytes:
    """Encodes the call that deletes the access code with the given digits.

    :param value: The digits of the code, as a number.
    :type value: int
    :rtype: bytes
    """
    return _access_code_call(METHOD_2, _ACCESS_CODE_DELETE, {CODE_VALUE: value})


def write_trait(
    trait: int, attribute: int, value: Any, user_id: str, method_id: int = METHOD_SET
) -> bytes:
    """Encodes a write of one attribute of a trait.

    :param trait: The trait to write, e.g. :data:`TRAIT_LOCK_DATA`.
    :type trait: int
    :param attribute: The attribute of that trait.
    :type attribute: int
    :param value: The value to write.
    :param user_id: The account making the change, which the lock records.
    :type user_id: str
    :param method_id: The method to call.
    :type method_id: int
    :rtype: bytes
    :raise ValueError: When the user id is not a UUID.
    """
    return encode_request(
        API_TRAIT,
        method_id,
        {
            _PARAM_TRAIT: trait,
            _PARAM_ATTRIBUTE: attribute,
            _PARAM_WRITE: {
                _WRITE_VALUE: value,
                _WRITE_USER_ID: user_id_bytes(user_id),
            },
        },
    )


def set_locked(locked: bool, user_id: str) -> bytes:
    """Encodes the call that locks or unlocks the lock.

    :param locked: True to lock, False to unlock.
    :type locked: bool
    :param user_id: The account making the change, which the lock records.
    :type user_id: str
    :rtype: bytes
    :raise ValueError: When the user id is not a UUID.
    """
    # The app sends the ordinal of its enum. For each state that the app
    # writes, the ordinal is equal to the value. This is because the app
    # declares UNLOCKED(0) to DEADLOCKED(6) in order, and only INVALID(-1) is
    # out of order. Thus, int() sends the correct value. Do not use the
    # declaration order of a different enum to get the number.
    state = LockState.LOCKED if locked else LockState.UNLOCKED
    return write_trait(TRAIT_LOCK_DATA, LOCK_STATE_WRITE, int(state), user_id)
