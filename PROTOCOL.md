# Schlage protocol reference

Developer notes on the protocols `pyschlage` speaks, derived by reverse
engineering the **Schlage Home Android app, version 8.2.0**
(`com.allegion.leopard`, decompiled with `jadx`). This is a reference for
contributors; it is not part of the published API documentation.

Everything below was read out of the app itself, except where the
[Bluetooth LE](#bluetooth-le) section names another source. Where the app and
`pyschlage` disagree, the app is treated as authoritative and the
difference is called out as a gap.

Internally Allegion calls the app "Leopard" and gives each lock platform a
code name (Denali = Encode, Jackalope = Encode Plus, Walton = Sense Pro,
WKD = Arrive, Selene = Gainsborough/Schlage Selene).

## Contents

- [Cloud service](#cloud-service)
  - [Endpoints](#endpoints)
  - [Device type IDs](#device-type-ids)
  - [Model capabilities](#model-capabilities)
  - [Device attributes](#device-attributes)
  - [Enumerations](#enumerations)
  - [Remote commands](#remote-commands)
  - [Access codes](#access-codes)
  - [Credentials (key fobs)](#credentials-key-fobs)
  - [Logs](#logs)
  - [Notifications](#notifications)
  - [Auto-lock times](#auto-lock-times)
  - [Push updates](#push-updates)
- [Bluetooth LE](#bluetooth-le)
  - [GATT profile](#gatt-profile)
  - [Packet framing](#packet-framing)
  - [Session establishment](#session-establishment)
  - [Record encryption](#record-encryption)
  - [RPC envelope](#rpc-envelope)
  - [Traits and attribute IDs](#traits-and-attribute-ids)
  - [Operation sequences](#operation-sequences)
  - [Device discovery](#device-discovery)

## Cloud service

### Endpoints

The app ships an unencrypted JSON config blob in `classes*.dex` naming four
services:

| Name | Base URL | Purpose |
| --- | --- | --- |
| `thinCloud` | `https://api.allegion.yonomi.cloud/v1/` | The main device API. This is what `pyschlage.auth.BASE_URL` points at. |
| `catStar` | `https://catstar.allegion.yonomi.cloud/v1/` | Mints a per-session Cloud Access Token for BLE connections. |
| `payloadService` | `https://factory.allegion.yonomi.cloud/v1/` | "Payload 0" factory provisioning data, used during commissioning. |
| `firmwareService` | `https://api.allegionengage.com/api/` (version `3`) | Firmware manifests. |

Authentication is AWS Cognito SRP against user pool `us-west-2_2zhrVs9d4`
in `us-west-2`, exactly as `pyschlage.auth` implements it. Requests carry
the Cognito access token as `Authorization: Bearer ...` plus a static
`X-Api-Key`. The two `wss` endpoints additionally require
`X-Web-Identity-Token: <Cognito ID token>` — see
[Push updates](#push-updates).

`pyschlage` only talks to `thinCloud`. The other three are unused.

Paths seen in the app's Retrofit interfaces (`{...}` are path params; all
are sent URL-encoded):

```
GET    devices?archetype=lock
GET    devices?devicetypeId=br400
GET    devices?devicetypeId=be479
POST   devices
GET    devices/{deviceId}
PUT    devices/{deviceId}
DELETE devices/{deviceId}
POST   devices/{deviceId}/commands
POST   devices/{deviceId}/commands?async=true
POST   devices/{deviceId}/commands/{commandId}
GET    devices/{deviceId}/logs?limit={n}&sort={asc|desc}
DELETE devices/{deviceId}/logs
GET    devices/{deviceId}/storage/accesscode/?limit={n}
GET    devices/{deviceId}/storage/accesscode/{accessCodeId}
POST   devices/{deviceId}/storage/accesscode
PUT    devices/{deviceId}/storage/accesscode/{accessCodeId}
DELETE devices/{deviceId}/storage/accesscode/
DELETE devices/{deviceId}/storage/accesscode/{accessCodeId}
GET    devices/{deviceId}/storage/fob/?limit={n}
PUT    devices/{deviceId}/users/{userId}
DELETE devices/{deviceId}/users/{userId}
GET    users
GET    users/@me
GET    users/{userId}
GET    notifications
GET    notifications?deviceId={deviceId}
POST   notifications?deviceId={deviceId}
PUT    notifications/{notificationId}
DELETE notifications/{notificationId}
POST   clients
DELETE clients
DELETE clients/{clientId}
GET    wss?deviceId={deviceId}
GET    users/wss
GET    invitations
GET    invitations/{deviceId}
POST   invitations/
DELETE invitations/{inviteId}
POST   catstar/{deviceId}            (catStar base URL)
GET    devices?deviceType=&physicalId=   (payloadService base URL)
```

`limit` is not optional in the app's interfaces: all three list endpoints
that take it — access codes, fobs and logs — declare it as a plain `int`.
For access codes the value is the lock's own capacity
(`attributes.maxUserCodes`) when it reports one, otherwise a per-family
constant: 250 for Arrive, Sense Pro and Selene, 100 for the rest of the
Encode family, 30 for anything else. Fobs are always fetched with 250,
and the log limit comes from a remote-config value. `pyschlage` sends the
same `limit` when fetching access codes (`Lock.max_user_codes` when
reported and positive, otherwise the per-family constant), and omits
`limit` on `Lock.logs()` unless the caller passes one.

Notes on paths `pyschlage` does not use:

- The access-code **storage** endpoints are declared as a full REST CRUD
  surface, but only the list `GET` has a caller in the app. The write
  verbs — `POST`, `PUT`, `DELETE` — are dead code in 8.2.0. Both lock
  families write through `devices/{id}/commands`, which is also what
  `pyschlage` does; the storage `GET` is the one storage verb it uses.

  The two families do not send the same body, though, and only one of the
  two shapes matches `pyschlage`:

  | Family | Builder | `data` |
  | --- | --- | --- |
  | Denali and the rest of the WiFi-mode locks | `RemoteAccessCodeCommand` | a JSON record: `accessCode`, `accessCodeLength`, `friendlyName`, `disabled`, `notificationEnabled`, `activationSecs`, `expirationSecs`, `schedule1`/`schedule2`, and `accesscodeId` on an update |
  | Sense and the legacy path | `RemoteCommand` | `CAT`, `userId`, `accessCodeLength`, and `accessCode` as a **CBOR command blob rendered as a hex string** (`AccessCodeCborCommandFactory.cborCommandForAccessCode`) |

  `AccessCode.to_json()` produces the first shape, so `pyschlage` matches
  the WiFi family and not Sense. Two differences from the app within that
  shape: the app omits `schedule1`/`schedule2` entirely unless the code
  carries one, where `pyschlage` always sends an all-day `schedule1`;
  and its delete sends `{accesscodeId}` alone, where `pyschlage` sends
  the whole record.
- `?async=true` returns an `AsyncRemoteCommandResponse` carrying an `id`;
  the command's progress is then polled with
  `POST devices/{id}/commands/{commandId}`. `pyschlage` only issues
  synchronous commands.
- `GET wss` / `GET users/wss` return `{clientId, wssUri, topics[], message}`
  for the MQTT-over-WebSocket push channel. See
  [Push updates](#push-updates).
- `clients` registers and deregisters the phone itself for push
  notifications, and `notifications` has door-position and battery-life
  variants beside the on-unlock one `pyschlage` uses. Both are phone-app
  concerns with no library equivalent.
- `invitations` and `devices/{id}/users/{userId}` are the sharing surface:
  invite, revoke, change a user's role, remove their access.
  `Lock.users` reads the result and nothing can change it — see #555.

### Device type IDs

`devicetypeId` is a model prefix plus a transport suffix. The app matches
with `contains()`, so suffixed IDs must be handled.

| Prefix | Product | Platform code name | `pyschlage.device.DeviceType` |
| --- | --- | --- | --- |
| `br400` | Wi-Fi Adapter (BR400) | — | `BRIDGE` |
| `be459` | Schlage Arrive (BE459) | WKD, "Wifi Keypad Deadbolt" | `ARRIVE` |
| `be479` | Schlage Sense (BE479) | — | `SENSE` |
| `be489` | Schlage Encode (BE489) | Denali | `ENCODE` |
| `be499` | Schlage Encode Plus (BE499) | Jackalope | `ENCODE_PLUS` |
| `be889` | Schlage Sense Pro (BE889) | Walton | `SENSE_PRO` |
| `fe789` | Schlage Encode Lever (FE789) | — | `ENCODE_LEVER` |
| `gselent` | Gainsborough Selene Entrance (GSELENT) | Selene | `GAINSBOROUGH_SELENE_ENTRANCE` |
| `gselsec` | Gainsborough Selene Secure (GSELSEC) | Selene | `GAINSBOROUGH_SELENE_SECURE` |
| `sselent` | Schlage Selene Entrance (SSELENT) | Selene | `SCHLAGE_SELENE_ENTRANCE` |
| `sselsec` | Schlage Selene Secure (SSELSEC) | Selene | `SCHLAGE_SELENE_SECURE` |

Product names and model numbers are the app's own, from the
`all_product_list_items` array. `be479` and `br400` are not in that list —
Sense and the adapter are no longer offered for new installs. The app
labels `br400` "Wi-Fi Adapter" throughout the UI; only its internal class
name (`WebBridge`) and `DeviceType.BRIDGE` call it a bridge.

Full set of IDs observed:
`be459{,ble,wifi}`, `be479`, `be489{,ble,ble2,ble3,wb,wb2,wb3,wifi,wifi2,wifi3}`,
`be499{,ble,ble2,wb,wb2,wifi,wifi2}`, `be889{,ble,wifi}`,
`fe789{,ble,ble2,wb,wb2,wifi,wifi2}`, `gselent{,ble,wifi}`,
`gselsec{,ble,wifi}`, `sselent{,ble,wifi}`, `sselsec{,ble,wifi}`.

The suffix carries both transport and hardware generation. Generation 1
uses a bare prefix for the family and `ble` / `wifi` for the transport;
generations 2 and 3 ("McKinley" and "McKinley 2") substitute `wb<n>` for
the bare form, giving `wb2` / `ble2` / `wifi2` and `wb3` / `ble3` /
`wifi3`. Encode has three generations, Encode Plus and Encode Lever two,
and the rest one. Sense has no suffixed forms at all: it is always
`be479`.

`be489wb`, `be499wb` and `fe789wb` — `wb` with no generation number —
exist as constants but are referenced nowhere in 8.2.0 and no `DeviceType`
value maps to them. What `wb` stands for is not established anywhere in
the app; Schlage's retail SKU for the Encode deadbolt is BE489WB, and a
live `be489wifi` reports `modelName` `BE489WB1 619`.

The app distinguishes three predicates:

- `isWifiLock()` — the model *family* has WiFi capability (`be459`,
  `be489`, `be499`, `be889`, `fe789`, Selene). This is what
  `pyschlage.lock.Lock._is_wifi_lock()` reimplements, and it matches.
- `isRemote()` — the device is *currently* in WiFi mode, i.e. the suffix is
  `wifi`. For `be479` it falls back to "has related devices" (a bridge).
- `isBle()` — the suffix is `ble`, or for `be479`, no bridge is paired.

The Selene types are gated behind a `selene_lock` feature toggle, which is
`false` in the shipped 8.2.0 config.

### Model capabilities

Allegion groups the device types into families and gates features on the
family, not on the individual type. The groupings are defined in
`utilities/sense_device_utilities/DeviceTypeUtilityKt`:

| Predicate | Covers |
| --- | --- |
| `isDenaliFamilyLock` | every `be489` ID, all three generations |
| `isJackalopeFamilyLock` | every `be499` ID |
| `isEncodeLeverFamilyLock` | every `fe789` ID |
| `isWKDLock` | every `be459` ID |
| `isWaltonLock` | every `be889` ID |
| `isSeleneFamilyLock` / `isSeleneLock` | every `gselent`, `gselsec`, `sselent`, `sselsec` ID |
| `isSenseLock` | `be479` |
| `isEncodeFamilyLock` | everything except `be479` and `br400` |
| `isMckinleyLock` | the generation 2 and 3 IDs of Encode, Encode Plus and Encode Lever |

These are transport-agnostic, which is not obvious from the code.
`DeviceType.is()` special-cases the *base* enum value of each platform:
`is(DENALI)` runs `isDenali()`, which is
`this == DENALI || this == DENALI_BLE || this == DENALI_WIFI`. Only the
explicitly suffixed enum values (`DENALI_BLE`, `DENALI_WIFI`, ...) fall
through to plain equality. So `is(DENALI)` means "any first-generation
Encode, whatever transport", while `is(DENALI_BLE)` means exactly
`be489ble`. The `...BLELock` and `...WifiLock` predicates are built from
the suffixed values and really are transport-specific.

Feature gates found in the app. These are all app-side UI gating; the
service itself accepts the write regardless, so a gate is evidence the
lock will reject or ignore the setting, not proof of it:

| Feature | Gate |
| --- | --- |
| One-touch locking (lock-and-leave) | Every family **except** Selene and Sense Pro |
| Built-in alarm (mode + sensitivity) | Every family **except** Selene and Arrive |
| Built-in alarm on/off toggle | Selene only, in place of the above |
| Paging back through history | Encode, Encode Plus, Encode Lever, Arrive, Sense Pro — not Sense, not Selene |
| Linked locks (dual door) | Selene Secure always; Selene Entrance when `pairedLockStatus == 1` |
| Variable-length access codes | `supportedFeatures.vlac >= 1`, **or** any Sense Pro |
| Scheduled locking | `supportedFeatures.scheduledLocking >= 1`, and on Encode Plus also firmware major >= 4 |
| Activity alarm, WiFi mode | `supportedFeatures.activityAlarm >= 1` |
| Activity alarm, BLE mode | firmware major >= 11 on `be489ble`, >= 3 on `be489ble2` and `fe789ble2`, otherwise allowed |
| WiFi firmware update command | `supportedFeatures.wifiUpdateCommand >= 1` |
| Auto-lock delays | Per family, see [Auto-lock times](#auto-lock-times) |

"vlac" is variable-length access code. Without it, every code on the lock
is exactly `accessCodeLength` digits, chosen when the lock was
commissioned ("All future access codes you create for this lock will be
this length"); with it, each code may be 4 to 8 digits independently.

`getWiFiLockListL()`, the list `isLockInWifiMode()` matches against, holds
`be459wifi`, `be489wifi`, `be489wifi2`, `be489wifi3`, `be499wifi`,
`be499wifi2`, `be889wifi`, `fe789wifi`, `fe789wifi2`, `gselentwifi` and
`gselsecwifi` — the two Schlage-branded Selene WiFi IDs are missing, which
looks like an oversight in the app rather than a protocol rule.

### Device attributes

`GET devices/{id}` returns a device object. Top-level keys:
`deviceId`, `devicetypeId`, `name`, `modelName`, `physicalId`, `connected`,
`connectivityUpdated`, `created`, `lastUpdated`, `lastPersisted`, `role`,
`users[]`, `relatedDevices[]`, `attributes{}`.

A live device document also repeats `CAT`, `SAT`, `macAddress`,
`serialNumber` and `timezone` at the top level, alongside the copies
inside `attributes`. `pyschlage.lock.Lock` reads `CAT` from the top level,
which is why it finds it.

`attributes` keys the app binds, with the `pyschlage.lock.Lock` field that
exposes them. `Lock` reads every one of these from `attributes` except
`modelName`, which it takes from the top level, and `CAT`, as noted above:

| Attribute | Type | `Lock` field |
| --- | --- | --- |
| `accessCodeLength` | int | `access_code_length` |
| `actAlarmBuzzerEnabled` | int (bool) | — |
| `alarmSelection` | `AlarmState` enum | `alarm_mode` |
| `alarmSensitivity` | int | `alarm_sensitivity` |
| `autoLockTime` | int seconds | `auto_lock_time` |
| `batteryLevel` | int 0-100 | `battery_level` |
| `diagnostics.noLoadVoltage` | int millivolts (see below) | `battery_voltage` |
| `batteryLowState` | `BatteryState` enum | `battery_low_state` |
| `beeperEnabled` | int (bool) | `beeper_enabled` |
| `bleFirmwareVersion` | str | `ble_firmware_version` |
| `CAT` | str | `_cat` |
| `SAT` | str | `_sat` |
| `deviceUid` | str | `device_uid` |
| `doorState` | `DoorState` enum | `door_state` |
| `dualDoorComm` | object | — |
| `keypadFirmwareVersion` | str | `keypad_firmware_version` |
| `lastTalkedTime` | ISO 8601 str | — |
| `lockAndLeaveEnabled` | int (bool) | `lock_and_leave_enabled` |
| `lockState` | `LockState` enum | `is_locked` / `is_jammed` |
| `lockStateMetadata` | object | `lock_state_metadata` |
| `macAddress` | str | `mac_address` |
| `mainFirmwareVersion` | str | `firmware_version` |
| `manufacturerName` | str | `manufacturer_name` |
| `maxSchedule` | str | — |
| `maxUserCodes` | int | `max_user_codes` |
| `modelName` | str | `model_name` |
| `opMode` | `LockMode` enum | `operating_mode` |
| `scheduleParams` | array | — |
| `serialNumber` | str | `serial_number` |
| `supportedFeatures` | object | `supported_features` |
| `timezone` | double (offset, unit undetermined) | — |
| `wifiFirmwareVersion` | str | `wifi_firmware_version` |
| `M` | bool | — (app calls it `reachable`) |
| `L` | long | — (app calls it `time`) |

`supportedFeatures` is `{activityAlarm, scheduledLocking, vlac,
wifiUpdateCommand}`, all int-booleans, each treated as "on" when `>= 1`
and defaulted to `0` when absent. See
[Model capabilities](#model-capabilities) for what each one gates.
`Lock.supported_features` exposes them as a `SupportedFeatures` dataclass;
they also appear in `get_diagnostics()`.

`accessCodeLength` **disagrees with the lock.** A live `be489wifi` reports
`0` here while answering `4` to trait 5 attribute 15 over Bluetooth, which
is the read the app itself uses to parse access codes, and both codes on
that lock are four digits. So the cloud copy is not reporting the lock's
configured length, and `0` should not be read as "variable because `vlac`
is set" — that was an inference the radio contradicts. The app's own
parser treats `-1` as a separate "not set" sentinel. `pyschlage` maps
non-positive sentinel values (`<= 0`, i.e. `0` and `-1`) to `None` on
`Lock.access_code_length`.

Real API responses also contain attributes the app does not bind
(`actAlarmState`, `actuationCurrentMax`, `alarmState`, `batteryChangeDate`,
`batterySaverConfig`, `batterySaverState`, `diagnostics`, `firmwareUpdate`,
`homePosCurrentMax`, `mode`, `periodicDeepQueryTimeSetting`, `psPollEnabled`,
`wifiRssi`, `adminOnlyEnabled`, `hardwareVersion`, `profileVersion`). All
but `diagnostics` are listed in `Lock.get_diagnostics()`'s allowlist.
`diagnostics` is redacted except for its `noLoadVoltage`, `filterVoltage`
and `currentVoltage` readings, since the rest of it churns on every pushed
message (see [Push updates](#push-updates)). The voltages are integers,
almost certainly millivolts (5319 on an Encode with four NiMH AA cells,
about 1.33 V per cell); `battery_voltage` exposes `noLoadVoltage`, the
reading taken with the motor idle. `batteryLevel` is unreliable with NiMH
cells, which is why the voltage is useful.

`timezone`'s unit is unresolved, which is why `Lock` does not expose it.
Values seen are `-16` and `-20` on Encode locks and `-60` on a Sense.
Quarter-hour offsets would fit the first two (-4 h, -5 h) but not the
third (-15 h). The app gets the value as far as the schedule parser — it
is handed to `AccessCodeCborParser.parse`, forwarded to
`Schedule.parseScheduleData` and stored on the schedule as `mTimezone` —
and then drops it: `Schedule.getBytes()`, which is what a schedule is
compared and written back by, leaves it out, and `getTimezone()` has no
callers. So the app shows it was meant as an offset applied to a
schedule's wall-clock hours, and still never applies one.

Writes go through `PUT devices/{id}` with `{"attributes": {...}}` and the
response is the full updated device, which is how
`pyschlage.lock.Lock._put_attributes` works.

### Enumerations

```
LockState       -1 INVALID, 0 UNLOCKED, 1 LOCKED, 2 JAMMED, 3 UNKNOWN,
                 4 MOTOR_JAMMED, 5 PASSAGE_MODE, 6 DEADLOCKED
DoorState        0 UNKNOWN, 1 OPEN, 2 CLOSE, 3 FAULTY
BatteryState    -1 UNKNOWN, 0 NORMAL, 1 LOW, 2 CRITICALLY_LOW
AlarmState      -1 INVALID, 0 DISABLED, 1 LOCK_UNLOCK, 2 TAMPER, 3 FORCED_ENTRY
LockMode         0 UNKNOWN, 1 SCHLAGE, 2 HOMEKIT, 3 SIMULTANEOUS
```

`pyschlage` maps `LOCKED` and `DEADLOCKED` to locked, `UNLOCKED` and
`PASSAGE_MODE` to unlocked, `JAMMED` and `MOTOR_JAMMED` to jammed, and
`UNKNOWN`, `INVALID` and an absent `lockState` to `None` for both
`is_locked` and `is_jammed`.

`SenseDeviceAttributes.Model` enumerates four `modelName` values —
`BE479CAM619`, `BE479CEN619`, `BE489CAM619`, `BE489CEN619` — and maps
anything else to `INVALID`. That is not the set of values that occur: a
live `be489wifi` reports `BE489WB1 619`. Separately,
`isValidModelName()`, used when parsing a commissioning QR code, accepts
any string containing `be489`, `be499`, `fe789`, `be459` or `be889`.

### Remote commands

`POST devices/{id}/commands` with `{"name": <command>, "data": {...}}`.
The `RemoteCommand` model also has a top-level `deviceId` and `commandId`
beside `name` and `data`; neither is set by any of its factory methods.

The command vocabulary (`enums/RemoteCommandType`, except where noted):

| Command | Notes |
| --- | --- |
| `changelockstate` | Used by `pyschlage` for non-WiFi-family locks, i.e. whenever `Lock._is_wifi_lock()` is false: Sense, the adapter, and any unrecognized `devicetypeId`. WiFi-family locks are toggled with `PUT devices/{id}` instead. |
| `getaccesscodes` | |
| `addaccesscode` | Used by `pyschlage`. |
| `updateaccesscode` | Used by `pyschlage`. |
| `deleteaccesscode` | Used by `pyschlage`. |
| `deleteallaccesscodes` | |
| `gethistory` | |
| `clearhistory` | |
| `updatelockdatetime` | |
| `updatelockfirmware` | |
| `linklock` / `unlinklock` | Dual-door pairing. |
| `pinglock` / `pingbridge` | |
| `fwupdatebridge` | |
| `deletebridge` | |
| `getcredential` / `addcredential` / `updatecredential` / `deletecredential` / `deleteallcredential` | Key fobs and other credentials. |
| `updatefob` / `deletefob` / `deleteallfobs` | Fob-specific aliases. **Not** in `RemoteCommandType`: `updatefob` is a field default on `CredentialRequest`, and the other two are string constants in `UsefulConstants`. |

`data` fields seen across command bodies: `accessCode`, `accessCodeLength`,
`CAT`, `SAT`, `delayUpdate`, `deviceId`, `devicetypeId`,
`firmwareVersionURL`, `state`, `macAddress`, `numberOfRecords`,
`physicalId`, `startEpoch`, `userId`, `UUID`.

Every command the app aims at a lock carries `CAT` and `userId`, and most
also carry `deviceId`; `pinglock` and `pingbridge` send an empty `data`.
The `CAT` the app sends comes from `attributes.CAT`. A device response
carries the same value at the top level as well, which is the copy
`pyschlage` reads.

Before sending `changelockstate`, the app re-fetches the device if its
last sync is more than an hour old, and sends the command with the `CAT`
from that response:

```java
(getSenseDevice().lastSynced() == Instant.MAX
 || Duration.between(getSenseDevice().lastSynced(), Instant.now()).toHours() < 1
 || !remoteCommand.getName().equals(RemoteCommandType.CHANGE_LOCK_STATE.getCommandName()))
    ? ...send as-is...
    : DeviceApiService.getLockRx(getDeviceId(getSenseDevice())).doOnSuccess(...)
```

There is no CAT *refresh* request — see
[Session establishment](#session-establishment) — so this is the app
re-reading a token it already has rather than minting a new one. It is
the only place anything in the app treats a `CAT` as perishable.

The synchronous response is
`{"result": <any>, "error": {"statusCode": int, "message": str}}`.

For `changelockstate` the `result` is the resulting state, deserialized
either as a device-attributes object or as `LockUnlockResponseData`
(`state`, `batteryLevel`, `alarmEnabled`, `updatedTime`), and both the
app and `pyschlage` update the device state (`is_locked`, `is_jammed`,
`battery_level`, `alarm_mode`) from it. What the app does **not** do is
treat a present `error` as a failure on its own: it reads `error` only
to build an exception message for the case where `result` is missing.
When `result` is absent, `pyschlage` leaves the lock's state untouched
and raises `UnknownError` carrying `error.message` if present.

### Access codes

`GET devices/{id}/storage/accesscode/` returns objects with:

| Field | Type |
| --- | --- |
| `accesscodeId` | str (UUID) |
| `friendlyName` | str |
| `accessCode` | number, rendered zero-padded to `accessCodeLength` |
| `accessCodeLength` | int |
| `accessCodeSource` | int |
| `disabled` | bool / int |
| `activationSecs` | lock-local wall-clock seconds since `1970-01-01 00:00:00`, `0` means "no start" |
| `expirationSecs` | lock-local wall-clock seconds since `1970-01-01 00:00:00`, `0xFFFFFFFF` means "no end" |
| `schedule1`, `schedule2` | `{daysOfWeek, startHour, startMinute, endHour, endMinute}` |

`activationSecs` and `expirationSecs` are **not** true UTC epoch instants:
as observed across Schlage app/lock captures in EST (#607) and PST (#355),
they encode the lock's local wall-clock date and time as if it were UTC
(i.e. `calendar.timegm` of the naive local time, with no timezone offset or
DST rules), matching how `schedule1`/`schedule2` store lock-local hours and
minutes. Physical lock behavior on DST gap or repeated-hour timestamps has
not been tested. `pyschlage.code.TemporarySchedule` accordingly stores naive
lock-local datetimes and provides `from_aware()` / `to_aware()` for
converting with a known lock timezone.

`daysOfWeek` is a hex-string bitmask; bit 6 (`0x40`) is Sunday through bit 0
(`0x01`) Saturday, so `"7F"` is every day. `pyschlage.code.DaysOfWeek`
matches this.

Write bodies additionally carry `notificationEnabled` (int bool). The
notification itself is a separate object — see below.

`accessCodeSource` is not modelled by `pyschlage`.

### Credentials (key fobs)

`GET devices/{id}/storage/fob/?limit=N` returns credential objects, a
superset of access codes: all the access-code fields plus `credential`,
`credentialLength`, `credType` (int) and `fobId`. Writes go through the
`*credential` / `*fob` remote commands. `pyschlage` has no credential
support at all.

### Logs

`GET devices/{id}/logs?limit=N&sort=desc`. Entries:

| Field | Type |
| --- | --- |
| `logId` | str |
| `deviceId` | str |
| `type` | str |
| `createdAt` | ISO 8601 str |
| `updatedAt` | ISO 8601 str |
| `timestamp` | str |
| `message` | object **or** the literal string `"RESET_LOGS"` |

When `message` is an object:

| Field | Type |
| --- | --- |
| `eventCode` | int, see table below |
| `action` | int: `-1` unknown, `0` read, `1` action, `4` cleared |
| `accessorUuid` | str, `ffffffff-...` when not applicable |
| `keypadUuid` | str, `ffffffff-...` when not applicable |
| `fobId` | str |
| `linkedDeviceSn` | str |
| `secondsSinceEpoch` | int |

`message` is deserialized by a custom adapter: the string `"RESET_LOGS"`
is turned into an entry with `action = cleared` and no event code.
`pyschlage.log.LockLog.from_json` maps it to event code 24
(`LOGS_CLEARED`) and action 4 (`LOG_ACTION_CLEARED`); `LockLog.event_code`
is `-1` (`UNKNOWN_EVENT_CODE`) and `LockLog.action` is `-1`
(`UNKNOWN_ACTION`) for any other non-object `message`.

The app carries **two** names for each event code: an internal enum
identifier (`LockLog.Event`) and a user-facing string, chosen from
`res/raw/wifi_lock_log_messages.json` or `res/raw/ble_lock_log_messages.json`
depending on the lock's transport. `pyschlage.log.LOG_EVENT_TYPES` covers
exactly the same set of codes, but its strings follow neither name
consistently: 61 of the 85 are the sentence-cased enum identifier, 14 are
the WiFi display string instead (5, 12, 13, 33, 47, 66, 67, 71, 72, 74,
75, 81, 82, 83 — e.g. 5 `LOCKED_BY_SCHLAGE_BUTTON` is "Locked by 1-touch
locking"), and 10 are neither (34, 46, 64, 65, 68, 69, 70, 73, 84,
85 — e.g. 73 `DPS_ERROR` is "Door position sensor faulty", displayed as
"DPS Faulty"). Treat `LockLog.event_code` as the stable identifier and
`LockLog.message` as a convenience string.

| Code | App enum | WiFi display string | BLE display string |
| --- | --- | --- | --- |
| -1, 0 | `UNKNOWN` | Unknown | Unknown |
| 1 | `LOCKED_BY_KEYPAD` | Locked by Access Code | Locked by `%s` |
| 2 | `UNLOCKED_BY_KEYPAD` | Unlocked by Access Code | Unlocked by `%s` |
| 3 | `LOCKED_BY_THUMBTURN` | Locked by Thumbturn | |
| 4 | `UNLOCKED_BY_THUMBTURN` | Unlocked by Thumbturn | |
| 5 | `LOCKED_BY_SCHLAGE_BUTTON` | Locked by 1-Touch Locking | |
| 6 | `LOCKED_BY_MOBILE_DEVICE` | Locked by `%s` | |
| 7 | `UNLOCKED_BY_MOBILE_DEVICE` | Unlocked by `%s` | |
| 8 | `LOCKED_BY_TIME` | Locked by Auto Lock Delay | Locked by Time Delay |
| 9 | `UNLOCKED_BY_TIME` | Unlocked by Time Delay | |
| 10 | `LOCK_JAMMED` | Lock Jammed | Lock Jammed During Operation |
| 11 | `KEYPAD_DISABLED_INVALID_CODE` | Keypad Temporarily Disabled | Keypad Temporarily Disabled, Invalid Code |
| 12 | `ALARM_TRIGGERED` | Forced Entry Detected | |
| 13 | `RESERVED_FOR_POWERUP` | Reserved for power up | — |
| 14 | `ACCESS_CODE_USER_ADDED` | Access Code Added | Access Code `%1s` |
| 15 | `ACCESS_CODE_USER_DELETED` | Access Code Deleted | |
| 16 | `MOBILE_USER_ADDED` | Mobile User Added | |
| 17 | `MOBILE_USER_DELETED` | Mobile User Deleted | |
| 18 | `ADMIN_PRIVILEGE_ADDED` | Admin Privilege Added | |
| 19 | `ADMIN_PRIVILEGE_DELETED` | Admin Privilege Deleted | |
| 20 | `FIRMWARE_UPDATED` | Lock Firmware Updated | |
| 21 | `LOW_BATTERY_INDICATED` | Low Battery | Low Battery Indicated |
| 22 | `BATTERIES_REPLACED` | Batteries Replaced | |
| 23 | `FORCED_ENTRY_ALARM_SILENCED` | Forced Entry Alarm Silenced | |
| 24 | `ALL_LOGS_CLEARED` | All logs cleared | — |
| 25 | `LOCKED_BY_REMOTE` | Locked by remote | — |
| 26 | `UNLOCKED_BY_REMOTE` | Unlocked by remote | — |
| 27 | `HALL_SENSOR_COMM_ERROR` | Door Sensor Communication Error | |
| 28 | `FDR_FAILED` | FDR Failed | |
| 29 | `CRITICAL_BATTERY_STATE` | Critically Low Battery | Critical Battery Indicated |
| 30 | `ALL_ACCESS_CODE_DELETED` | All Access Codes Deleted | |
| 31 | `RESERVED_FOR_FUTURE` | Reserved for future | — |
| 32 | `FIRMWARE_UPDATE_FAILED` | Firmware Update Failed | |
| 33 | `BT_FW_DOWNLOAD_FAILED` | Bluetooth Firmware Download Failed | |
| 34 | `WIFI_FW_DOWNLOAD_FAILED` | Firmware Download Failed | WiFi Firmware Download Failed |
| 35 | `KEYPAD_DISCONNECTED` | Keypad Tamper Detected | Keypad disconnected from lock |
| 36 | `WIFI_AP_DISCONNECT` | WiFi AP disconnect | — |
| 37 | `WIFI_HOST_DISCONNECT` | WiFi host disconnect | Lock failed to communicate with cloud |
| 38 | `WIFI_AP_CONNECT` | WiFi AP connect | — |
| 39 | `WIFI_HOST_CONNECT` | WiFi host connect | Lock connected to cloud |
| 40 | `USER_DB_FAILURE` | Failed to add access code for `%1s` | |
| 41 | `RESET_SOURCE` | Reset Resource | — |
| 42 | `WIFI_POWER_POLICY_UPDATED` | WiFi power policy updated | — |
| 43 | `WIFI_ENTER_ROAMING` | WiFi enter roaming | — |
| 44 | `WIFI_EXIT_ROAMING` | WiFi exit roaming | — |
| 45 | `WIFI_HOST_CONNECT_ERROR` | WiFi host connect error | — |
| 46 | `WDOG_CHECKING_FAIL` | WDOG checking fail | — |
| 47 | `SCHEDULE_LOCKING` | Locked by Scheduled Locking | |
| 48 | `PASSAGE_MODE_ACTIVATED` | Unlocked by Inside Button | |
| 49 | `PASSAGE_MODE_DEACTIVATED` | Locked by Inside Button | |
| 51 | `ACTIVITY_ALARM_TRIGGERED` | Activity alarm triggered | |
| 52 | `UNLOCKED_BY_APPLE_KEY` | Unlocked by Apple Home Key | |
| 53 | `LOCKED_BY_APPLE_KEY` | Locked by Apple Home Key | |
| 54 | `MOTOR_JAMMED_ON_FAIL` | Internal malfunction | |
| 55 | `MOTOR_JAMMED_OFF_FAIL` | Internal malfunction | |
| 56 | `MOTOR_JAMMED_RETRIES_EXCEEDED` | Internal malfunction | |
| 57 | `THREAD_DISCONNECTED` | Thread disconnect | |
| 58 | `THREAD_CONNECTED` | Thread connect | |
| 59 | `LOCKED_BY_UWB` | Locked by UWB | |
| 60 | `UNLOCKED_BY_UWB` | Unlocked by Approach | |
| 61 | `UWB_ANTENNA_DISCONNECTED` | UWB Antenna Disconnected | |
| 62 | `LOCK_LOST_ACCURATE_TIME` | Lock lost accurate time | |
| 64 | `DEADLOCK_BY_KEYPAD` | Deadlocked by Access code | |
| 65 | `DEADLOCK_BY_MOBILE` | Deadlocked by `%s` | |
| 66 | `DEADLOCK_BY_FOB` | Deadlocked by Key Fob | Deadlocked by `%s` |
| 67 | `DEADLOCK_BY_KEYPAD_NFC` | Deadlocked by Keypad NFC | |
| 68 | `UNLOCKED_BY_IPB` | Unlocked by Internal push button | |
| 69 | `LOCKED_BY_IPB` | Locked by Internal push button | |
| 70 | `UNLOCKED_BY_REX` | Unlocked by Internal Lever | |
| 71 | `DPS_DOOR_OPEN` | Door Opened | |
| 72 | `DPS_DOOR_CLOSED` | Door Closed | |
| 73 | `DPS_ERROR` | DPS Faulty | |
| 74 | `LOCKED_BY_FOB` | Locked by Key Fob | Locked by `%s` |
| 75 | `UNLOCKED_BY_FOB` | Unlocked by Key Fob | Unlocked by `%s` |
| 76 | `UNLOCKED_BY_MECHANICAL_KEY` | Unlocked by Mechanical Key | |
| 78 | `KEY_FOB_USER_ADDED` | Key Fob Added | Key Fob For `%1s` Added |
| 79 | `KEY_FOB_USER_UPDATED` | Key Fob Updated | |
| 80 | `KEY_FOB_USER_DELETED` | Key Fob Deleted | |
| 81 | `LOCKED_BY_DUAL_DOOR` | Locked by Linked Lock | |
| 82 | `UNLOCKED_BY_DUAL_DOOR` | Unlocked by Linked Lock | |
| 83 | `DEADLOCKED_BY_DUAL_DOOR` | Deadlocked by Linked Lock | |
| 84 | `DUAL_DOOR_PAIRED` | `%1$s` is Linked to `%2$s` | |
| 85 | `DUAL_DOOR_UNPAIRED` | `%1$s` unlinked from `%2$s` | |
| 255 | `HISTORY_CLEARED` | Unknown | |

A blank BLE cell means the BLE string is the same as the WiFi one; `—`
means the code has no BLE mapping. Note that 24 (`ALL_LOGS_CLEARED`), not
255, is what the app shows for a cleared history; 255 renders as "Unknown".

### Notifications

`GET notifications?deviceId={id}` returns
`{notificationId, userId, deviceId, devicetypeId, notificationDefinitionId,
active, filterValue, createdAt, updatedAt}`. `notificationDefinitionId`
values in 8.2.0:

| Definition ID | `pyschlage.notification` constant |
| --- | --- |
| `onalarmstate` | `ON_ALARM` |
| `onactalarmstate` | `ON_ACTIVITY_ALARM` |
| `onbatterylowstate` | `ON_BATTERY_LOW` |
| `onstatelocked` | `ON_LOCKED` |
| `onstateunlocked` | `ON_UNLOCKED` |
| `onstatedeadlocked` | `ON_DEADLOCKED` |
| `onunlockstateaction` | `ON_UNLOCK_ACTION` |
| `ondoorclosedlockunlocked` | `ON_DOOR_CLOSED_LOCK_UNLOCKED` |
| `ondooropenedlocklocked` | `ON_DOOR_OPENED_LOCK_LOCKED` |
| `ondooropenedlockdeadlocked` | `ON_DOOR_OPENED_LOCK_DEADLOCKED` |

`pyschlage.notification.OFFLINE_24_HOURS` (`offline24hours`) does **not**
appear anywhere in the 8.2.0 APK. It may be server-side only, iOS-only, or
removed; it is kept because removing it would be a breaking change.

The `"{user_id}_{access_code_id}"` notification ID convention
`pyschlage.lock.Lock.get_access_codes` relies on is confirmed by the
template string `{{user-id}}_` in the app.

### Auto-lock times

The app offers a different set of auto-lock delays per model, read from
`res/values/arrays.xml`:

| Array | Chosen for | Seconds |
| --- | --- | --- |
| `auto_lock_keys_sense` | Sense | 0, 15, 30, 60, 120, 240 |
| `auto_lock_keys_encode_plus` | Encode Plus | 0, 15, 30, 60, 120, 240, 300 |
| `auto_lock_non_deadbolt_keys` | Encode Lever | 0, 5, 15, 30, 60, 120, 240, 360, 600 |
| `auto_lock_wkd_keys` | Arrive | 0, 15, 30, 60, 120, 240, 360, 600 |
| `auto_lock_walton_keys` | Sense Pro | 0, 30, 60, 120, 300, 600, 900, 1800 |
| `auto_lock_keys` | everything else: Encode, Selene | 0, 15, 30, 60, 120, 240, 360, 600 |

`LockSettingsViewModel.autoLockKeysForLockType()` picks in that order and
falls through to `auto_lock_keys`, so Encode and the Selene types share
the default list. The matching `auto_lock_*_values` arrays hold the
display labels, not the values written to the lock; the `*_keys` arrays
are the seconds.

`pyschlage.lock.AUTO_LOCK_TIMES` is the union of all six,
`(0, 5, 15, 30, 60, 120, 240, 300, 360, 600, 900, 1800)`.
`set_auto_lock_time()` validates against the per-model list matching the
lock's `device_type` prefix, falling back to `AUTO_LOCK_TIMES` for
unrecognized device types.

### Push updates

The app subscribes to MQTT over WebSockets (`rx/mqtt`,
`remote/SenseDeviceMqttConnectionManager`) and refreshes device state
from the pushed messages instead of polling.

Unlike the rest of this document, this section has been **checked
against a live account** (one `be489wifi`), so where the app's code and
the service disagree, what the service actually did is recorded.

#### Getting connection details

Both endpoints return the same `Topics` object:

```
{"clientId": str, "wssUri": str, "topics": [str, ...], "message": str}
```

| Endpoint | App method | Scope |
| --- | --- | --- |
| `GET wss?deviceId={id}` | `topicsFor(device)` | One lock. |
| `GET users/wss` | `topicsForUser()` | The whole account. This is the path the app uses. |

Both are called through `getApiWithIdToken()`, which adds
**`X-Web-Identity-Token: <Cognito ID token>`** on top of the usual
`Authorization: Bearer <access token>`. These are the only two paths in
the API that need more than the access token.

`GET users/wss` returning HTTP 400 is expected and retried
(`DeviceApiService.handleTopicsForUserResponse`); the app treats any
other status as fatal. A `Topics` with an empty `wssUri` or `clientId`
is rejected before connecting (`validateTopics`).

Observed from `GET users/wss`:

```
clientId: <the account's user id, verbatim>
wssUri:   wss://<prefix>-ats.iot.us-west-2.amazonaws.com/mqtt?<7 SigV4 params>
topics:   ["thincloud/users/<user id>/devices/#"]
```

**The account-wide endpoint returns a single MQTT wildcard**, not the
`reported` / `desired` / `delta` triple. Filtering the topic list by kind
therefore matches nothing and subscribes to nothing. The app agrees:
`Topics.reportedTopics()`, which `connectForMultipleDevices()` passes to
`subscribe()`, returns the list **unfiltered** — only the singular
`reportedTopic()` / `desiredTopic()` / `deltaTopic()` accessors match by
substring, and those serve the per-device endpoint. Subscribe to
everything the service returns.

Because the wildcard covers `devices/#`, one subscription covers every
device on the account.

#### Connecting

Paho MQTT via `MqttAndroidClient(context, wssUri, clientId, MemoryPersistence)`:

| Setting | Value |
| --- | --- |
| Protocol | MQTT 3.1.1 (`setMqttVersion(3)`) |
| Clean session | true |
| Keep-alive | 1800 s |
| Automatic reconnect | false |
| Connection timeout | 0 |
| Subscribe QoS | 0 |

The `wssUri` is pre-signed, so it is time limited; with automatic
reconnect off, a long-lived consumer has to re-fetch `Topics` and
reconnect. Retained and duplicate messages are dropped
(`RxMqtt.messageArrived`) — they are not fresh state.

Subscribe only once the broker has accepted the connection. Sending
SUBSCRIBE before CONNACK is processed appears to succeed and then
delivers nothing.

#### One consumer per account

`clientId` is the account's **user id**, identical on every request. MQTT
brokers evict an existing session when a new connection presents the same
client id, so only one push consumer per account can be connected at a
time, and a second one takes over rather than sharing.

The Schlage Home phone app is such a consumer. Observed with the app open
on the account owner's phone: the app and a second client disconnected
each other roughly every 7 seconds, each reconnecting about 1.4 seconds
later, until the app's session went away — 9 cycles over about a minute,
then a stable connection. Updates are still delivered in the gaps. This
is the mechanism behind the one-subscription-per-account behaviour, and
it means push alone is not a reliable substitute for polling: it degrades
whenever anyone in the household opens the app.

#### Messages

Published to `thincloud/users/{user_id}/devices/{device_id}` — note there
is no `/reported` suffix on the wildcard feed. Payload:

```
{"reported": { ...device document... }}
```

The inner document is a **complete** device document, the same shape as
`GET devices/{device_id}`: `deviceId`, `devicetypeId`, `name`,
`modelName`, `physicalId`, `serialNumber`, `macAddress`, `timezone`,
`connected`, `connectivityUpdated`, `users`, `relatedDevices`, `CAT`,
`SAT` and a full `attributes` map. Observed size: ~2.8 KB.

Three traps:

- **`name` and `modelName` are the device's own**, not the user's. A lock
  the REST API reports as `name` "Back Door" and `modelName`
  "BE489WB1 619" reports itself as "Encode" and "BE489WB". Applying a
  pushed document verbatim clobbers what the user configured.
- **The payload contains the device's `CAT` and `SAT` tokens**, and the
  `CAT` differs in every message. Anything that logs these payloads is
  logging credentials.
- `attributes.diagnostics` churns on every message, so a naive
  "did anything change?" comparison always says yes.

`lockStateMetadata.actionType` values seen in pushed messages include
`thumbTurn` and `deepQuery`; the latter is the service polling the lock,
not a user action. On refresh/update, `pyschlage` preserves the previous
`lockStateMetadata` when `actionType == "deepQuery"` arrives, and
`last_changed_by()` returns `None` if `"deepQuery"` is the only metadata
seen.

The app deserializes the payload as `ReportedSenseDevice` (a single
`reported` field holding a `SenseDevice`), compares `lockState`,
`doorState`, firmware version and dual-door pairing status against what
it already has, and only then updates and publishes a
`SenseDeviceReportedEvent`.

## Bluetooth LE

The BLE protocol is Google's **uWeave** (the Weave/"Privet" RPC stack from
Brillo): CBOR-encoded RPC records over two GATT characteristics, with an
AES-EAX session and macaroon-based authorization. Errors come back as
uWeave error codes (`bluetooth/operations/support/UWeaveError`).

The app bundles `com.google.android.apps.weave.gcd.security` (SPAKE2 over
P-224, HMAC-SHA256, SHA-256), used for the initial out-of-box pairing with
the lock's PIN. Post-pairing operation does not need SPAKE2 — it uses the
cloud-issued tokens below.

**Sources.** The app shows which bytes it sends but not always what they
mean. Two other sources fill that in, and are named wherever they are relied
on:

- [libuweave](https://github.com/opticron/libuweave/tree/2e5e385654b74a5f934f93e899e53df0a81602cf),
  a third-party mirror of Google's device-side uWeave stack. It names the
  fields, but Schlage's firmware is not necessarily this version of it: the
  locks observed here negotiate protocol version 2, which libuweave does not
  implement.
- [schlage-uweave](https://github.com/huguesb/schlage-uweave/blob/bc0f676e470fd7a1b999a7e453cb31f18b6763ce/PROTOCOL.md),
  an independent Go implementation tested by its author on a BE459 (Arrive).
  Nothing attributed to it has been reproduced here.

**Verified against hardware.** Everything below has been run against a
BE489WB (Encode, first generation) and a BE499WB2 (Encode Plus, second
generation): discovery, the handshake, the session cipher, the trait reads,
the lock config scalar reads, the lock-state read, a lock and an unlock
that moved the bolt, and a setting write read back and restored. The
decisive step is the one that cannot pass by accident — the client computed the tag it expected from
step 2 and the lock replied with exactly that value, which exercises the
macaroon extension, the tag construction, the key derivation and AES-EAX
together, since the session then opened and every later record decrypted.

One limit of that evidence is worth stating, because it applies to anyone
reimplementing this. **A write's reply cannot verify the write.** The reply
is the lock describing its own state, so it agrees with an inverted
`LockState` mapping exactly as readily as a correct one: invert both the
value written and the value read and the round trip still looks perfect,
and re-reading the state afterwards does not help, since the read is
inverted too. Only watching the bolt distinguishes them. This matters
because the two directions are separately correct here — the write sends
`ordinal()` while the read side uses `fromValue`, and nothing in a round
trip would reveal it if either were wrong.

Two paths have never run. **Minting a fresh CAT**: the flag at byte 4 of
the step 1 reply was `0` on every attempt against both locks, so that
branch is unexercised. And access codes, logs and commissioning, none of
which `pyschlage` implements. No model beyond those two has been tried here.

**Reading access codes over Bluetooth is confirmed here on one model, and
the rest of that trait is dangerous.** Two real records came off a BE499WB2
with every field id present. Four of the trait's six attributes write, one
of them deletes every code on the lock, and the method sent appears not to
matter — probing it emptied a lock. Read
[Traits and attribute IDs](#traits-and-attribute-ids) before sending
anything to trait 4, or to trait 3, which carries a factory reset.

One operational note. What is solid is the advice: **do not read a silent
lock as a protocol failure without checking what held the link a moment
earlier.** An afternoon went into chasing the framing layer when the cause
was a sibling device answering instead of the intended lock.

The specific observation behind it is thinner than that advice, and worth
stating at its real weight. A BE489WB answered a second connection's
request with nothing at all, roughly two minutes after completing a full
authorized session; retries at roughly five and thirteen minutes
succeeded. So it looks like a cooldown of unmeasured length rather than a
lockout.

Two things keep it an observation rather than a rule. It appears specific
to an **authorized** session: a sweep that connected repeatedly in quick
succession, each attempt stopping at step 2 without ever sending the CAT,
was granted every time. And attributing the silence to the lock at all is
an inference — a disconnect at step 2 is also what CoreBluetooth produces
from a stale peripheral handle or a bad moment on the air, and this is one
failure rather than a measured series.

Settling it would take authorized sessions at measured gaps, with the
unauthorized arm driven by something that stops at step 1.

### GATT profile

From `res/raw/sense_gatt_profile.json`:

| Service | UUID |
| --- | --- |
| uWeave Profile | `883f45ec-14cb-46aa-9864-9a4e782b33d0` |
| General | `7f0dee73-4a3f-4103-98e6-a46cd301bdfb` |

| Characteristic | UUID | Service |
| --- | --- | --- |
| `RxData` (lock → app, indications) | `26002998-e001-4812-8c08-5cd2afda0830` | uWeave |
| `TxData` (app → lock, write) | `ff530c78-cd50-4bb9-bbd4-0712f32b3796` | uWeave |
| `LeopardControlPoint` | `44ff6853-58db-4956-b298-5f6650dd61f6` | General |

Firmware update uses a separate profile
(`res/raw/firmware_gatt_profile.json`): service
`1f6b43aa-94de-4ba9-981c-da38823117bd` with `RxLength`
(`048d8799-695b-4a7f-a7f7-a4a1301587fe`), `RxData`
(`66b7c7fd-95a7-4f89-b0ad-38073a67c46c`), `RxCRC`
(`507efc3f-9231-438c-976a-fa04427f1f8f`) and `RxACKNAK`
(`1dc15719-0882-4bad-ab0f-9aeab0600c90`), plus `FWImageVersion`
(`bcde3b9e-3963-4123-b24d-42eccbb3a9c4`) in the General service.

The client subscribes to **indications** (not notifications) on `RxData`
and writes `TxData` with write-type `WRITE_TYPE_DEFAULT` (acknowledged
writes).

### Packet framing

Records are split across 20-byte GATT writes: a 1-byte header plus up to
**19** bytes of payload.

The header's top bit marks a control packet. The next three bits are a
sequence counter that increments per packet and wraps at 8. The low nibble is
the packet role:

| Low nibble | Meaning |
| --- | --- |
| `0xC` | single packet — the whole record |
| `0x8` | first packet of a multi-packet record |
| `0x0` | middle packet |
| `0x4` | last packet |
| `0x1` | connection confirm, the lock's reply to a connection request (control) |

In a control packet, libuweave's `packet_header.h` gives the low nibble as
`0x0` connection request, `0x1` connection confirm and `0x2` error.

The connection-request packet is special-cased: its header is
`((counter + 8) << 4) | 0`, where the `+ 8` is the control bit, and the rest
of the packet is the raw connection-request body, written as one unfragmented
buffer.

That header byte is the `connection_request_byte` the next section lists at
the head of the request body — there is only one leading byte, not two.
`SenseData.calculateConnectionRequestByte` builds it and the operation
prepends it to the body itself, and `SenseData.setupDataWrite` then writes
the buffer through unchanged (`if (mConnectionRequest) writeCharList.add(writeData)`)
rather than framing it.

The app builds every header by formatting the two nibbles as text and
parsing the pair as hex, which is why the counter is only ever 0-7: a
two-digit value would shift the role nibble out. The arithmetic above is
equivalent for every value it actually produces.

On receive, the low nibble is read as `header & 0x0F`; `0xC` and `0x1` mean
"complete record", `0x8` starts a new buffer, `0x0` appends, `0x4` appends
and completes. Payload is always `packet[1:]`.

Records are additionally chunked into 1024-byte blocks above the packet
layer (`MAX_WRITE_BLOCK_SIZE`), which only matters for firmware images.

**The 20-byte packet is negotiated, and the app always asks for 20.** The
connection request carries a maximum packet size and the lock's reply carries
the size to use (see [Session establishment](#session-establishment)).
libuweave takes the smaller of the client's figure and its own, rejects
anything below 20, and defaults its own to 20.

The size is independent of the ATT MTU. A BE489WB negotiated an ATT MTU of
247 and still required a 37-byte record to arrive as two framed writes; sent
as one unframed write that fits the MTU, the lock answered `fragmented`. That
session had negotiated 20. The app is fixed at 20 too:
`MAX_WRITE_CBOR_CHARACT_SIZE` is 19 and `setupDataWrite` sets
`maxOffset = 19` unconditionally, even though it reads a dynamic-MTU bit out
of the advertisement (`isDynamicMtuSupported`). Whether any lock grants more
than 20 when asked is untested.

### Session establishment

Four steps, driven by the app's `BleOperations` state machine. `SAT` and
`CAT` come from the cloud device attributes (`attributes.SAT`,
`attributes.CAT`) and are **hex** strings: `SenseBlePeripheral.setTokens`
runs both through the app's `stringToBytes`, which is
`(digit(c, 16) << 4) + digit(c + 1, 16)` over the string. A live
`be489wifi` reports a 70-character SAT (35 bytes) and a 92-character CAT
(46 bytes), both pure hex. The `catStar` response is hex too.

**1. `SECURE_CONNECTION_REQUEST`** — write, unencrypted:

```
connection_request_byte
uint16  min_version       = 1     (all big-endian)
uint16  max_version       = 2
uint16  max_packet_size   = 20
uint8   crypto_mode       = 2
client_random                     (12 random bytes)
```

These are fixed-width integers, **not CBOR**. The app builds the same bytes
by adding `0, 1, 0, 2, 0, 20, 2` to a `CborBuilder`, which works only because
CBOR encodes an integer below 24 as itself. Encoding a packet size of 24 or
more that way would corrupt the record. The field names come from libuweave's
`handle_connection_request_` (`device_channel.c`) and
`uw_channel_encryption_init_` (`channel_encryption.c`).

| Crypto mode | Meaning |
| --- | --- |
| `0` | passthrough — no encryption, and no random follows |
| `1` | Ed25519, unimplemented in libuweave |
| `2` | token (SAT) handshake, with a 12-byte random following |

The app has a second, unsecured variant (`setupUnsecureConnectionRequest`),
used for commissioning:

```
secure     00 01  00 02  00 14  02   + 12 random bytes
unsecure   00 01  00 01  00 14  00   + nothing
```

The **crypto mode** is what makes the second one unsecured. Its lower
`max_version` does not: schlage-uweave offers version 1 with crypto mode `2`
and runs fully encrypted sessions with a BE459 that way.

The lock replies with a connection confirm:

```
uint16  version
uint16  packet_size
uint8   flag                      (version 2 only)
server_random                     (12 random bytes)
```

Both locks observed here answered `00 02  00 14  <flag>`, so version 2 with
20-byte packets. The app reads `server_random` from `response[5:]` and tests
the flag, `response[4]`, in `checkNZRV` ("check non-zero random value").

**Check the version before using those offsets.** A version 1 reply has no
flag, in both libuweave and schlage-uweave, so `server_random` is
`response[4:]`. Reading one at the version 2 offsets takes the first random
byte as a flag and leaves an 11-byte random. Which version a BE459 or a BE479
chooses when offered both is untested.

It follows that a client offering only version 1 might never see the flag,
and so never need the fresh CAT described below. That is an inference, and
has not been tried on an Encode or Encode Plus.

**2. `EXTEND_SAT`** — mint a session token from the SAT macaroon:

```python
# The SAT is one CBOR byte string; the macaroon is its contents.
sat_macaroon = Macaroon.decode(cbor_decode_first_item(SAT))
sat_tag = sat_macaroon.tag
sat_macaroon.caveats.append(bytes([0x14]))  # caveat 20
sat_macaroon.tag = hmac_tag(1)
write(cbor_encode(sat_macaroon.encode()))
```

where

```python
def hmac_tag(i):
    inner = cbor_encode(bytes([i]) + client_random + server_random)
    outer = cbor_encode(bytes([20]) + inner)
    return hmac_sha256(key=sat_tag, msg=outer)[:16]
```

A macaroon is **two consecutive top-level CBOR items** — an array of
caveats, then the tag as a byte string — and *not* a two-element array. The
app's `Macaroon.encode` is
`CborBuilder().add(array).add(ByteString(tag)).build()`, and
`CborEncoder.encode(List<DataItem>)` writes each item in sequence;
`Macaroon.decode` reads them back as `listDecode.get(0)` and
`listDecode.get(1)` of the top-level stream. An encoder that emits
`[caveats, tag]` adds an array header the lock does not expect.

A real SAT bears this out: 35 bytes, first byte `0x58`, holding one
33-byte byte string, inside which are exactly two top-level items — a
2-element array and a 16-byte byte string.

`Macaroon.decode` also unwraps a byte string if it finds one in the first
position, so a macaroon may be nested one level deeper than expected.

Tags are HMAC-SHA256 truncated to 16 bytes
(`Macaroon.computeTag`).

In parallel, if `response[4] != 0`, the app asks the cloud for a fresh CAT:

```
POST {catStar}/catstar/{deviceId}
{"value": hex(bytes([response[4]]) + server_random)}
->  {"CAT": "<hex>"}
```

and uses that CAT in step 4 instead of the one from the device attributes.

Three things about this branch, from exercising it against a BE489WB:

- **`catStar` mints against anything.** It answered a request built with a
  flag byte of `0` and a nonce the lock never issued, returning a
  well-formed CAT. It has no way to know what a lock asked for, so it does
  not check. The endpoint is not what protects this.
- **The lock enforces the binding.** Offered that token, it dropped the
  link rather than authorizing. So the token is bound to the challenge, and
  a refusal here is that binding working rather than a malformed request.
- A minted CAT is a macaroon of the same two-item shape as the others,
  with more caveats — 13, against 6 for the `attributes.CAT` and 2 for the
  SAT. What they contain is unexamined.

`checkNZRV` is the **only** place in the app that calls `catStar`. There is
no TTL, no scheduled refresh and no caveat parsing for a time bound: the
app takes `attributes.SAT` and `attributes.CAT` straight from the device
document on each connection (`SenseBleDeviceService` is the single caller
of `setTokens`) and mints a replacement only when a lock asks. The
`attributes.CAT` differing in every push message is therefore the service
re-minting it per document, not a refresh protocol the client takes part
in.

The flag byte itself is never interpreted. `response[4]` appears exactly
twice, both inside `checkNZRV`: tested against zero, then written verbatim
as the first byte of the `catStar` request. Nonzero means "mint"; what the
value distinguishes is unknown, and only `0` has ever been observed.

**3. Session key derivation** — the lock's reply to step 2 must equal
`hmac_tag(2)`. The reply is the bare 16-byte tag, nothing around it:
`generateSessionData` is `Arrays.equals(response, computeHMACOutput(2))`
against the whole reply. The session secrets are then:

```python
ikm = bytes([2]) + client_random + server_random + sat_tag
salt = bytes(
    [
        0x00,
        0x8A,
        0x39,
        0x36,
        0x22,
        0x04,
        0x1F,
        0x5F,
        0x0F,
        0xC7,
        0x5D,
        0x97,
        0xDA,
        0xEE,
        0x6E,
        0x81,
        0xCB,
        0xBB,
        0x2B,
        0xC7,
        0x4F,
        0x9C,
        0xCC,
        0x91,
        0xE7,
        0x5E,
        0x77,
        0xA5,
        0x6B,
        0x4A,
        0x4B,
        0x05,
    ]
)
okm = hkdf_sha256(ikm, salt=salt, info=b"session key", length=32)
session_key = okm[:16]  # AES-128 key
session_id = okm[16:]  # 16 bytes, nonce prefix
```

The salt is hardcoded in the app
(`bluetooth/operations/SenseBlePeripheral.generateSessionData`).

**4. `AUTHORIZE_CAT`** — the first encrypted record:

```
CBOR map {1: 5, 2: 1, 16: {0: 2, 1: 0, 2: <cat_bytes>}}
```

In libuweave, param `0` is the auth mode (`1` pairing, `2` token), `1` is a
deprecated role and `2` is the token itself. For tokens a lock issued itself
when paired locally, schlage-uweave sends mode `1` and leaves out param `1`.

After this the session is usable and operation-specific RPCs follow.

### Record encryption

Every record after the session key exists is AES-128-EAX with a 96-bit tag:

```python
nonce = session_id + bytes([direction]) + counter.to_bytes(3, "big")
# direction 0x01 = app -> lock, 0x03 = lock -> app
# counter starts at 1 and increments per record, per direction
```

The ciphertext written is
`EAX(key=session_key, nonce=nonce, mac_size=96)` over the CBOR record, with
the tag appended; `pycryptodome`'s `AES.MODE_EAX` is wire-compatible with
BouncyCastle's `EAXBlockCipher` used by the app.

A dropped connection resets more than the counters.
`SenseData.resetCounters` clears the packet counter, both record counters
**and** the session key and id, so the next connection reruns the handshake
from step 1 and derives fresh secrets. Restarting the counters while keeping
the key would repeat nonces, which EAX does not survive: it is
encrypt-then-MAC over CTR, so one repeated nonce leaks the XOR of the two
plaintexts and undermines the tag.

**The counter is three bytes, big-endian**, per libuweave's
`channel_encryption.c`, which refuses to continue a session once it would
exceed 2^24 - 1. The app gets this wrong: it writes two zero bytes and then
`(byte) counter`, a truncating cast. The two agree up to 255. At 256 the app
wraps to 0, and from 257 it reuses nonces, while a lock following libuweave
would expect `00 01 00` at 256 and fail to decrypt. No session here has run
that long, so the behavior past 255 is unobserved on hardware.

A second variant encrypts commissioning payloads: `AES-EAX` with a 1-byte
nonce of `0x00` to encrypt and `0x01` to decrypt (`EAX.processAESEAX`). Its
key is the first 16 bytes of the SPAKE2 shared secret, according to
schlage-uweave and consistent with libuweave's `pairing_request.c`. Nonce
`0x00` covers the timestamp the client sends, and `0x01` the CAT and SAT the
lock returns.

### RPC envelope

The record is a CBOR map with integer keys:

| Key | Meaning |
| --- | --- |
| 1 | API id |
| 2 | Request id, echoed in the reply; called the *method* below |
| 3 | Error map, present only on failures |
| 4 | *(inside the error map)* error code |
| 5 | *(inside the error map)* error message |
| 16 | Params |
| 17 | Result |

API ids the app uses after pairing: `5` (authorization / CAT), `6`
(lock-state read), `8` (traits). libuweave names `8` as command execution,
and also defines `0` info, `2` and `3` pairing start and confirm, `9` setup,
and `24` and `25` access-control claim and confirm.

**Key 2 is a request id, not a method selector.** The app makes it look like
a selector, by hardcoding a value at every call site and never matching a
reply against it. But in libuweave the key is
`PRIVET_RPC_KEY_REQUEST_ID`: it is copied into the reply and plays no part in
dispatch. There, an API 8 call is dispatched on the trait and attribute alone.

The evidence from locks fits that. schlage-uweave authorizes with `3` where
the app sends `1`, and reads the access code length (trait 5, attribute 15)
with `4` where the app sends `2`; both work on its BE459. And sending the
"read" method to trait 4 here still performed the attribute's own operation.

Three consequences:

- **The method is no protection.** `4` does not make a call a read. Only the
  trait and attribute decide what happens.
- **It must be present.** libuweave will not reply to a request without one.
- An incrementing id should be accepted, but has not been tried. Sending the
  app's own values, tabulated below, is the conservative choice.

The app's values are reused across APIs and traits, so none of them
identifies an operation by itself.

| API | Method the app sends | Call | Params |
| --- | --- | --- | --- |
| 5 | 1 | authorize with a CAT | `{0: 2, 1: 0, 2: cat}` |
| 6 | 3 | read the lock state | none — the record is just `{1: 6, 2: 3}` |
| 8 | 2 | *see below* | `{0: trait, 1: attribute}`, or with a `2:` map |
| 8 | 3 | *see below* | `{0: trait, 1: attribute, 2: {...}}` |
| 8 | 4 | get an attribute | `{0: trait, 1: attribute}` |
| 8 | 5 | *see below* | `{0: trait, 1: attribute}` |
| 8 | 7 | set an attribute | `{0: trait, 1: attribute, 2: {0: value, 1: user_id_bytes}}` |

`user_id_bytes` is the 16-byte big-endian account UUID.

**Do not name a constant after a method.** Outside trait 4, the app mostly
sends `2` to read a lock config scalar, `3` to update and `5` to list. On
trait 4 — access codes — it sends `2` to *delete* a code, `3` to add,
overwrite or move the read cursor, and `5` to delete every code. On trait 3
it sends `2` both to check for history and to factory-reset the lock. The
number never carried the meaning; the attribute does.

`SenseBlePeripheral.requestDataWithRequest` hardcodes `4`, `saveData`
hardcodes `7`, `sendCATPostPairing` `1`. The exception is
`requestLockConfigGroupWithRequestId`, which takes the method as a
parameter — and both of its callers pass `2`, to read the access code
length (trait 5, attribute 15). The access code and credential command
factories use `2`, `3` and `5`.

**Errors can arrive at two levels.** A request the lock rejects outright
carries the error map at envelope key `3`. libuweave also has a second place:
the result of an API 8 call is a command object, and a command that ran and
failed is reported inside it, with envelope key `3` absent.

| Command object key | Meaning |
| --- | --- |
| 4 | state: `0` done, `1` in progress, `2` error, `3` queued, `4` cancelled |
| 5 | command id, when in progress or queued |
| 17 | the command's result, when done |
| 18 | the command's error map, when failed |

So a failed command would look like `{2: 7, 17: {4: 2, 18: {4: 5}}}`. No lock
has been seen to send one, but a client that checks only envelope key `3`
would take it for success. Treat a nonzero state as not done too.

The error codes are libuweave's `UwStatus` values (`uweave/status.h`). Four
have been reported from a BE459 by schlage-uweave: `2` invalid input, `5`
command not found (an attribute the lock lacks), `110` storage error, and
`145` pairing reset required.

How deep the payload sits depends on the API, and each app operation
hardcodes its own path into the reply.

| Reply to | Payload at |
| --- | --- |
| API 8, any method | `envelope[17][17]` |
| API 6, method 3 | `envelope[17][1][0][0][1]` |

For API 8 this holds for **writes as well as reads**:
`processLockDataResponse` is `envelope[17][17]`, and
`BleLockUnlock.processLockUnlock` reads the lock-state report out of
exactly that after a trait write. The operating-mode read is not an
exception — `processLockMode` indexes `envelope[17]` and then looks up
`OP_MODE`, which is itself `17`, so it is the same double index arriving at
a scalar rather than a map.

The lock-state read is the exception. `BleLockState.processLockState` walks
`envelope[17][1][0][0][1]` to reach the report, so a client cannot reuse
the API 8 path for it.

Every level of that path is a **CBOR map keyed by an unsigned integer**,
not an array. The whole chain is five `Map.get(UnsignedInteger)` calls
under six `(Map)` casts, with no `(Array)` cast and no `getDataItems()`
anywhere; in the bundled `cbor-java`, `get(DataItem)` exists only on `Map`,
and an array step would have had to appear as
`((Array) x).getDataItems().get(i)`.

Note that `17` is both the envelope's result key and the operating-mode key
inside a lock-state report, so "unwrap key 17 if it is there" is ambiguous
in general. It happens to be right for every API 8 reply.

### Traits and attribute IDs

Trait ids: `1` lock data, `3` history and factory reset, `4` access codes and
credentials, `5` lock config group, `6` access-point params.

> **Trait 3, attribute 3 is a factory reset.** It erases the lock's pairing,
> access codes and settings. schlage-uweave documents it from the app as
> `{1: 8, 2: 2, 16: {0: 3, 1: 3}}`, with no further parameters. Since the
> method is not what selects the operation, assume that *any* request for
> that attribute resets the lock, including one that looks like a read. Never
> sweep this trait.
>
> The history read is easy to get wrong here. schlage-uweave describes
> `{1: 8, 2: 3, 16: {0: 3, 1: <n>}}`, where `<n>` is the number of entries to
> fetch at once — in the same position as the attribute. Asking for **three**
> entries would therefore name the factory reset. Its BE459 accepts only `1`.
> None of this has been sent to a lock here.

Lock data (trait 1):

| Attribute | Direction | Meaning |
| --- | --- | --- |
| 0 | write | set lock state (see below) |
| 2 | read | manufacturer name |
| 3 | read | model name |
| 4 | read | serial number |
| 5 | read | main firmware version |
| 6 | write | set current time (epoch seconds) |
| 7 | read | current time |
| 12 | read | battery level |
| 15 | read | extended firmware versions |

The lock-state write sends `LockState.ordinal()`, the enum's declaration
index, not `getRawValue()`. The app's own declaration order is
`UNLOCKED(0)` through `DEADLOCKED(6)` with `INVALID(-1)` **last**, so for
every state that is ever written the ordinal equals the value. A
reimplementation should therefore send the numeric value — the ordinal is
an accident of the app's declaration order, and the only state where the
two differ, `INVALID`, is never written.

Lock config group (trait 5) — setters are consistently `getter - 1`:

| Read | Write | Setting |
| --- | --- | --- |
| 3 | 2 | beeper enabled |
| 5 | 4 | auto-lock time |
| 9 | 8 | alarm selection |
| 11 | 10 | alarm sensitivity |
| 13 | 12 | lock-and-leave enabled |
| 15 | — | access code length |
| 21 | 20 | timezone |
| 27 | 23 / 26 | operating mode (`23` normally, `26` to enable simultaneous mode, `27` on Sense Pro) |
| — | 28 | max user codes query |

Access codes (trait 4).

**The app only reads and writes codes over Bluetooth on a Sense.**
`SenseDeviceServiceProvider` picks the BLE service by device type: Selene
gets `NextGenDeviceBleService`, anything `isWifiLock()` gets
`DenaliBleDeviceService`, and everything else — which in practice means
`be479` — gets `SenseBleDeviceService`. All three branches, by the
access-code operations each references:

| Service | For | Access-code operations |
| --- | --- | --- |
| `SenseBleDeviceService` | `be479` | read, save, delete one |
| `DenaliBleDeviceService` | `isWifiLock()` | **delete all, and nothing else** |
| `NextGenDeviceBleService` | Selene | none — it deals in credentials |

`isSeleneCompatibleLock()` is a substring test for `gselent`, `gselsec`,
`sselent` and `sselsec` only, so `be499wifi2` does not match it and falls
through to `isWifiLock()`. An Encode Plus gets the Denali service.

So for an Encode, Encode Plus, Encode Lever, Arrive or Sense Pro —
**including one in BLE mode** — codes are the cloud's business, and the
only access-code call the app ever makes to such a lock over its radio is
the one that deletes all of them.

**At least one lock does not agree with the app about that.** A BE499WB2
(Jackalope) answers the read properly and hands over real records, with
field 2 matching a code its account holds, even though the app would never
ask it. So the capability exists on hardware the app does not use it on:
**that lock answers an access-code read its own app never issues to it.**
The trait is presumably common firmware while code management for a
Wi-Fi-family lock is routed through the cloud.

A BE459 serves it too: schlage-uweave reports adding, listing and deleting
codes on one. Whether the remaining models do is **unknown**. A BE489WB
appeared not to — it answered the select with `0` and then returned a map
that was not a record — but that reading is withdrawn: probing had deleted
that lock's access codes before those calls ran, so `0` is simply the right
answer for an empty store and says nothing about the model. The earlier
inference of a per-firmware difference rested on it and is withdrawn too.

> **The attribute is the operation, and the method does not protect you.**
> Sending *any* method to an attribute appears to perform that attribute's
> operation. A `METHOD_GET` to attribute 0 — a call that looks like a read
> by every other trait's convention — was present in two sweeps of a real
> lock, and both logged event 14, `ACCESS_CODE_USER_ADDED`. That is what
> [key 2 being a request id](#rpc-envelope) predicts. Treat the
> attribute as the whole of the request and send no attribute on this trait
> whose operation you do not intend.

The app pairs each attribute with exactly one method, so the app alone
tells you nothing about mismatched pairs. The pairs it sends, with the
operation the attribute carries:

| Attribute | Method the app uses | Params | Operation |
| --- | --- | --- | --- |
| 6 | 3 | `{0: <index>}` | set the read cursor |
| 5 | 4 | — | read the record at the cursor |
| 0 | 3 | record map | **add a code** |
| 4 | 3 | record map | **overwrite a code** |
| 1 | 2 | `{2: <code>}` | **delete that code** |
| 2 | 5 | — | **delete every code** |

Four of the six write. Only attributes 5 and 6 are safe, and 6 only
because selecting a record has no side effect of its own.

Reading is not a list, and not a per-index cursor either. The lock keeps
its own position: the app opens the walk **once** and then reads
repeatedly. `BleReadAccessCodeUsers` does, in order:

1. `requestTimeZone()` — trait 5, attribute 21, method 4.
2. `readAccessCodeLength()` — trait 5, attribute 15, **method 2**. The
   payload is a bare integer. **If it is `0` the app abandons the whole
   read** (`processAccessCodeLength` calls `completeAccessCodeUsersRead`),
   so a lock reporting no fixed code length is never asked for its codes
   at all.
3. `checkAccessCodeUsersAvailable()` — `{1:8, 2:3, 16:{0:4, 1:6, 2:{0:0}}}`,
   sent once. Note the inner map holds only `0: 0`: **no user id**, unlike
   every other write on API 8.
4. The reply's payload is a bare integer, and it is **not the number of
   records**. A lock holding one code answered `0` and a lock holding two
   answered `1`; schlage-uweave saw `1` from a lock holding three. That rules
   out a count of what remains, and fits a flag meaning "more than one", but
   three observations do not settle it.

   `isAccessCodeUsersAvailable` nonetheless requires it to be greater than
   zero before reading anything, so **the app as written cannot read a
   lock that holds a single code.** That looks like a slip rather than the
   protocol's rule, because the credential reader on this same trait does
   it the other way round — see below.
5. `readAccessCodeUser()` — `{1:8, 2:4, 16:{0:4, 1:5}}`, repeated while the
   record's key `10` is above zero. Attribute 6 is **not** rewritten
   between reads.

An implementation should read one record and then follow key `10`, rather
than gating on the select's answer. That is what the app itself does for
the other collection on this trait: `BleReadCredentialUsers` has **no
select at all**. It reads `{1:8, 2:4, 16:{0:4, 1:11}}` — attribute 11 —
and repeats while key `10` of the record is above zero, with
`CredentialCborParser.isMoreCredentialUsersAvailableToBeRead` checking the
payload is a map before indexing it rather than casting blind as the
access-code equivalent does. Same trait, same remaining-count key, read
first and follow.

Both the timezone and the code length are also parser inputs
(`AccessCodeCborParser.parse` takes them), so they are prerequisites for
making sense of a record even where they are not prerequisites for getting
one.

What sits at `envelope[17][17]` varies by call: a map for a lock-state
report or an access code record, a bare integer for the code length and
for the availability count. Anything walking replies generically has to
cope with both.

`GET`ting attribute 5 without that setup is not the app's sequence.

The record map is keyed the same in both directions
(`AccessCodeCborCommandFactory.getAccessCodeCborMap` writes it,
`AccessCode.parseAccessCodeData` reads it):

| Key | Type | Meaning |
| --- | --- | --- |
| 0 | byte string, 16 bytes | the code's UUID, big-endian |
| 1 | text string | friendly name |
| 2 | int | the code itself, as a number |
| 3 | byte string | `schedule1` |
| 4 | byte string | `schedule2` |
| 5 | int (bool) | blocked / disabled |
| 6 | int | activation, lock-local wall-clock seconds since `1970-01-01 00:00:00` (see Cloud Access codes) |
| 7 | int | expiration, lock-local wall-clock seconds since `1970-01-01 00:00:00` (see Cloud Access codes) |
| 8 | int | access code length — read only |
| 10 | int | records still to read — read only, on the reply |

Confirmed against a BE499WB2: all ten ids present on a real record, with
field 2 matching a code the account holds, the two schedules five bytes
each, `8` equal to the lock's configured length, and a code with no dates
carrying `6: 0` and `7: 4294967295`.

So **the lock stores the friendly name itself**; it is not a cloud-side
decoration. Keys 6 and 7 are written only when both an activation and an
expiration are set. Deleting one code is keyed by the code's value, not by
its UUID.

Note that the add and update records differ only in the attribute — `0`
against `4` — with method `3` for both. An off-by-one there overwrites
instead of adding.

Key `2` is a plain decimal number on every lock except **Sense Pro
(Walton)**, where the app treats it as packed hex. On the way out of the
lock, `AccessCode.parseAccessCode` branches on `isWaltonLock` and renders
the integer with `formatAccessCodeToHexaDecimal`: hex-encode it, uppercase
it, and if the result contains an `F`, keep only what follows the last
one — that is the code. If it contains no `F`, the hex digits are instead
reparsed as a decimal string and zero-padded to the code length. On the
way in, `SenseBleDeviceService` pads a code shorter than eight digits with
leading `F` nibbles to eight, then sends the decimal value of that
eight-nibble hex number:

```
"1234"  ->  "FFFF1234"  ->  4294906420     # what goes on the wire
4294906420  ->  "FFFF1234"  ->  "1234"      # and comes back
```

So on a Sense Pro the integer in key `2` is not the code, and a reader
that formats it as decimal gets a ten-digit number. Both sites are on the
CBOR paths — this radio record and the `RemoteCommand` cloud variant for
Sense — so nothing on the `storage/accesscode` REST path is known to do
this. Whether a Sense Pro's REST records are packed the same way is
untested; there is no Sense Pro on this account.

Keys in a lock-state response map:

| Key | Meaning |
| --- | --- |
| 0 | lock status (`LockState`) |
| 12 | battery state (`BatteryState`) |
| 14 | alarm selection (`AlarmState`) |
| 17 | operating mode (`LockMode`) |
| 21 | battery level |
| 25 | door state (`DoorState`) |
| 128 | dual-door pairing state |
| 129 | dual-door paired MAC address |
| 130 | dual-door config |

These are the keys `SimpleDataUtility` reads, and the same getters serve
both the lock-state read and the reply to a lock or unlock. Each one checks
`getKeys().contains(...)` first and falls back to `null` or `INVALID`, so a
report may omit any of them. Neither lock observed reports **25**, door
state, since neither has a door position sensor, so tolerating an absent
key is required rather than defensive.

A real report carries more than the app reads. From a BE489WB, verbatim:

```
{0: 0, 12: 0, 21: 41, 13: 0, 14: 0, 15: 0, 16: 0, 17: 1, 18: 1,
 19: 17, 20: '15.00.01367012'}
```

| Key | BE489WB | BE499WB2 | Note |
| --- | --- | --- | --- |
| 13 | `0` | `0` | unidentified |
| 15 | `0` | `3` | unidentified; differs by model |
| 16 | `0` | `0` | unidentified |
| 18 | `1` | `1` | unidentified, possibly a flag |
| 19 | `17` | `2` | unidentified; differs by model |
| 20 | firmware version | firmware version | main firmware version |
| 22 | absent | `2` | unidentified; Encode Plus only |

Nothing in the app reads any of these — grepping the whole 8.2.0 APK for a
lookup of those keys finds none — so what writes them cannot be settled
from the app, and they are recorded as observed rather than mapped. Key 20
is the same string trait 1 attribute 5 returns; the app fetches the
firmware version through that trait and ignores the copy in the report.

Keys 15, 19 and 22 differ between the two models but hold steady across
repeated reads of one lock, so they describe the lock — a capability or a
configuration — rather than its current state. That is as far as two locks
settle it.

Key 25, door state, has not been seen on either: neither lock has a door
position sensor fitted, so it remains unobserved rather than confirmed
absent.

Note that key 0 is read with `LockState.fromValue`, the raw value — the
read side treats the number as a value even though the write side sends an
ordinal. They agree for every state that is ever written.

Other param keys used during commissioning: `0` commission status /
SSID / host, `1` password, `2` WiFi security type (value `1` =
personal), `7` dual-door config, `10` network RSSI.

### Operation sequences

Each app operation is a small state machine over `BleOperations`. The
lock/unlock path, for example, is:

```
connect -> discover services -> subscribe RxData indications
  -> SECURE_CONNECTION_REQUEST
  -> EXTEND_SAT            (+ catstar fetch if response[4] != 0)
  -> AUTHORIZE_CAT
  -> LOCK_UNLOCK_COMMAND   (trait 1, attribute 0, value = LockState ordinal)
  -> parse lock state / battery / alarm / door state from result
  -> unsubscribe, disconnect
```

Operations the app implements, each a class in
`com.allegion.leopard.bluetooth.operations`:

commissioning (`BleCommission`), lock/unlock (`BleLockUnlock`), deadlock,
lock state (`BleLockState`), lock information (`BleLockInformation`),
settings read/write (`BleSaveSettings`), access codes (`BleSaveAccessCode`,
`BleDeleteAccessCode`, `BleDeleteAllAccessCode`, `BleReadAccessCodeUsers`),
credentials (`BleAddCredential`, `BleDeleteCredential`,
`BleDeleteAllCredential`, `BleReadCredentialUsers`), history
(`BleReadLogGroup`), time (`BleUpdateTime`), WiFi provisioning
(`BleStartScanForWifiNetworks`, `BleReadWifiNetworks`,
`BleConfigureWiFiCredentials`, `BleGetAccessPointInfo`,
`BleGetLockWifiMacAddress`, `BleGetJITRStatus`), firmware (`BleFirmware`,
`BleSendFWUpdateURL`), operating mode (`BleFetchLockMode`,
`BleEnableSimultaneousMode`), dual door (`BleDualDoorPairingSetup`,
`BleDualDoorPairing`, `BleDualDoorUnpairing`), delete (`BleDelete`), and
wake-up (`BleWakeUp`).

### Device discovery

Locks do **not** advertise the uWeave service UUID. Their advertisements
carry no service UUIDs at all, so a scan filtered on the uWeave service
finds nothing — on `bleak`, setting a service filter discards every
advertisement that lists no services, which is all of them.

The app does not filter either: its scanner leaves the `ScanFilter` list
null and calls `startScan(null, settings, callback)`, then matches on the
raw advertisement bytes in `onLeScan`.

What identifies a lock is the manufacturer-specific data under company id
**`0x013B`** (Allegion), which the app calls `companyData` with the company
id included:

| Offset | Bytes | Meaning |
| --- | --- | --- |
| 0-1 | `3B 01` | company id, little-endian (`isAllegion`) |
| 2 | | protocol version (`VERSION_BYTE`) |
| 3-4 | | device platform (`MODEL_BYTE1` / `MODEL_BYTE2`) |
| 5 | | commissioning state, when offset 2 is `01` (`STATUS_BYTE`) |
| 6 | | security version, when offset 2 is `01` (`SECURITYVERSION_BYTE`) |
| 9-14 | | MAC address, in the order `attributes.macAddress` reports it |

The commissioning state at offset 5 is `1` factory-default-reset, `2`
commissioned, `3` unconnected; `isCommissioned()` is this byte equal
to `2`. So a client can tell a commissioned lock from one awaiting setup
without connecting.

Offsets 5 and 6 only mean that when the version byte is `1`. For any other
version the app reads a chain of TLV blocks instead, starting at offset 5:
at each position a length byte, then a protocol id, then that many bytes of
body, with a length of `0` ending the chain. Inside a matching block, byte
0 is the state and byte 1 the security version, and for the ENGAGE protocol
the top bit of that byte (`0x80`) is a dynamic-MTU flag.

**Nothing else in the payload is read.** Under version `1` the app takes
the flat layout above and never looks past offset 6, so neither the bytes
at 7-8 nor the four after the MAC are interpreted anywhere. Three scans of
one lock showed the MAC identical each time and the bytes after it
changing, so matching on the MAC is sound and reading anything into the
rest is not.

Subtract 2 from each offset for a stack that strips the company id, as
`bleak`'s `manufacturer_data` and Android's
`getManufacturerSpecificData` both do: the MAC is then at offset 7.

A live BE489WB advertised seventeen bytes under `0x013B` shaped like
`01 00 09 02 01 00 49 <6 MAC bytes> b5 00 00 00`, and the six bytes at
stripped offset 7 were exactly the MAC the cloud reported for that device.
Every field above checks out on it: stripped offset 0 is `01`, so the flat
layout applies; offsets 1-2 are `00 09`, the Denali platform; offset 3 is
`02`, commissioned, which it is; offset 4 is `01`.

The app reads the same six bytes by absolute position instead, slicing
advertisement bytes 14 to 20 (`BEGINNING_UID_INDEX` / `ENDING_UID_INDEX`),
which lands on them only because the preceding structures are a fixed
length. The structured lookup is the one to reimplement.

Platform bytes at offset 3-4, for the lock platforms:

| Bytes | Platform |
| --- | --- |
| `00 08` | Leopard |
| `00 09` | Denali — Encode |
| `00 17` | Jackalope — Encode Plus |
| `00 18` | Encode Lever |
| `00 29` | WKD — Arrive |
| `00 30` | Walton — Sense Pro |
| `00 31` | Gainsborough Selene Entrance |
| `00 32` | Gainsborough Selene Secure |
| `00 41` | Schlage Selene Entrance |

The enumeration continues through many other Allegion products that are
not locks.

The advertised MAC is the only identifier that survives every platform:
macOS reports its own Core Bluetooth handles rather than hardware
addresses, so a client there has nothing else to match a cloud device
against.

#### `macAddress` is not always the Bluetooth address

`attributes.macAddress` matches what the lock advertises on an Encode, but
not on an Encode Plus: a BE499WB2 advertised an address unrelated to the
`macAddress` its cloud document reported, while a BE489WB advertised the
one it reported. Matching on `macAddress` alone therefore cannot find an
Encode Plus at all.

The app knows this and carries a second attribute for it,
`attributes.deviceUid`. `SenseScanner` fills it in from the advertisement —
it is the same six bytes as the MAC above — and `Settings.saveLock` matches
a scanned lock against a stored one with
`isMacAddressSame(...) || isDeviceUidSame(...)`, where `isDeviceUidSame` is
gated on **both** devices being Jackalope-family. Consistent with that, a
live `be489wifi` document carries no `deviceUid` at all.

So a client should match on `deviceUid` when the document has one and fall
back to `macAddress`, which is what the app does. Two other places patch
`macAddress` across records specifically for a Jackalope BLE lock
(`SyncManager`, `DeviceApiService`), which is the same divergence showing
up again.

Confirmed on a live account: a `be499wifi2` reports both, with the
`deviceUid` equal to what that lock advertises and the `macAddress`
unrelated to it, while a `be489wifi` reports a `macAddress` matching its
advertisement and no `deviceUid` at all.

**One address, three spellings.** Normalise before comparing:

| Source | Form |
| --- | --- |
| `attributes.macAddress` | colon-separated, upper case — `AA:BB:CC:00:11:22` |
| `attributes.deviceUid` | bare hex, lower case, no separators — `aabbcc001122` |
| the advertisement | six raw bytes |

`deviceUid` is in that form because the app writes it with its own
`bytesToString`, which appends `Integer.toHexString(b & 255)` zero-padded
per byte and inserts nothing between them. A client that formats the
advertisement for display will likely produce a fourth spelling, so
comparisons want case folded and separators stripped. The same trap
applies to the serial number, which the cloud reports in lower case while
the lock advertises it in upper.

**The app never matches a lock to a cloud device by name.** Its scanner
only checks that a name is present at all, and the one place that compares
a name is `isLegacyDevice`, a `contains("LEOPARD")` test for Sense-era
hardware. Both locks observed did advertise `SCHLAGE` followed by the last
eight hex digits of the serial — upper case, where the cloud reports the
serial in lower — but nothing in the app relies on that, so treat it as
observed rather than specified.

It is also not always there. A `be499wifi2` advertised with no name at all
in one scan and with the serial-derived name in others, so a client that
leans on the name will intermittently fail to find a lock it found a minute
earlier. That is the practical reason to prefer `deviceUid`, not just the
documentary one.

**Do not match on the advertised name regardless.** Several Schlage
devices advertise similar names, and picking the wrong one is not obvious:
step 1 of the handshake needs no secret, so a sibling device answers it
happily and then goes silent at step 2, because the SAT was issued for a
different lock. A mismatched device is indistinguishable from a protocol
bug. Decoding the platform bytes guards against this, since they identify
what answered.

`MultiLockScanner` / `ScanLocksManager` handle multiple locks in range.
