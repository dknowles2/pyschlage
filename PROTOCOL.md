# Schlage protocol reference

These are developer notes on the protocols that `pyschlage` uses. We got them
by reverse engineering the **Schlage Home Android app, version 8.2.0**
(`com.allegion.leopard`, decompiled with `jadx`). This document is for
contributors. It is not part of the published API documentation.

All of the data below comes from the app, except where the
[Bluetooth LE](#bluetooth-le) section names a different source. Where the app
and `pyschlage` do not agree, we treat the app as correct and record the
difference as a gap.

Allegion uses the name "Leopard" for the app. Each lock platform also has a
code name: Denali = Encode, Jackalope = Encode Plus, Walton = Sense Pro,
WKD = Arrive, Selene = Gainsborough/Schlage Selene.

## Contents

- [Cloud service](#cloud-service)
  - [Endpoints](#endpoints)
  - [Device type IDs](#device-type-ids)
  - [Model capabilities](#model-capabilities)
  - [Device attributes](#device-attributes)
  - [Enumerations](#enumerations)
  - [Remote commands](#remote-commands)
  - [Firmware manifests](#firmware-manifests)
  - [Access codes](#access-codes)
  - [Credentials (key fobs)](#credentials-key-fobs)
  - [Logs](#logs)
  - [Notifications](#notifications)
  - [Auto-lock times](#auto-lock-times)
  - [Scheduled locking](#scheduled-locking)
  - [Dual-door linked locks and Sense bridge linking](#dual-door-linked-locks-and-sense-bridge-linking)
  - [Sharing and users](#sharing-and-users)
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

The app has a JSON configuration in `classes*.dex`. It is not encrypted. It
names four services:

| Name | Base URL | Purpose |
| --- | --- | --- |
| `thinCloud` | `https://api.allegion.yonomi.cloud/v1/` | The main device API. `pyschlage.auth.BASE_URL` points here. |
| `catStar` | `https://catstar.allegion.yonomi.cloud/v1/` | Makes a new Cloud Access Token for one BLE session. |
| `payloadService` | `https://factory.allegion.yonomi.cloud/v1/` | "Payload 0" factory provisioning data, used during commissioning. |
| `firmwareService` | `https://api.allegionengage.com/api/` (version `3`) | Firmware manifests. |

Authentication is AWS Cognito SRP against user pool `us-west-2_2zhrVs9d4`
in `us-west-2`. `pyschlage.auth` does the same. Requests send the Cognito
access token as `Authorization: Bearer ...` and a fixed `X-Api-Key`. The two
`wss` endpoints also need `X-Web-Identity-Token: <Cognito ID token>`. See
[Push updates](#push-updates).

`pyschlage` uses `thinCloud`, `catStar` (for BLE session CAT minting), and
`firmwareService` (for firmware manifests). It does not use `payloadService`.

These are the paths in the Retrofit interfaces of the app. `{...}` are path
parameters. All are sent URL-encoded.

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

In the interfaces of the app, `limit` is not optional. All three list
endpoints that take it (access codes, fobs and logs) declare it as a plain
`int`. For access codes, the value is the capacity of the lock
(`attributes.maxUserCodes`) if the lock reports one. If not, the value is a
constant for each family: 250 for Arrive, Sense Pro and Selene, 100 for the
other Encode models, and 30 for all other locks. Fobs always use 250. The log
limit comes from a remote configuration value. `pyschlage` sends the same
`limit` for access codes: `Lock.max_user_codes` if it is reported and more
than zero, or else the family constant. `Lock.logs()` sends no `limit` unless
the caller gives one.

Notes on paths that `pyschlage` does not use:

- The access-code **storage** endpoints have all the REST create, read,
  update and delete methods. But only the list `GET` has a caller in the app.
  The write methods (`POST`, `PUT`, `DELETE`) are dead code in 8.2.0. Both
  lock families write through `devices/{id}/commands`, and `pyschlage` does
  the same. The storage `GET` is the only storage method that `pyschlage`
  uses.

  But the two families do not send the same body. Only one of the two
  formats is the same as `pyschlage`:

  | Family | Builder | `data` |
  | --- | --- | --- |
  | Denali and the other WiFi-mode locks | `RemoteAccessCodeCommand` | a JSON record: `accessCode`, `accessCodeLength`, `friendlyName`, `disabled`, `notificationEnabled`, `activationSecs`, `expirationSecs`, `schedule1`/`schedule2`, and `accesscodeId` on an update |
  | Sense and the legacy path | `RemoteCommand` | `CAT`, `userId`, `accessCodeLength`, and `accessCode` as a **CBOR command blob written as a hex string** (`AccessCodeCborCommandFactory.cborCommandForAccessCode`) |

  `AccessCode.to_json()` makes the first format. Thus, `pyschlage` matches
  the WiFi family, not Sense. In that format, there are two differences from
  the app. First, the app sends `schedule1`/`schedule2` only if the code has
  a schedule, but `pyschlage` always sends an all-day `schedule1`. Second, a
  delete in the app sends only `{accesscodeId}`, but `pyschlage` sends the
  full record.
- `?async=true` returns an `AsyncRemoteCommandResponse` with an `id` (and no
  `status` field). `POST devices/{id}/commands/{commandId}` (with no request
  body) is declared in the 8.2.0 app (`LockCommandApi.commandStatusRx`) and
  returns a `RemoteCommand` dict rather than a status enum, but has zero
  callers in 8.2.0 — the app never polls it. See
  [Remote commands](#remote-commands). `pyschlage` supports both synchronous
  and asynchronous commands (`send_async_command`, `get_command_status`,
  `update_firmware` / `update_lock_firmware`).
- `GET wss` and `GET users/wss` return `{clientId, wssUri, topics[], message}`
  for the MQTT-over-WebSocket push channel. See
  [Push updates](#push-updates).
- `clients` registers and removes the phone for push notifications.
  `notifications` has door-position and battery-life types, and also the
  on-unlock type that `pyschlage` uses. These are for the phone app, and the
  library has nothing that is the same.

### Device type IDs

`devicetypeId` is a model prefix and a transport suffix. The app matches with
`contains()`, so code must accept IDs with a suffix.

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

The product names and model numbers come from the `all_product_list_items`
array of the app. `be479` and `br400` are not in that list, because Schlage
no longer offers Sense and the adapter for new installations. The app calls
`br400` "Wi-Fi Adapter" in all of the UI. Only its internal class name
(`WebBridge`) and `DeviceType.BRIDGE` call it a bridge.

All IDs that we saw:
`be459{,ble,wifi}`, `be479`, `be489{,ble,ble2,ble3,wb,wb2,wb3,wifi,wifi2,wifi3}`,
`be499{,ble,ble2,wb,wb2,wifi,wifi2}`, `be889{,ble,wifi}`,
`fe789{,ble,ble2,wb,wb2,wifi,wifi2}`, `gselent{,ble,wifi}`,
`gselsec{,ble,wifi}`, `sselent{,ble,wifi}`, `sselsec{,ble,wifi}`.

The suffix gives the transport and the hardware generation. Generation 1 uses
the prefix with no suffix for the family, and `ble` / `wifi` for the
transport. Generations 2 and 3 ("McKinley" and "McKinley 2") use `wb<n>` in
place of the prefix with no suffix. This gives `wb2` / `ble2` / `wifi2` and
`wb3` / `ble3` / `wifi3`. Encode has three generations. Encode Plus and
Encode Lever have two. The other models have one. Sense has no suffixes. It
is always `be479`.

`be489wb`, `be499wb` and `fe789wb` (`wb` with no generation number) are
constants in 8.2.0, but no code uses them, and no `DeviceType` value maps to
them. The app does not say what `wb` means. The Schlage retail SKU for the
Encode deadbolt is BE489WB, and a real `be489wifi` reports `modelName`
`BE489WB1 619`.

The app has three different tests:

- `isWifiLock()`: the model *family* can use WiFi (`be459`, `be489`,
  `be499`, `be889`, `fe789`, Selene). `pyschlage.lock.Lock._is_wifi_lock()`
  does the same test, and the results are the same.
- `isRemote()`: the device is in WiFi mode *now*, which means that the
  suffix is `wifi`. For `be479`, the test is "has related devices" (a
  bridge).
- `isBle()`: the suffix is `ble`. For `be479`, the test is "no paired
  bridge".

A `selene_lock` feature toggle enables the Selene types. In the 8.2.0
configuration, this toggle is `false`.

### Model capabilities

Allegion puts the device types into families. A feature is enabled for a
family, not for one device type. The families are defined in
`utilities/sense_device_utilities/DeviceTypeUtilityKt`:

| Test | Includes |
| --- | --- |
| `isDenaliFamilyLock` | all `be489` IDs, all three generations |
| `isJackalopeFamilyLock` | all `be499` IDs |
| `isEncodeLeverFamilyLock` | all `fe789` IDs |
| `isWKDLock` | all `be459` IDs |
| `isWaltonLock` | all `be889` IDs |
| `isSeleneFamilyLock` / `isSeleneLock` | all `gselent`, `gselsec`, `sselent`, `sselsec` IDs |
| `isSenseLock` | `be479` |
| `isEncodeFamilyLock` | all IDs except `be479` and `br400` |
| `isMckinleyLock` | the generation 2 and 3 IDs of Encode, Encode Plus and Encode Lever |

These tests do not depend on the transport. This is not clear from the code.
`DeviceType.is()` has a special case for the *base* enum value of each
platform. `is(DENALI)` runs `isDenali()`, which is
`this == DENALI || this == DENALI_BLE || this == DENALI_WIFI`. Only the enum
values with an explicit suffix (`DENALI_BLE`, `DENALI_WIFI`, ...) use a plain
equality test. Thus, `is(DENALI)` means "any first-generation Encode, on any
transport", and `is(DENALI_BLE)` means only `be489ble`. The `...BLELock` and
`...WifiLock` tests use the values with a suffix, so they do depend on the
transport.

These are the feature gates in the app. All of them only change the app UI.
The service accepts the write in all cases. Thus, a gate shows that the lock
will probably reject or ignore the setting. It does not prove it:

| Feature | Gate |
| --- | --- |
| One-touch locking (lock-and-leave) | All families **except** Selene and Sense Pro |
| Built-in alarm (mode + sensitivity) | All families **except** Selene and Arrive |
| Built-in alarm on/off toggle | Selene only, in place of the above |
| Paging back through history | Encode, Encode Plus, Encode Lever, Arrive, Sense Pro (not Sense, not Selene) |
| Linked locks (dual door) | Selene Secure always; Selene Entrance when `pairedLockStatus == 1` |
| Variable-length access codes | `supportedFeatures.vlac >= 1`, **or** any Sense Pro |
| Scheduled locking | `supportedFeatures.scheduledLocking >= 1`, and on Encode Plus also firmware major >= 4 |
| Activity alarm, WiFi mode | `supportedFeatures.activityAlarm >= 1` |
| Activity alarm, BLE mode | firmware major >= 11 on `be489ble`, >= 3 on `be489ble2` and `fe789ble2`, otherwise allowed |
| WiFi firmware update command | `supportedFeatures.wifiUpdateCommand >= 1` |
| Auto-lock delays | For each family, see [Auto-lock times](#auto-lock-times) |

"vlac" means variable-length access code. Without it, each code on the lock
has exactly `accessCodeLength` digits. The user selects this length when the
lock is commissioned ("All future access codes you create for this lock will
be this length"). With it, each code can have 4 to 8 digits.

`isLockInWifiMode()` compares with the list from `getWiFiLockListL()`. This
list has `be459wifi`, `be489wifi`, `be489wifi2`, `be489wifi3`, `be499wifi`,
`be499wifi2`, `be889wifi`, `fe789wifi`, `fe789wifi2`, `gselentwifi` and
`gselsecwifi`. The two Schlage-branded Selene WiFi IDs are not in the list.
This is probably a mistake in the app, not a protocol rule.

### Device attributes

`GET devices/{id}` returns a device object. Top-level keys:
`deviceId`, `devicetypeId`, `name`, `modelName`, `physicalId`, `connected`,
`connectivityUpdated`, `created`, `lastUpdated`, `lastPersisted`, `role`,
`users[]`, `relatedDevices[]`, `attributes{}`.

A real device document also has `CAT`, `SAT`, `macAddress`, `serialNumber`
and `timezone` at the top level, and the same values in `attributes`.
`pyschlage.lock.Lock` reads `CAT` from the top level. This is why it finds
it.

These are the `attributes` keys that the app reads, and the
`pyschlage.lock.Lock` field for each one. `Lock` reads all of these from
`attributes`, except `modelName`, which it reads from the top level, and
`CAT`, as given above:

| Attribute | Type | `Lock` field |
| --- | --- | --- |
| `accessCodeLength` | int | `access_code_length` |
| `actAlarmBuzzerEnabled` | int (bool; `-1` when unsupported) | `act_alarm_buzzer_enabled` |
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
| `dualDoorComm` | object | `dual_door` |
| `keypadFirmwareVersion` | str | `keypad_firmware_version` |
| `lastTalkedTime` | ISO 8601 str or list[str] (UTC) | `last_talked_time` |
| `lockAndLeaveEnabled` | int (bool) | `lock_and_leave_enabled` |
| `lockState` | `LockState` enum | `lock_state`, `is_locked`, `is_jammed` |
| `lockStateMetadata` | object | `lock_state_metadata` |
| `macAddress` | str | `mac_address` |
| `mainFirmwareVersion` | str | `firmware_version` |
| `manufacturerName` | str | `manufacturer_name` |
| `maxSchedule` | str | `max_schedules` |
| `maxUserCodes` | int | `max_user_codes` |
| `modelName` | str | `model_name` |
| `opMode` | `LockMode` enum | `operating_mode` |
| `scheduleParams` | array | `schedules` |
| `serialNumber` | str | `serial_number` |
| `supportedFeatures` | object | `supported_features` |
| `timezone` | int/double (signed quarter-hours from UTC) | `timezone` |
| `wifiFirmwareVersion` | str | `wifi_firmware_version` |
| `M` | bool | — (app calls it `reachable`) |
| `L` | long | — (app calls it `time`) |

`supportedFeatures` is `{activityAlarm, scheduledLocking, vlac,
wifiUpdateCommand}`. All are int booleans. Each one is "on" when it is
`>= 1`, and is `0` when it is not present. See
[Model capabilities](#model-capabilities) for what each one controls.
`Lock.supported_features` gives them as a `SupportedFeatures` dataclass. They
are also in `get_diagnostics()`.

**`accessCodeLength` does not agree with the lock.** A real `be489wifi`
reports `0` here. Over Bluetooth, the same lock reports `4` for trait 5
attribute 15. The app uses this Bluetooth read to parse access codes, and
both codes on that lock have four digits. Thus, the cloud value is not the
length that is set on the lock. Do not read `0` as "variable because `vlac`
is set". We thought that before, but the Bluetooth read shows that it is
wrong. The parser of the app uses `-1` as a separate "not set" value.
`pyschlage` changes the values `<= 0` (`0` and `-1`) to `None` on
`Lock.access_code_length`.

Real API responses also have attributes that the app does not read
(`actAlarmState`, `actuationCurrentMax`, `alarmState`, `batteryChangeDate`,
`batterySaverConfig`, `batterySaverState`, `diagnostics`, `firmwareUpdate`,
`homePosCurrentMax`, `mode`, `periodicDeepQueryTimeSetting`, `psPollEnabled`,
`wifiRssi`, `adminOnlyEnabled`, `hardwareVersion`, `profileVersion`). All of
them except `diagnostics` are in the allowlist of `Lock.get_diagnostics()`.
`diagnostics` is redacted, except for its `noLoadVoltage`, `filterVoltage`
and `currentVoltage` values, because the other values change in each pushed
message (see [Push updates](#push-updates)). The voltages are integers,
almost certainly in millivolts (5319 on an Encode with four NiMH AA cells,
about 1.33 V for each cell). `battery_voltage` gives `noLoadVoltage`, which
the lock measures when the motor is stopped. `batteryLevel` is not reliable
with NiMH cells, so the voltage is useful.

`attributes.timezone` (declared as `Double` on `SenseDeviceAttributes`) is a
signed **quarter-hour** offset from UTC (`offset_seconds = value * 900`, i.e.,
`timedelta(minutes=15 * value)`), per `TimeUtility.getSecondsFromOffset` /
`TimeUtility.getOffsetFromSeconds`. For example, `-20` is UTC-05:00 and `-16`
is UTC-04:00. During BLE commissioning (`BleCommission`), the app computes
`TimeUtility.getTimeZoneOffset(TimeZone.getDefault())` from the phone's raw
(standard-time) offset and writes it via lock config group attribute `20`
(`SET_TIMEZONE`) alongside DST transition times; BLE reads use attribute `21`
(`REQUEST_TIME_ZONE`). The cloud value is a fixed offset that may or may not
include DST (e.g. a live `be489wifi` reported `-16` = UTC-04:00, which could
be EDT or AST). Because
the lock's clock follows DST, `Lock.timezone` must not be passed to
`TemporarySchedule.from_aware()` / `to_aware()` or used for `LockSchedule`;
use a `zoneinfo.ZoneInfo` for the lock's location instead.
`TimeUtility.NO_TIMEZONE = -999` is the app's sentinel for "no timezone". In
`SenseRemoteDeviceService`, the app explicitly overwrites `attributes.timezone`
with `-999` for Sense (`be479`) locks or any lock with non-empty
`relatedDevices` (bridged via `br400`), so the app treats the cloud value as
unreliable for these devices; the meaning of values such as `-60` is still
unknown. `pyschlage` mirrors this by returning `None` for `be479` and bridged
locks, as well as for `-999` or values outside the valid UTC offset range
`-48..56` (`-12:00` to `+14:00`). Note that `AccessCodeCborParser.parse` also
passes `attributes.timezone` to `Schedule.parseScheduleData` (stored as
`mTimezone`), though `Schedule.getBytes()` omits it and `getTimezone()` has no
callers.

Writes use `PUT devices/{id}` with `{"attributes": {...}}` (for device
attributes, via `pyschlage.lock.Lock._put_attributes`) or `{"name": "..."}`
(to rename the lock, via `Lock.set_name()` / `pyschlage.aio.Schlage.set_name()`).
The response is normally the full updated device; if a rename response omits
full device attributes, `pyschlage` updates `name` directly (matching
`LockSettingsViewModel.updateDeviceName`).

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
`PASSAGE_MODE` to unlocked, and `JAMMED` and `MOTOR_JAMMED` to jammed.
`UNKNOWN`, `INVALID` and a missing `lockState` give `None` for `is_locked`
and `is_jammed`. `Lock.lock_state` also exposes the raw `LockState` enum
(from cloud `attributes.lockState`, bridged `changelockstate` replies, and
BLE report key `0`).

`attributes.lastTalkedTime` is deserialized in Schlage Home 8.2.0 with
`StringOrArrayElement` (either an ISO-8601 UTC string such as
`"2022-12-20T22:46:11Z"` or a single-element list of strings) and parsed by
`LinkedLocksMainPageAdapter` as UTC (`yyyy-MM-dd'T'HH:mm:ss'Z'`). `pyschlage`
exposes it as `Lock.last_talked_time` (`datetime | None`, UTC-aware).

`SenseDeviceAttributes.Model` has four `modelName` values (`BE479CAM619`,
`BE479CEN619`, `BE489CAM619`, `BE489CEN619`) and maps all other values to
`INVALID`. These are not all the values that occur. A real `be489wifi`
reports `BE489WB1 619`. Also, `isValidModelName()`, which the app uses to
parse a commissioning QR code, accepts all strings that contain `be489`,
`be499`, `fe789`, `be459` or `be889`.

#### Built-in alarm configuration

Verified from Schlage Home 8.2.0 (`BuiltInAlarmSettingsPresenter`,
`UpdateBuiltInAlarmForceDoorUseCase`, `LockAction`, `SenseRemoteDeviceService`,
`BleSaveSettings`).

Cloud writes send `PUT devices/{deviceId}` with `attributes`:

- `alarmSelection`: `AlarmState` integer (`0` disabled, `1` activity /
  `LOCK_UNLOCK`, `2` tamper, `3` forced entry).
- `alarmSensitivity`: `1` (highest sensitivity) through `5` (lowest
  sensitivity), or `-1` when `alarmSelection` is `0` (`DISABLED`). Note that
  the Android UI slider inverts `1..5` to `5..1` for display; the wire value is
  `1` = high, `5` = low, with default `3` (medium).
- `actAlarmBuzzerEnabled`: int bool (`0`/`1`; `-1` or absent when unsupported).
  Omitted on Schlage Sense (`be479`) locks (`LockAction` calls the 2-arg
  `saveAlarmSettings`). Non-Sense locks always include it: `1` only when
  `alarmSelection` is `1` (`LOCK_UNLOCK`) and the buzzer is enabled, and `0`
  for all other modes (including `DISABLED` and `FORCED_ENTRY`).
- Selene forced-entry toggle (`UpdateBuiltInAlarmForceDoorUseCase`): enables
  with `alarmSelection: 3`, `alarmSensitivity: 3`, `actAlarmBuzzerEnabled: 0`;
  disables with `alarmSelection: 0`, `alarmSensitivity: -1`,
  `actAlarmBuzzerEnabled: 0`.

Over Bluetooth LE, `BleSaveSettings` writes `TRAIT_LOCK_CONFIG` (trait `5`)
attribute `8` (`ALARM_SELECTION`) and, when the alarm is not disabled,
attribute `10` (`ALARM_SENSITIVITY`). `BleSaveSettings` does not write
`actAlarmBuzzerEnabled` over BLE. `pyschlage` exposes cloud writes as
`Lock.set_alarm_mode()` (sync) and `pyschlage.aio.Schlage.set_alarm_mode()`
(async), and BLE writes via `BleBackend.set_setting()` with
`Setting.ALARM_SELECTION` and `Setting.ALARM_SENSITIVITY`.

### Remote commands

`POST devices/{id}/commands` with `{"name": <command>, "data": {...}}`.
The `RemoteCommand` model also has a top-level `deviceId` and `commandId`,
next to `name` and `data`. None of its factory methods set them.

The commands (`enums/RemoteCommandType`, except where the table says
differently):

| Command | Notes |
| --- | --- |
| `changelockstate` | `pyschlage` uses this for locks that are not in the WiFi family, which means each time that `Lock._is_wifi_lock()` is false: Sense, the adapter, and all unknown `devicetypeId` values. For WiFi-family locks, `pyschlage` uses `PUT devices/{id}`. |
| `getaccesscodes` | |
| `addaccesscode` | `pyschlage` uses this. |
| `updateaccesscode` | `pyschlage` uses this. |
| `deleteaccesscode` | `pyschlage` uses this. |
| `deleteallaccesscodes` | `pyschlage` uses this on WiFi locks (`data: {"deviceId": id}`). Unsupported on Sense bridged locks (`SenseRemoteDeviceService` rejects it). |
| `gethistory` | |
| `clearhistory` | `pyschlage` uses this for non-WiFi (bridged Sense) locks; WiFi locks use `DELETE devices/{deviceId}/logs`. Neither has a UI caller in 8.2.0, and the `clearhistory` `data` shape is inferred/unverified (no factory method in 8.2.0). |
| `updatelockdatetime` | `pyschlage` uses this for non-WiFi (bridged Sense) locks. Not supported on WiFi locks. |
| `updatelockfirmware` | `pyschlage` uses this via `?async=true`. |
| `linklock` / `unlinklock` | Sense WiFi Bridge (`br400`) <-> Sense (`be479`) lock pairing (**not** dual-door). `pyschlage` uses both. |
| `pinglock` / `pingbridge` | `pyschlage` uses both (`data: {}`). HTTP 2xx = reachable, HTTP 504 = disconnected. |
| `fwupdatebridge` | |
| `deletebridge` | |
| `getcredential` / `addcredential` / `updatecredential` / `deletecredential` / `deleteallcredential` | BLE CBOR command switch enum only (`CredentialCborCommandFactory`); never sent over cloud REST. |
| `updatefob` / `deletefob` / `deleteallfobs` | Cloud REST commands for Selene key fob credentials. These are **not** in `RemoteCommandType`: `updatefob` is a field default on `CredentialRequest`, and the other two are string constants in `UsefulConstants`. `pyschlage` uses all three. |

`data` fields that we saw in command bodies: `accessCode`, `accessCodeLength`,
`CAT`, `SAT`, `delayUpdate`, `deviceId`, `devicetypeId`,
`firmwareVersionURL`, `state`, `macAddress`, `numberOfRecords`,
`physicalId`, `startEpoch`, `userId`, `UUID`.

All commands that the app sends to a lock have `CAT` and `userId`, and most
also have `deviceId`. `pinglock` and `pingbridge` send an empty `data`, and
`updatelockfirmware` sends only `userId`, `firmwareVersionURL` and
`delayUpdate` (no `CAT`, `SAT` or `deviceId`). The
app gets the `CAT` from `attributes.CAT`. A device response also has the same
value at the top level, and `pyschlage` reads that copy.

Before the app sends `changelockstate`, it fetches the device again if the
last sync is more than one hour old. Then it sends the command with the
`CAT` from that response:

```java
(getSenseDevice().lastSynced() == Instant.MAX
 || Duration.between(getSenseDevice().lastSynced(), Instant.now()).toHours() < 1
 || !remoteCommand.getName().equals(RemoteCommandType.CHANGE_LOCK_STATE.getCommandName()))
    ? ...send as-is...
    : DeviceApiService.getLockRx(getDeviceId(getSenseDevice())).doOnSuccess(...)
```

There is no request that *refreshes* a CAT (see
[Session establishment](#session-establishment)). Thus, here the app reads a
token that it already has again. It does not get a new one. This is the only
place in the app that treats a `CAT` as a value that can expire.

The synchronous response is
`{"result": <any>, "error": {"statusCode": int, "message": str}}`.

For `changelockstate`, the `result` is the new state. The app reads it as a
device-attributes object or as `LockUnlockResponseData` (`state`,
`batteryLevel`, `alarmEnabled`, `updatedTime`). The app and `pyschlage` both
update the device state (`is_locked`, `is_jammed`, `battery_level`,
`alarm_mode`) from it. The app does **not** treat an `error` as a failure
only because it is present. It reads `error` only to make an exception
message when there is no `result`. When there is no `result`, `pyschlage`
does not change the state of the lock. It raises `UnknownError` with
`error.message`, if there is one.

For all other synchronous `/commands` calls (`linklock`, `unlinklock`,
`clearhistory`, `updatelockdatetime`, `pinglock`, `pingbridge`, access code
commands, and key fob commands), `pyschlage` checks the HTTP 200 JSON body
with `check_command_error()` and raises `UnknownError` (carrying
`error.message` and `error.statusCode`) when a non-empty `error` object is
present (ignoring `statusCode == 0` when `message` is empty or a non-null
`result` is present). `ping`, `ping_lock`, and `ping_bridge` treat a
`statusCode` of `504` as `False`.

On HTTP 4xx/5xx from `/commands`, `SenseCommandErrorAdapter` parses
`{"statusCode": int, "error": str, "failureMessage": {"errorCode": str,
"errorMessage": str}}` into `RemoteCommandException`, and synthesizes
`RemoteCommandException(statusCode=504)` on HTTP 504. Both the sync (`Auth`)
and async (`AiohttpTransport`) layers extract the error message in precedence
order `message` -> `failureMessage.errorMessage` -> `error` -> HTTP reason
phrase, raise `NotAuthorizedError` on HTTP 401/403, and expose `status_code`
and `failureMessage.errorCode` (`error_code`) on both `NotAuthorizedError`
and `UnknownError`. Note that the Android app only logs out on HTTP 401
(`SenseRetrofitBuilder.logoutOn401()`) and treats HTTP 403 like a revoked
guest share (similar to 404); callers of `pyschlage` can inspect
`NotAuthorizedError.status_code` to distinguish 401 from 403.

#### Maintenance commands

- **Clear history (`DELETE devices/{deviceId}/logs` and `clearhistory`)**:
  - WiFi-mode locks (`DenaliRemoteDeviceService`: Encode, Encode Plus, Encode
    Lever, Arrive, Sense Pro, Selene WiFi) use REST
    `DELETE devices/{deviceId}/logs` (`LockHistoryApi.clearAllHistory`, no
    query params, no body, empty response). `LockHistoryApiService` checks that
    `userId` is non-empty, but does not send it on the wire.
  - Bridged Sense locks (`SenseRemoteDeviceService`) send
    `POST devices/{deviceId}/commands` with
    `{"name": "clearhistory", "data": {"deviceId": ..., "CAT": ..., "userId": ...}}`.
    **Inferred/unverified:** `RemoteCommandType.CLEAR_HISTORY` exists only as
    an enum constant in 8.2.0 with no `RemoteCommand` factory method, so the
    `data` payload is inferred by analogy with `updatelockdatetime` (the
    legacy command counterpart to `gethistory`). Bridged-lock log clearing is
    untested against the live service.
  - Both `DELETE devices/{deviceId}/logs` and `RemoteCommandType.CLEAR_HISTORY`
    have **zero UI callers** in Schlage Home 8.2.0.
- **Update lock datetime (`updatelockdatetime`)**:
  - `RemoteCommand.updateDateTime(SenseDevice, userId)` sends
    `POST devices/{deviceId}/commands` with
    `{"name": "updatelockdatetime", "data": {"deviceId": ..., "CAT": ..., "userId": ...}}`.
  - No `startEpoch`, `time`, or `timezone` fields are sent; the cloud/bridge
    supplies the current time. `RemoteCommandResponse.result` is ignored; HTTP
    2xx means success (in the app, 5xx except 502 falls back to BLE
    `updateTimeRx`).
  - Supported only on **Sense (bridged)** locks (`SenseRemoteDeviceService`).
    Not supported on WiFi-mode locks (`DenaliRemoteDeviceService.updateTime()`
    throws `MethodNotSupportedThrowable`).
- **Ping lock (`pinglock`) and ping bridge (`pingbridge`)**:
  - `pinglock`: `POST devices/{deviceId}/commands` with
    `{"name": "pinglock", "data": {}}` (30 s timeout in `LockCommandApi`). Used
    for WiFi-mode locks (`DenaliRemoteDeviceService.getWifiConnectedLockStatus()`,
    skipped when `senseDevice.isGuest()`, and during remote firmware updates).
    `result` is ignored; HTTP 2xx indicates reachable and HTTP 504 is
    explicitly treated as `LOCK_DISCONNECTED_STATUS`.
  - `pingbridge`: `POST devices/{bridgeId}/commands` with
    `{"name": "pingbridge", "data": {}}` (5 s timeout in `CloudApi.pingBridge`).
    Used for the Wi-Fi Bridge / Adapter (`DeviceType.BRIDGE` / `br400`).
    `result` is ignored; HTTP 2xx sets `reachable(true)`. While the app catches
    all errors to set `reachable(false)`, `pyschlage` treats HTTP 504 as
    `False` and propagates other errors (such as 401/403 or 500) so auth and
    server failures are not silently masked.

#### Asynchronous commands

`POST devices/{id}/commands?async=true` accepts the same `RemoteCommand`
body (`{"name": <command>, "data": {...}}`) and returns an
`AsyncRemoteCommandResponse`:

```json
{
  "id": "<commandId>",
  "deviceId": "<deviceId>",
  "name": "<command>",
  "userId": "<userId>",
  "request": { "name": "<command>", "data": {} },
  "error": { "statusCode": 0, "message": "" }
}
```

There is **no `status` field** on `AsyncRemoteCommandResponse`; the app's
`hasResult()` checks whether `id` is non-empty.

`POST devices/{id}/commands/{commandId}` (exact HTTP method `POST`, no
request body) is declared in `LockCommandApi.commandStatusRx` and returns a
`RemoteCommand` (`{commandId, deviceId, name, data}`) with no status enum
(`pending` / `in_progress` / `completed` / `failed`). It has **zero callers**
in 8.2.0 — the app never polls `commands/{commandId}`.

#### WiFi firmware updates (`updatelockfirmware`)

`updatelockfirmware` is sent via `POST devices/{id}/commands?async=true`
(gated in the app on `isRemote()` and `supportedFeatures.wifiUpdateCommand >= 1`):

```json
{
  "name": "updatelockfirmware",
  "data": {
    "userId": "<userId>",
    "firmwareVersionURL": "<href>",
    "delayUpdate": 0
  }
}
```

`delayUpdate` is `1` (delayed) or `0` (immediate). Unlike some other
commands, `data` does **not** include `CAT`, `SAT`, or `deviceId`.

**Completion tracking in 8.2.0** (`DenaliRemoteDeviceService.writeFirmware`):

- When `delayUpdate == 1`: returns immediately once `sendAsyncCommand`
  succeeds.
- When `delayUpdate == 0`: subscribes to MQTT/WebSocket push updates
  (`SenseDeviceReportedEvent` for `deviceId`) until
  `attributes.mainFirmwareVersion == targetFirmware.version`, with a
  per-model timeout:
  - `be489wifi3` (Denali McKinley 2), Arrive (`be459*`), Selene
    (`gsel*` / `ssel*`): **1200 s**
  - Other McKinley WiFi (`be489wifi2`, `be499wifi2`, `fe789wifi2`): **480 s**
  - Sense Pro (`be889*`): **1500 s**
  - All other models (`be489wifi`, `be499wifi`, `fe789wifi`, etc.): **360 s**
- On MQTT timeout or error, the app performs **one** `GET devices/{id}` to
  check `mainFirmwareVersion == targetFirmware.version` and fails if it has
  not updated. There is no HTTP polling loop.

### Firmware manifests

The firmware manifest service lives at a separate base URL:
`https://api.allegionengage.com/api/`.

- **Endpoint**: `GET firmware/{lock_type}?v=3&page=1&sni={0|1}` (`v=3` and
  `page=1` are hardcoded in 8.2.0; an unused `GET firmware/{platformType}`
  declaration also exists).
- **Headers & authentication**: `Accept: application/json; version=3`. The
  initial request carries no `Authorization` or `X-Api-Key` header.
  `FirmwareRetrofitBuilder.getHttpClient()` registers
  `AWSTokenAuthenticator.REFRESH_TOKEN_AUTHENTICATOR`: when the manifest
  service challenges with HTTP 401, the app refreshes the Cognito session and
  retries once with `Authorization: Bearer <token>` (and `ReAuth: true`, no
  `X-Api-Key`), only logging out if the retry still returns 401. `pyschlage`
  mirrors this challenge-response flow (initial unauthenticated request,
  single retry on HTTP 401 with Cognito `Authorization: Bearer <token>` and
  no `X-Api-Key`). Connect/read timeout in the app is 30 s.
- **`sni` parameter**: `0` only for `be489wifi` with
  `mainFirmwareVersion < 11.00.000000` or `be499wifi` with
  `mainFirmwareVersion < 3.00.000000`; `1` for all other models and
  versions.
- **`{lock_type}` mapping** (`FirmwareApiService.endpointOf`):

| Device family / `devicetypeId` | `{lock_type}` |
| --- | --- |
| Sense (`be479`) | `sense2` |
| Wi-Fi Adapter (`br400`) | `sensegateway` |
| Encode (`be489*`, gen 1 / 2 / 3) | `be489wifi` / `be489wifi2` / `be489wifi3` |
| Encode Plus (`be499*`, gen 1 / 2) | `be499wifi` / `be499wifi2` |
| Encode Lever (`fe789*`, gen 1 / 2) | `fe789wifi` / `fe789wifi2` |
| Arrive (`be459*`) | `be459wifi` |
| Sense Pro (`be889*`) | `be889wifi` |
| Selene (`gselent*`, `gselsec*`, `sselent*`, `sselsec*`) | `gselentwifi`, `gselsecwifi`, `sselentwifi`, `sselsecwifi` |

- **Response schema**: JSON array of `Firmware` objects:

| Field | Type | Notes |
| --- | --- | --- |
| `version` | str | Firmware version string. |
| `name` | str | Display name. |
| `description` | str | Release notes / description. |
| `deviceType` | str | Device type string. |
| `isPublic` | bool | Whether the release is public. |
| `extendedVersion` | str | Mandatory if it contains `"M"`, optional otherwise (`"O"`). |
| `links` | array | `[{rel, href}]`; `firmwareVersionURL` is the `href` where `rel` equals `"self"` case-insensitively. |

### Access codes

`GET devices/{id}/storage/accesscode/` returns objects with these fields:

| Field | Type |
| --- | --- |
| `accesscodeId` | str (UUID) |
| `friendlyName` | str |
| `accessCode` | number, shown with leading zeros to `accessCodeLength` digits |
| `accessCodeLength` | int |
| `accessCodeSource` | int |
| `disabled` | bool / int |
| `activationSecs` | local clock time of the lock in seconds since `1970-01-01 00:00:00`, `0` means "no start" |
| `expirationSecs` | local clock time of the lock in seconds since `1970-01-01 00:00:00`, `0xFFFFFFFF` means "no end" |
| `schedule1`, `schedule2` | `{daysOfWeek, startHour, startMinute, endHour, endMinute}` |

`activationSecs` and `expirationSecs` are **not** real UTC epoch times. We
compared captures of the Schlage app and lock in EST (#607) and PST (#355).
They contain the local date and clock time of the lock as if it were UTC.
This is `calendar.timegm` of the naive local time, with no timezone offset
or DST rules. `schedule1`/`schedule2` also store the local hours and minutes
of the lock. We have not tested how the lock operates with a time in the DST
gap or in a repeated hour. Thus, `pyschlage.code.TemporarySchedule` stores
naive local datetimes of the lock. It has `from_aware()` and `to_aware()` to
convert with a known lock timezone.

`daysOfWeek` is a hex-string bitmask. Bit 6 (`0x40`) is Sunday, through bit 0
(`0x01`), which is Saturday. Thus, `"7F"` is all days.
`pyschlage.code.DaysOfWeek` does the same.

Write bodies also have `notificationEnabled` (int bool). The notification is
a separate object. See below.

`pyschlage` exposes `accessCodeSource` as `AccessCode.source` (`int | None`).
The Schlage Home 8.2.0 app treats codes with `accessCodeSource > 1` (or a
`friendlyName` containing `"Homekit-0000"`) as HomeKit access codes; Matter
access codes are not detected via `accessCodeSource` (the app detects them from
a zeroed 24-hex-char `accesscodeId` UUID prefix and synthesizes
`"MatterAccessCodes-0000<n>"` names). The app echoes `accessCodeSource` back in
REST write bodies when non-null; `pyschlage` writes through
`devices/{id}/commands` and does not send it.

### Credentials (key fobs)

Key fob credentials are supported only on the **Selene** family
(`gselent`, `gselsec`, `sselent`, `sselsec`, across all transport
suffixes; gated by `DeviceTypeUtilityKt.isSeleneLock` in the UI and
`isSeleneFamilyWiFiLock` -> `NextGenDeviceRemoteService` for cloud
routing). Maximum capacity is **250** credentials per lock.

#### Reading credentials

`GET devices/{deviceId}/storage/fob/?limit=250` returns an array of
`Credential` objects (a superset of access-code fields):

| Field | Type | Notes |
| --- | --- | --- |
| `fobId` | str | Credential UUID. `LockFobApiService` copies this to `uuid` (`accesscodeId`). |
| `accesscodeId` | str | Shared model field, overwritten from `fobId` on cloud read/update. |
| `friendlyName` | str | User-assigned name. |
| `credential` | str | Wire credential value (default `""`). |
| `credentialLength` | int | Credential length (default `-1` when unset; e.g. `16` for cached fobs). |
| `credType` | int | `CredentialType` ordinal (default `-1`; `LockFobApiService` sets `0` on read). |
| `disabled` | int (bool) | `1` for disabled, `0` for enabled (`BooleanIntegerElement`). |
| `activationSecs` | int | Epoch seconds (`LocalDateTimeLongElement` encodes the lock-local `LocalDateTime` using UTC offset 0, matching access-code `TemporarySchedule`; `0` or `0xFFFFFFFF` means no start). |
| `expirationSecs` | int | Epoch seconds (`LocalDateTimeLongElement` encodes the lock-local `LocalDateTime` using UTC offset 0, matching access-code `TemporarySchedule`; `0` or `0xFFFFFFFF` means no end). |
| `schedule1`, `schedule2` | object or null | `{daysOfWeek, startHour, startMinute, endHour, endMinute}`. |
| `accessCode`, `accessCodeLength`, `accessCodeSource` | various | Shared model fields for BLE / access-code conversion; not used by cloud fob responses. |

`credType` enum (`com.allegion.leopard.model.Credential$CredentialType`):

- `0` — `KEY_FOB` (physical key fob / NFC fob)
- `1` — `ACCESS_CODE`

There is **no separate `credType` value for NFC** in app version 8.2.0.
Physical NFC/RFID fobs on Selene locks are represented as `KEY_FOB` (`0`),
while Apple HomeKey is a separate mechanism (`UNLOCKED_BY_APPLE_KEY(52)` /
`LOCKED_BY_APPLE_KEY(53)`). The only `nfc` symbol in app code is log event
`DEADLOCK_BY_KEYPAD_NFC(67)`.

#### Cloud write paths vs. BLE

- **Adding credentials over cloud REST is not supported.**
  `NextGenDeviceRemoteService.addCredential()` delegates directly to
  `NextGenDeviceBleService.addCredential()` -> `BleAddCredential`, which
  puts the lock in BLE enrollment mode (`SET_ENROLLMENT_MODE`) for a
  physical fob/NFC tap and sends CBOR `ADD_CREDENTIAL`. Only after BLE
  enrollment completes does the app call `POST notifications?deviceId={id}`
  when the lock is in WiFi mode.
- The `RemoteCommandType` names `getcredential`, `addcredential`,
  `updatecredential`, `deletecredential`, and `deleteallcredential` are
  **never sent over cloud REST** — they are used solely as a switch enum
  for BLE CBOR command encoding (`CredentialCborCommandFactory`).
- **Update (`updatefob`)** via `POST devices/{deviceId}/commands`:

  ```json
  {
    "name": "updatefob",
    "data": {
      "fobId": "<uuid>",
      "friendlyName": "<name>",
      "disabled": 0,
      "credential": "<credential>",
      "credentialLength": 0,
      "credType": 0,
      "notificationEnabled": false,
      "notificationId": "<userId>_<fobId>",
      "activationSecs": 0,
      "expirationSecs": 4294967295,
      "schedule1": {"daysOfWeek": "7F", "startHour": 0, "startMinute": 0, "endHour": 23, "endMinute": 59},
      "schedule2": null
    }
  }
  ```

  `daysOfWeek` in `schedule1`/`schedule2` is formatted as 2-character
  uppercase hex (`"%02X"`). Unlike `updateaccesscode`, `notificationEnabled`
  is a JSON boolean and `notificationId` is included. (Quirk in app 8.2.0:
  `CredentialRequest.Builder.fromCredential` defaults `disabled` to `0` and
  never copies `credential.isBlocked`, though the wire field is an int
  `0`/`1`.) The response is the updated `Credential` JSON object; the app
  follows up with `PUT notifications/{userId}_{fobId}`.
- **Delete single (`deletefob`)** via `POST devices/{deviceId}/commands`:
  `{"name": "deletefob", "data": {"fobId": "<uuid>"}}`, followed by
  `DELETE notifications/{userId}_{fobId}` (ignoring 404).
- **Delete all (`deleteallfobs`)** via `POST devices/{deviceId}/commands`:
  `{"name": "deleteallfobs", "data": {"fobId": ""}}`.

#### Notifications and log attribution

Key fob notifications reuse the exact same `/notifications` endpoints and
`AccessCodeNotification` model as access codes: `notificationId` is
`"{userId}_{fobId}"`, `notificationDefinitionId` is `"onunlockstateaction"`,
`filterValue` is `friendlyName`, 409 Conflict on POST/PUT is resolved by
deleting and re-creating, and 404 on DELETE is treated as success. Note
that `LockFobApiService.getFobs()` does not hydrate notifications itself;
`pyschlage` hydrates them from `GET notifications?deviceId={id}` to match
`get_access_codes()`.

Log events `66` (`DEADLOCK_BY_FOB`), `67` (`DEADLOCK_BY_KEYPAD_NFC`), `74`
(`LOCKED_BY_FOB`), `75` (`UNLOCKED_BY_FOB`), `78` (`KEY_FOB_USER_ADDED`),
`79` (`KEY_FOB_USER_UPDATED`), and `80` (`KEY_FOB_USER_DELETED`) carry
`message.fobId`. The app matches `fobId` (falling back to `keypadUuid` when
`fobId` is empty) against cached credentials **case-insensitively with
hyphens stripped**.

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
| `message` | object **or** the string `"RESET_LOGS"` |

When `message` is an object:

| Field | Type |
| --- | --- |
| `eventCode` | int, see the table below |
| `action` | int: `-1` unknown, `0` read, `1` action, `4` cleared |
| `accessorUuid` | str, `ffffffff-...` when not applicable |
| `keypadUuid` | str, `ffffffff-...` when not applicable |
| `fobId` | str |
| `linkedDeviceSn` | str |
| `secondsSinceEpoch` | int |

A custom adapter reads `message`. It changes the string `"RESET_LOGS"` into
an entry with `action = cleared` and no event code.
`pyschlage.log.LockLog.from_json` maps it to event code 24 (`LOGS_CLEARED`)
and action 4 (`LOG_ACTION_CLEARED`). For all other `message` values that are
not objects, `LockLog.event_code` is `-1` (`UNKNOWN_EVENT_CODE`) and
`LockLog.action` is `-1` (`UNKNOWN_ACTION`).

The app has **two** names for each event code: an internal enum name
(`LockLog.Event`) and a string for the user. The string comes from
`res/raw/wifi_lock_log_messages.json` or `res/raw/ble_lock_log_messages.json`,
as the transport of the lock requires. `pyschlage.log.LOG_EVENT_TYPES` has
the same set of codes. But its strings do not follow one of the two names
consistently. 61 of the 85 are the enum name in sentence case. 14 are the
WiFi display string (5, 12, 13, 33, 47, 66, 67, 71, 72, 74, 75, 81, 82, 83;
for example, 5 `LOCKED_BY_SCHLAGE_BUTTON` is "Locked by 1-touch locking").
10 are neither (34, 46, 64, 65, 68, 69, 70, 73, 84, 85; for example, 73
`DPS_ERROR` is "Door position sensor faulty", but the app shows
"DPS Faulty"). Use `LockLog.event_code` as the stable identifier, and use
`LockLog.message` only as a helpful string.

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

An empty BLE cell means that the BLE string is the same as the WiFi string.
`—` means that the code has no BLE string. For a cleared history, the app
shows 24 (`ALL_LOGS_CLEARED`), not 255. The app shows 255 as "Unknown".

### Notifications

`GET notifications?deviceId={id}` returns
`{notificationId, userId, deviceId, devicetypeId, notificationDefinitionId,
active, filterValue, subType, elapsedTimeMinutes, createdAt, updatedAt}`
(`filterValue`, `subType`, and `elapsedTimeMinutes` are optional). The
`notificationDefinitionId` values in 8.2.0 are:

| Definition ID | `pyschlage.notification` constant |
| --- | --- |
| `onalarmstate` | `ON_ALARM` |
| `onactalarmstate` | `ON_ACTIVITY_ALARM` |
| `batterylifewarning` | `ON_BATTERY_LIFE_WARNING` |
| `onbatterylowstate` | `ON_BATTERY_LOW` |
| `onstatelocked` | `ON_LOCKED` |
| `onstateunlocked` | `ON_UNLOCKED` |
| `onstatedeadlocked` | `ON_DEADLOCKED` |
| `onunlockstateaction` | `ON_UNLOCK_ACTION` |
| `ondoorclosedlockunlocked` | `ON_DOOR_CLOSED_LOCK_UNLOCKED` |
| `ondooropenedlocklocked` | `ON_DOOR_OPENED_LOCK_LOCKED` |
| `ondooropenedlockdeadlocked` | `ON_DOOR_OPENED_LOCK_DEADLOCKED` |

- **Battery-life warnings (`batterylifewarning`)**: `NotificationPreference.SubType`
  defines three values for `subType`: `"moderate"`, `"limited"`, and `"early"`.
  In 8.2.0, the app creates these via `POST notifications?deviceId={id}` and
  updates them via `PUT notifications/{notificationId}?deviceId={id}` with
  `BatteryLifeNotificationRequest` (`{notificationDefinitionId, active, subType}`).
- **Door-position sensor (DPS) elapsed-time alerts**: the three door-sensor
  definitions (`ondoorclosedlockunlocked`, `ondooropenedlocklocked`,
  `ondooropenedlockdeadlocked`) carry `elapsedTimeMinutes` (an integer delay
  in minutes). The app creates them via `POST notifications?deviceId={id}` and
  updates them via `PUT notifications/{notificationId}` with
  `DPSNotificationRequest` (`{notificationDefinitionId, active, elapsedTimeMinutes}`).

`pyschlage.notification.OFFLINE_24_HOURS` (`offline24hours`) is **not** in
the 8.2.0 APK. It is possibly only on the server, only on iOS, or removed. We
keep it, because its removal would be a breaking change.

`pyschlage.lock.Lock.get_access_codes` expects notification IDs in the
format `"{user_id}_{access_code_id}"`. The template string `{{user-id}}_` in
the app confirms this format.

### Auto-lock times

The app shows a different set of auto-lock delays for each model. They come
from `res/values/arrays.xml`:

| Array | Used for | Seconds |
| --- | --- | --- |
| `auto_lock_keys_sense` | Sense | 0, 15, 30, 60, 120, 240 |
| `auto_lock_keys_encode_plus` | Encode Plus | 0, 15, 30, 60, 120, 240, 300 |
| `auto_lock_non_deadbolt_keys` | Encode Lever | 0, 5, 15, 30, 60, 120, 240, 360, 600 |
| `auto_lock_wkd_keys` | Arrive | 0, 15, 30, 60, 120, 240, 360, 600 |
| `auto_lock_walton_keys` | Sense Pro | 0, 30, 60, 120, 300, 600, 900, 1800 |
| `auto_lock_keys` | all other models: Encode, Selene | 0, 15, 30, 60, 120, 240, 360, 600 |

`LockSettingsViewModel.autoLockKeysForLockType()` checks the models in that
order. If no model matches, it uses `auto_lock_keys`. Thus, Encode and the
Selene types use the default list. The related `auto_lock_*_values` arrays
hold the display labels, not the values written to the lock. The `*_keys`
arrays hold the seconds.

`pyschlage.lock.AUTO_LOCK_TIMES` has the values of all six lists,
`(0, 5, 15, 30, 60, 120, 240, 300, 360, 600, 900, 1800)`.
`set_auto_lock_time()` checks the value against the list for the
`device_type` prefix of the lock. For unknown device types, it uses
`AUTO_LOCK_TIMES`.

### Scheduled locking

Scheduled locking automatically locks the door at a local wall-clock time on
selected days of the week. It is **lock-only** (there is no lock/unlock action
field).

#### Read schema (`attributes.scheduleParams` and `attributes.maxSchedule`)

`GET devices/{id}` returns `scheduleParams` and `maxSchedule` directly under
`attributes`:

- `attributes.maxSchedule` is a **string** (`SenseDeviceAttributes.maxSchedule`,
  e.g. `"2"`). The Android app defines `getMaxSchedule()` but never calls it;
  `pyschlage` parses it into `Lock.max_schedules` (`int | None`).
- `attributes.scheduleParams` is a list of `ScheduleParam` objects
  (`model/schedulelock/ScheduleParam`):

| Field | Type | Notes |
| --- | --- | --- |
| `scheduleNum` | int (byte) | 1-based slot index (`1` or `2`). |
| `startHour` | int (byte) | `0..23` (24-hour local clock; UI default `22`). |
| `startMinute` | int (byte) | `0..59` (UI default `0`). |
| `daysOfWeek` | str | 7-bit bitmask as a **2-char uppercase zero-padded hex string** (`"00"`..`"7F"`), serialized by `ByteStringElement`. Bit 6 (`0x40`) = Sun through bit 0 (`0x01`) = Sat. `ByteStringElement.deserialize()` uses `length / 2`, so 1-char hex strings fail in the Android app; always emit 2-char hex (`f"{n:02X}"`). |
| `disabled` | int | `0` = enabled, `1` = disabled (constructor default `-1`; app checks `disabled != 0`). |

Unlike `AccessCode` `schedule1`/`schedule2` (which have `endHour`/`endMinute`
for a time window and no `scheduleNum`/`disabled`), `ScheduleParam` is a
point-in-time trigger with `scheduleNum` and `disabled`, sharing only the
`daysOfWeek` bitmask format, `startHour`, and `startMinute`.

#### Capability gating

`DeviceSupportedFeatureUtilityKt.supportsScheduleLockingAndEnabled()` gates
scheduled locking on:

1. `attributes.supportedFeatures.scheduledLocking >= 1`, **and**
2. Either the lock is **not** in the Jackalope (Encode Plus) family
   (`be499`, `be499ble`, `be499wifi`, `be499wb2`, `be499ble2`, `be499wifi2`),
   **or** its firmware major version (integer before the first `.` of
   `attributes.mainFirmwareVersion`, `0` on parse error) is `>= 4`.

`FeatureToggles` defines `scheduled_locking`, but `getScheduledLocking()` has
no callers in 8.2.0.

#### Write path and read/write asymmetry

Writes use `PUT devices/{id}` (`DeviceApi.saveScheduleLockingSettings`), **not**
`POST devices/{id}/commands`. Note the nesting asymmetry between reads and
writes: reads expose `attributes.scheduleParams` and `attributes.maxSchedule`
(string) directly under `attributes`, whereas writes wrap them under
`attributes.scheduleLock` with plural `maxSchedules` (int):

```json
{
  "attributes": {
    "scheduleLock": {
      "maxSchedules": 2,
      "scheduleParams": [
        {"scheduleNum": 1, "startHour": 22, "startMinute": 0, "daysOfWeek": "7F", "disabled": 0},
        {"scheduleNum": 2, "startHour": 22, "startMinute": 0, "daysOfWeek": "00", "disabled": 1}
      ]
    }
  }
}
```

`ScheduledLockingViewModel.saveScheduledLocking()` hardcodes `maxSchedules: 2`
and always sends both slots (`scheduleNum` 1 and 2). `pyschlage` matches this
and always sends `maxSchedules: 2` with 2 slots (rejecting more than
`min(max_schedules, 2)` entries):

- **Enable 1 schedule**: slot 1 has `disabled: 0` with days/time; slot 2 has
  `disabled: 1`, `daysOfWeek: "00"`, `startHour: 22`, `startMinute: 0`.
- **Enable 2 schedules**: both slots have `disabled: 0`.
- **Delete 2nd schedule**: slot 2 remains in the array with `disabled: 1`,
  `daysOfWeek: "00"`, `startHour: 22`, `startMinute: 0`.
- **Disable all**: both slots have `disabled: 1` and `daysOfWeek: "00"`.

The app never sends a disabled slot (`disabled: 1`) with non-`"00"`
`daysOfWeek`; how lock firmware handles that combination is unverified.

After the `PUT`, the Android app does not immediately trust the response body;
it polls `GET devices/{id}` after 5 s, up to 3 times every 5 s, until
`attributes.scheduleParams` matches the sent values.

#### Validation and edge cases

- **Slot 1 is primary**: on read (`onViewCreated`), if `scheduleParams` is
  empty or `scheduleParams[0].disabled != 0`, the app treats scheduled locking
  as completely disabled. `pyschlage` therefore places enabled schedules before
  disabled schedules when serializing `scheduleParams`.
- **Time and days**: `startHour` is `0..23`, `startMinute` is `0..59`, and an
  enabled schedule must select at least one day (`daysOfWeek != "00"`).
- **Duplicates**: `isSameScheduleTimeSelected()` rejects saving when two
  enabled schedules have the same `startHour`, `startMinute`, and `daysOfWeek`.
- **Timezone**: `ScheduleParam` carries no timezone field; `startHour` and
  `startMinute` are plain local wall-clock times evaluated on the lock against
  its configured `attributes.timezone`.

### Dual-door linked locks and Sense bridge linking

Two distinct features are easy to confuse because of naming:

1. **`relatedDevices` and `linklock`/`unlinklock`** are strictly for pairing a
   **Schlage Sense (`be479`)** lock with a **Sense WiFi Bridge (`br400`)**.
   Zero dual-door classes in the app read or write `relatedDevices`,
   `linklock`, or `unlinklock`.
2. **Dual-door linked locks** are a **Selene** feature carried in
   `attributes.dualDoorComm` and updated via `PUT devices/{deviceId}`.

#### Sense WiFi Bridge (`relatedDevices`, `linklock`, `unlinklock`)

`SenseDevice` (`com.allegion.leopard.model.lock.data.SenseDevice`) and
`WebBridge` (`com.allegion.leopard.model.lock.data.WebBridge`) both expose
`@SerializedName("relatedDevices")` as `List<SenseDevice>` (there is no
separate `RelatedDevice` class in the app):

- On a Sense lock (`be479`), `relatedDevices` contains the paired bridge
  (`br400`); `SenseDevice.isRemote()` falls through to `hasRelatedDevices()`
  and `isBle()` falls through to `!hasRelatedDevices()`.
- On a bridge (`br400`), `relatedDevices` holds up to 2 linked Sense locks.
- `pyschlage` exposes `relatedDevices` as `Lock.related_devices`
  (`list[RelatedDevice]`, holding `device_id`, `device_type`, `name`,
  `physical_id`, and `role`).

Bridge pairing commands are sent to the **bridge's** device ID via
`POST devices/{bridge_deviceId}/commands` (`CloudApi.linkLockToBridgeRx` /
`CloudApi.unlinkLockToBridge`):

- **`linklock`**:

  ```json
  {
    "name": "linklock",
    "data": {
      "deviceId": "<lockId>",
      "devicetypeId": "<DeviceType>",
      "physicalId": "<macAddress>",
      "macAddress": "<macAddress>",
      "CAT": "<cat>",
      "SAT": "<sat>",
      "userId": "<ownerUserId>"
    }
  }
  ```

- **`unlinklock`**:

  ```json
  {
    "name": "unlinklock",
    "data": {
      "deviceId": "<lockId>",
      "devicetypeId": "<DeviceType>",
      "physicalId": "<macAddress>",
      "macAddress": "<macAddress>",
      "userId": "<ownerUserId>"
    }
  }
  ```

`CloudApiService` passes `senseDevice.ownerLockUser().getUserId()` as `userId`
and the lock's MAC address for both `physicalId` and `macAddress`. When
`lock.users` contains no owner entry, `pyschlage` falls back to the
authenticated caller's user ID. After `unlinklock`,
`CloudApiService.unlinkLockWithBridge` also sends a follow-up
`PUT devices/{lockId}` clearing attributes down to `modelName`, `serialNumber`,
`macAddress`, `deviceUid`, `sat`, and `cat`; `pyschlage` only sends the
`unlinklock` command and does not wipe attributes.

#### Sense WiFi Bridge (`br400`) discovery and management

Verified from Schlage Home 8.2.0 (`DeviceApi`, `CloudApi`, `CloudApiService`,
`WebBridge`, `WebBridgeAttributeGroup`, `WFAChangeNamePresenter`,
`WifiAdapterSettingsPresenter`, `BridgeFirmwareUpdateUtilityRx`,
`RemoteCommand`).

Endpoints:

- `GET devices?devicetypeId=br400` (`DeviceApi.getBridges` / `getBridgesRx`) —
  returns a JSON array of `WebBridge` objects. Exposed as `Schlage.bridges()`
  (sync) and `pyschlage.aio.Schlage.get_bridges()` (async).
- `GET devices/{bridgeDeviceId}` (`DeviceApi.getBridgeRx` /
  `CloudApi.getBridgeByDeviceId`) — returns a single `WebBridge` object.
  Exposed as `Bridge.refresh()` (sync) and `pyschlage.aio.Schlage.get_bridge()`
  (async).
- `PUT devices/{bridgeDeviceId}` (`CloudApi.updateBridge` /
  `CloudApi.updateTheBridgeName`) — renames or updates a bridge. In the app,
  `WFAChangeNamePresenter` sends the modified `WebBridge` object via
  `CloudApi.updateBridge`, which returns `WebBridge` (`updateTheBridgeName` is
  an unused Retrofit declaration returning `RemoteCommandResponse`).
  `pyschlage` sends `{"name": "<newName>"}` via `Bridge.set_name()` (sync) and
  `pyschlage.aio.Schlage.set_bridge_name()` (async).
- `POST devices/{bridgeDeviceId}/commands` with `name: "fwupdatebridge"`
  (`CloudApi.updateBridgeFirmware`, `RemoteCommand.updateBridgeFirmware`) —
  synchronous command (no `?async=true`) triggering a bridge firmware update:

  ```json
  {
    "name": "fwupdatebridge",
    "data": {
      "firmwareVersionURL": "<manifestSelfHref>",
      "userId": "<ownerUserId>"
    }
  }
  ```

  `BridgeFirmwareUpdateUtilityRx` reads `userId` from `bridge.users[0]`;
  `pyschlage` prefers an `"owner"` entry in `bridge.users`, falling back to
  the first user and then the authenticated caller's `user_id`. Firmware
  manifests for `br400` use `GET firmware/sensegateway?v=3&page=1&sni=1`.
  Exposed as `Bridge.get_available_firmware()` / `Bridge.update_firmware()`
  (sync) and `pyschlage.aio.Schlage.get_available_firmware()` /
  `update_bridge_firmware()` (async).
- `POST devices/{bridgeDeviceId}/commands` with `name: "deletebridge"` and
  `data: {"UUID": "<userId>"}` (`CloudApi.factoryResetBridge`,
  `RemoteCommand.factoryResetBridge`), followed by `DELETE devices/{bridgeDeviceId}`
  (`CloudApi.deleteBridge`) — factory-resets and deletes a bridge from the
  account (not exposed in `pyschlage`).

`WebBridge` fields (`WebBridge.java` + `WebBridgeAttributeGroup.java`):

| Wire key | Type | `Bridge` field |
| --- | --- | --- |
| `deviceId` | str | `device_id` |
| `devicetypeId` | str | `device_type` (defaults to `"br400"`) |
| `name` | str | `name` |
| `modelName` | str | `model_name` |
| `physicalId` | str | `physical_id` |
| `serialNumber` | str | `serial_number` |
| `role` | str | `role` (lowercased) |
| `created` | ISO 8601 str | `created` |
| `lastUpdated` | ISO 8601 str | `last_updated` |
| `users` | `list[LockUser]` | `users` (`dict[str, User]`) |
| `relatedDevices` | `list[SenseDevice]` | `related_devices` (`list[RelatedDevice]`) |
| `attributes.mainFirmwareVersion` | str | `firmware_version` |
| `attributes.bleFirmwareVersion` | str | `ble_firmware_version` |
| `attributes.manufacturerName` | str | `manufacturer_name` |

#### Selene dual-door linked locks (`attributes.dualDoorComm`)

Dual-door pairing and unpairing are **BLE-only** (`BleDualDoorPairing`,
`BleDualDoorUnpairing`, `LockAction.Command.DUAL_DOOR_UNPAIR`) — there is no
cloud link/unlink command for dual-door locks.

In cloud/WiFi responses, `SenseDeviceAttributes` deserializes
`@SerializedName("dualDoorComm")` (`com.allegion.leopard.model.dual_door.DualDoorComm`,
annotated `@Exclude` so it is omitted when serializing `SenseDevice`):

| Field | Type | `DualDoorConfig` field |
| --- | --- | --- |
| `pairingStatus` | bool | `paired` |
| `linkedDevMacAddr` | str | `linked_device_mac_address` |
| `config` | int (3-bit bitmask) | `unlock_together` (`1`), `lock_together` (`2`), `deadlock_together` (`4`) |

Over BLE, the app uses separate `@Exclude` fields (`pairedLockStatus` as `0`/`1`,
`pairedLockMacAddress`, `dualDoorConfig` with the same bitmask). To locate the
peer lock in the account, `LockSettingsViewModel.isMacAddressMatched()` matches
`linkedDevMacAddr` against other Selene locks' `attributes.deviceUid` (WiFi,
stripping `:` case-insensitively) or `attributes.macAddress` (BLE).

UI gating (`LockSettingsViewModel.shouldShowLinkedLock`): always enabled on
Selene Secure (`gselsec*`, `sselsec*`); shown on Selene Entrance (`gselent*`,
`sselent*`) only when already paired.

Updating the dual-door synchronization options uses `PUT devices/{deviceId}`
(`LockFobApi.updateLinkedLock` with `UpdateLikedLockRequest` — sic, typo in
the app's class name):

```json
{
  "attributes": {
    "dualDoorComm": {
      "config": 7
    }
  }
}
```

The response is the full updated `SenseDevice` document. `pyschlage` exposes
this as `Lock.set_dual_door_config()` (sync) and
`pyschlage.aio.Schlage.set_dual_door_config()` (async).
### Sharing and users

Verified from Schlage Home 8.2.0 (`InviteApi` / `InviteApiService`,
`LockUserApi` / `LockUserApiService`, `UserListUserCaseImpl`,
`EditUserViewModel`, `UserListViewModel`, `COHLockKebabMenuViewModel`).

#### Invitations

`InviteApi` defines four endpoints (Retrofit declares
`@Path(encoded = true, value = "urlencoded_...")`, meaning the caller supplies
already-encoded path segments; `pyschlage` encodes IDs with
`urllib.parse.quote(..., safe="")`):

- `GET invitations/` — lists all invitations for the account
  (`InviteApi.getAllRx()`). In 8.2.0, `UserListUserCaseImpl.pendingInvites()`
  calls `GET invitations/` and filters client-side by `invite.deviceId ==
  deviceId` (sorting by `expiresAt`). `pyschlage` matches this behavior in
  `Schlage.invitations()`, `Lock.invitations()`, and
  `aio.Schlage.get_invitations()`.
- `GET invitations/{deviceId}` — declared on `InviteApi` (`getAll(deviceId)`),
  no query parameters, unused in 8.2.0.
- `POST invitations/` — creates a new invitation (`InviteApi.add(Invite)`).
  The request body is a JSON-serialized `Invite` (`new Invite(name, deviceId,
  accessLevel)`). Because Gson serializes all 9 string fields with `""`
  defaults, the app sends all 9 keys with the other 6 set to `""`:

  ```json
  {
    "name": "Alice",
    "inviteId": "",
    "token": "",
    "deviceId": "<deviceId>",
    "accessLevel": "guest",
    "state": "",
    "expiresAt": "",
    "created": "",
    "lastUpdated": ""
  }
  ```

  Logical required fields: `name` (non-blank, not an email), `deviceId`, and
  `accessLevel` (`"admin"` or `"guest"` — never `"owner"`). The response is
  the created `Invite` object with `inviteId`, `token`, `state`, `created`,
  `expiresAt`, and `lastUpdated` populated.
- `DELETE invitations/{inviteId}` — revokes/deletes an invitation. No query
  parameters; returns an empty body / HTTP 204 (`Void`; the app's
  `SenseRetrofitBuilder.intercept204ErrorAsSuccess()` treats 204 as success).
- `POST devices` (`DeviceApi.add(AcceptInvite)` /
  `DeviceApi.addLockWithInviteRx(AcceptInvite)`) — accepts an invitation and
  adds the shared lock to the authenticated account. The request body is
  `{"invitationToken": "<token>"}`. The Retrofit interface declares a
  `SenseDevice` response, though `DeviceApiService.add()` / `addLockRx()` only
  read `deviceId` from it and immediately follow up with `PUT devices/{id}`
  (`patchLock`) to set the lock's local nickname (`{"name": "<nickname>"}`).
  `pyschlage` exposes `POST devices` as `Schlage.accept_invitation()` (sync)
  and `pyschlage.aio.Schlage.accept_invitation()` (async) without renaming the
  lock (use `Lock.set_name()` / `pyschlage.aio.Schlage.set_name()` to rename
  it), falling back to `GET devices/{id}`
  if the `POST` response omits full device attributes.

`Invite` response fields (all strings on the wire, defaulted to `""` in the
app):

| Field | Type | Notes |
| --- | --- | --- |
| `name` | str | Invitee display name. |
| `inviteId` | str | Unique invitation ID. |
| `token` | str | Invitation token used to accept the invite. |
| `deviceId` | str | Target lock device ID. |
| `accessLevel` | str | `"owner"`, `"admin"`, or `"guest"` (case-insensitive). |
| `state` | str | `"pending"` or `"accepted"` (case-insensitive). |
| `expiresAt` | ISO 8601 str | UTC timestamp (`yyyy-MM-dd'T'HH:mm:ss'Z'`). |
| `created` | ISO 8601 str | UTC timestamp (`yyyy-MM-dd'T'HH:mm:ss'Z'`). |
| `lastUpdated` | ISO 8601 str | UTC timestamp (`yyyy-MM-dd'T'HH:mm:ss'Z'`). |

#### Lock users

Listing a lock's users has no dedicated endpoint:
`LockUserApiService.getAllLockUsersRx(deviceId)` fetches `GET devices/{id}`
and reads `users[]` from the device document.

`LockUserApi` defines two write endpoints (`@Path(encoded = true, ...)`;
`pyschlage` URL-encodes `deviceId` and `userId`):

- `PUT devices/{deviceId}/users/{userId}` — updates a user's role on the lock.
  Request and response body use `LockUser`:

  | Primary key | Deserialization alternate | Type | Notes |
  | --- | --- | --- | --- |
  | `identityId` | `userId` | str | User UUID. |
  | `role` | `accessRole` | str | `"admin"` or `"guest"` on update (never `"owner"`). |
  | `friendlyName` | `name` | str | Display name. |
  | `email` | — | str | Email address. |

  Gson serializes using the primary field names (`identityId`, `role`,
  `friendlyName`, `email`) and accepts the alternates when deserializing.
  `pyschlage.user.User.from_json()` accepts both primary and alternate keys.
  Because the app always sends a populated `LockUser` taken from
  `SenseDevice.users`, sending empty `friendlyName`/`email` strings when a user
  is not cached may overwrite stored user metadata on the server; pass a `Lock`
  with cached `users` or explicit `name` and `email`.
- `DELETE devices/{deviceId}/users/{userId}` — removes a user from the lock.
  No query parameters; returns an empty body / HTTP 204. Does **not** delete
  notifications or access codes. (When a user deletes **themselves** in the
  app and the lock has a paired bridge whose primary user matches, the app
  first sends `unlinklock` to the bridge before calling `DELETE`.)

#### Permissions and roles

Top-level `role` on a device document (`Lock.role`) indicates the
authenticated user's role on that lock: `"owner"`, `"admin"`, or `"guest"`
(anything other than `"owner"` or `"admin"` is treated as `"guest"`). Both
`"owner"` and `"admin"` can access user management (`!senseDevice.isGuest()`).
Owners cannot be edited or removed via the UI, and invitations and role
updates only permit `"admin"` or `"guest"`.

### Push updates

The app subscribes to MQTT over WebSockets (`rx/mqtt`,
`remote/SenseDeviceMqttConnectionManager`). It updates the device state from
the pushed messages. It does not poll.

The rest of this document comes from the app. This section is different: we
**tested it on a real account** (one `be489wifi`). Where the code of the app
and the service do not agree, this section records what the service did.

#### Getting connection details

Both endpoints return the same `Topics` object:

```
{"clientId": str, "wssUri": str, "topics": [str, ...], "message": str}
```

| Endpoint | App method | Scope |
| --- | --- | --- |
| `GET wss?deviceId={id}` | `topicsFor(device)` | One lock. |
| `GET users/wss` | `topicsForUser()` | The full account. The app uses this path. |

The app calls both through `getApiWithIdToken()`. This adds
**`X-Web-Identity-Token: <Cognito ID token>`** to the usual
`Authorization: Bearer <access token>`. These are the only two paths in the
API that need more than the access token.

The app expects that `GET users/wss` can return HTTP 400, and tries again
(`DeviceApiService.handleTopicsForUserResponse`). The app treats all other
error statuses as fatal. Before it connects, it rejects a `Topics` with an
empty `wssUri` or `clientId` (`validateTopics`).

What `GET users/wss` returned:

```
clientId: <the account's user id, verbatim>
wssUri:   wss://<prefix>-ats.iot.us-west-2.amazonaws.com/mqtt?<7 SigV4 params>
topics:   ["thincloud/users/<user id>/devices/#"]
```

**The account endpoint returns one MQTT wildcard**, not the `reported` /
`desired` / `delta` set of three. If you filter the topic list by type, you
get no topics and subscribe to nothing. The app does the same as the
service. `Topics.reportedTopics()`, which `connectForMultipleDevices()`
gives to `subscribe()`, returns the list **with no filter**. Only the
`reportedTopic()` / `desiredTopic()` / `deltaTopic()` methods (one topic
each) match by substring, and they are for the per-device endpoint.
Subscribe to all topics that the service returns.

The wildcard includes `devices/#`, so one subscription receives updates for
all devices on the account.

#### Connecting

The app uses Paho MQTT through
`MqttAndroidClient(context, wssUri, clientId, MemoryPersistence)`:

| Setting | Value |
| --- | --- |
| Protocol | MQTT 3.1.1 (`setMqttVersion(3)`) |
| Clean session | true |
| Keep-alive | 1800 s |
| Automatic reconnect | false |
| Connection timeout | 0 |
| Subscribe QoS | 0 |

The `wssUri` is pre-signed, so it expires after some time. Automatic
reconnect is off. Thus, a client that stays connected for a long time must
fetch `Topics` again and connect again. The app discards retained and
duplicate messages (`RxMqtt.messageArrived`), because they are not current
state.

Subscribe only after the broker accepts the connection. If you send
SUBSCRIBE before CONNACK is processed, the subscribe seems to succeed, but
you receive no messages.

#### One client per account

`clientId` is the **user id** of the account, and it is the same on each
request. When a new connection uses the same client id, an MQTT broker
closes the existing session. Thus, only one push client for each account can
be connected at a time. A second client replaces the first. They do not
share the connection.

The Schlage Home phone app is such a client. We opened the app on the phone
of the account owner. The app and a second client disconnected each other
about every 7 seconds, and each connected again about 1.4 seconds later.
This continued until the session of the app closed: 9 cycles in about one
minute, and then the connection was stable. Updates still arrived between
the disconnects. This is the cause of the one-subscription-per-account
limit. It also means that push alone cannot replace polling, because push
becomes less reliable each time a person in the household opens the app.

#### Messages

The service publishes to `thincloud/users/{user_id}/devices/{device_id}`.
On the wildcard feed, there is no `/reported` suffix. Payload:

```
{"reported": { ...device document... }}
```

The inner document is a **full** device document, in the same format as
`GET devices/{device_id}`: `deviceId`, `devicetypeId`, `name`,
`modelName`, `physicalId`, `serialNumber`, `macAddress`, `timezone`,
`connected`, `connectivityUpdated`, `users`, `relatedDevices`, `CAT`,
`SAT` and a full `attributes` map. Size that we saw: about 2.8 KB.

Three problems to know:

- **`name` and `modelName` are the values from the device**, not the values
  that the user set. The REST API reported a lock with the `name`
  "Back Door" and the `modelName` "BE489WB1 619". Its pushed document
  reported "Encode" and "BE489WB". If you apply a pushed document without
  changes, you overwrite the values that the user set.
- **The payload contains the `CAT` and `SAT` tokens of the device**, and the
  `CAT` is different in each message. If you log these payloads, you log
  credentials.
- `attributes.diagnostics` changes in each message. Thus, a simple "did
  anything change?" comparison always says yes.

In pushed messages, we saw these `lockStateMetadata.actionType` values:
`thumbTurn` and `deepQuery`. `deepQuery` is a read of the lock by the
service, not a user action. On a refresh or update, if
`actionType == "deepQuery"`, `pyschlage` keeps the previous
`lockStateMetadata`. If `"deepQuery"` is the only metadata that it has seen,
`last_changed_by()` returns `None`.

The app reads the payload as `ReportedSenseDevice` (one `reported` field
that holds a `SenseDevice`). It compares `lockState`, `doorState`, the
firmware version and the dual-door pairing status with the values that it
has. Only then does it update and publish a `SenseDeviceReportedEvent`.

## Bluetooth LE

The BLE protocol is Google's **uWeave** (the Weave/"Privet" RPC stack from
Brillo). It sends CBOR-encoded RPC records through two GATT characteristics.
The session uses AES-EAX encryption and macaroon tokens for authorization.
Errors are uWeave error codes (`bluetooth/operations/support/UWeaveError`).

The app includes `com.google.android.apps.weave.gcd.security` (SPAKE2 over
P-224, HMAC-SHA256, SHA-256). The app uses it for the first pairing of a new
lock with the PIN of the lock. After pairing, the app does not use SPAKE2.
It uses tokens from the cloud. For local pairing, the Sense BE479 itself
issues the tokens.

**Sources.** The app shows which bytes it sends, but not always what they
mean. Two other sources give that data. This document names them each time
that it uses them:

- [libuweave](https://github.com/opticron/libuweave/tree/2e5e385654b74a5f934f93e899e53df0a81602cf),
  a third-party copy of Google's device-side uWeave stack. It gives the
  names of the fields. But the Schlage firmware possibly uses a different
  version. The Encode models use protocol version 2, and libuweave
  does not implement version 2.
- [schlage-uweave](https://github.com/huguesb/schlage-uweave/blob/bc0f676e470fd7a1b999a7e453cb31f18b6763ce/PROTOCOL.md),
  an independent Go implementation. Its author tested it on a BE459
  (Arrive). We tested its pairing exchange on a Sense BE479.

**Tested on hardware.** We tested the following operations on a BE489WB (Encode,
first generation) and a BE499WB2 (Encode Plus, second generation):
discovery, the handshake, the session cipher, the trait reads, the lock
config reads, the lock-state read, a lock and an unlock that moved the bolt,
and a setting write that we read back and then set back. The most important
step is one that cannot pass by chance. The client calculated the tag that
it expected from step 2, and the lock replied with exactly that value. This
tests the macaroon extension, the tag calculation, the key derivation and
AES-EAX together, because the session then opened and all later records
decrypted.

That test has one limit, and anyone who implements this protocol must know
it. **The reply to a write cannot verify the write.** The reply is the lock
reporting its own state. Thus, a reversed `LockState` mapping gives a reply
that looks as correct as the reply from the correct mapping. If you reverse
both the value that you write and the value that you read, the round trip
still looks correct. A second read does not help, because the read is also
reversed. Only the movement of the bolt shows which mapping is correct. This
is important because here the two directions are correct for different
reasons. The write sends `ordinal()` and the read uses `fromValue`. If one of
them were wrong, a round trip would not show it.

**Local pairing on a Sense BE479.** Pairing was tested through an ESPHome
Bluetooth proxy. In the reply to pairing start (API `2`), result key `0`
held a negative session ID. The same integer was echoed in pairing confirm
(API `3`). Converting it to an unsigned value would change the CBOR record.

A fresh connection was opened with the tokens issued by the lock. Ownership
was claimed and confirmed (APIs `24` and `25`). The saved tokens were then
used to reconnect and read the bolt position.

**Local pairing gives two CATs.** Pairing confirm (API `3`) returns the first
one. The ownership claim (API `24`) returns the second one, and API `25`
confirms it. In libuweave, the key for the first CAT is in memory only
(`ephemeral_pairing_key`), and the key for the second CAT is in storage
(`client_authorization_key`). Thus, the first CAT uses auth mode `1`, and the
second CAT uses auth mode `2`.

A BE479 with firmware 4.31.0 stopped accepting the first CAT three days after
it was paired. The step 1 flag was `44`. The same lock then accepted the
second CAT in mode `2`, without a new CAT from the cloud, and returned its
bolt position. We did not find out what made the lock stop accepting the first
CAT. In libuweave, a restart of the lock has this effect.

**Minting a fresh CAT** remains untested. The flag at byte 4 of the step 1
reply was `0` on every attempt against both Encode models. Access codes over
Bluetooth are implemented only for a BE479. Logs are not implemented.

**We read access codes over Bluetooth on two models. The rest of that trait
is dangerous.** We read two real records from a BE499WB2, with all field ids
present. We read 11 records from a BE479CEN619, without field ids `6` and `7`.
Four of the six attributes of the trait write. One of them deletes all codes on
the lock. The method that you send seems to have no effect. Our tests on this
trait deleted all codes on a lock. Read
[Traits and attribute IDs](#traits-and-attribute-ids) before you send
anything to trait 4, or to trait 3, which has a factory reset.

One note about operation. The rule is clear: **if a lock does not answer, do
not assume a protocol failure. First find out which device was connected to
it a short time before.** We lost an afternoon on the framing layer, but the
cause was that a different device answered and not the correct lock.

The observation behind that rule is weaker than the rule, so we give it
here exactly. A BE489WB did not answer a request on a second connection. This
occurred about two minutes after it completed a full authorized session.
Tries at about five and thirteen minutes later succeeded. This looks like a
cooldown of unknown length, not a lockout.

Two things keep this an observation and not a rule. First, it seems to occur
only after an **authorized** session. In a different test, we connected many
times quickly, and each try stopped at step 2 with no CAT sent. The lock
accepted all of those connections. Second, we do not know that the lock
caused the silence. CoreBluetooth also disconnects at step 2 when a
peripheral handle is out of date or the radio conditions are bad. And this
was one failure, not a measured series.

To find the answer, run authorized sessions at measured intervals. For the
comparison without authorization, use a tool that stops at step 1.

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

Firmware update uses a different profile
(`res/raw/firmware_gatt_profile.json`): service
`1f6b43aa-94de-4ba9-981c-da38823117bd` with `RxLength`
(`048d8799-695b-4a7f-a7f7-a4a1301587fe`), `RxData`
(`66b7c7fd-95a7-4f89-b0ad-38073a67c46c`), `RxCRC`
(`507efc3f-9231-438c-976a-fa04427f1f8f`) and `RxACKNAK`
(`1dc15719-0882-4bad-ab0f-9aeab0600c90`), and `FWImageVersion`
(`bcde3b9e-3963-4123-b24d-42eccbb3a9c4`) in the General service.

The client subscribes to **indications** (not notifications) on `RxData`. It
writes `TxData` with the write type `WRITE_TYPE_DEFAULT` (acknowledged
writes).

### Packet framing

Each record is split into GATT writes of 20 bytes: a 1-byte header and up to
**19** bytes of payload.

The top bit of the header marks a control packet. The next three bits are a
sequence counter. It increases by one for each packet and goes back to 0
after 7. The low nibble gives the role of the packet:

| Low nibble | Meaning |
| --- | --- |
| `0xC` | single packet: the full record |
| `0x8` | first packet of a record in more than one packet |
| `0x0` | middle packet |
| `0x4` | last packet |
| `0x1` | connection confirm, the reply of the lock to a connection request (control) |

For a control packet, libuweave's `packet_header.h` gives these low-nibble
values: `0x0` connection request, `0x1` connection confirm and `0x2` error.

The connection-request packet is a special case. Its header is
`((counter + 8) << 4) | 0`, where `+ 8` is the control bit. The rest of the
packet is the raw connection-request body, written as one buffer that is not
split.

That header byte is the `connection_request_byte` at the start of the
request body in the next section. There is only one first byte, not two.
`SenseData.calculateConnectionRequestByte` makes it, and the operation puts
it before the body. Then `SenseData.setupDataWrite` writes the buffer with
no changes (`if (mConnectionRequest) writeCharList.add(writeData)`). It does
not split it into packets.

The app makes each header with text: it writes the two nibbles as text and
then parses the two characters as hex. Thus, the counter is always 0-7,
because a counter of two digits would push the role nibble out. The
calculation above gives the same result for all values that the app makes.

On receive, the app reads the low nibble as `header & 0x0F`. `0xC` and `0x1`
mean "full record". `0x8` starts a new buffer. `0x0` adds to the buffer.
`0x4` adds to the buffer and completes the record. The payload is always
`packet[1:]`.

Above the packet layer, the app also splits records into blocks of 1024
bytes (`MAX_WRITE_BLOCK_SIZE`). This is important only for firmware images.

**The 20-byte packet size is negotiated, and the app always asks for 20.**
The connection request gives a maximum packet size, and the reply of the
lock gives the size to use (see
[Session establishment](#session-establishment)). libuweave uses the smaller
of the value from the client and its own value. It rejects values below 20,
and its own default is 20.

The packet size does not depend on the ATT MTU. A BE489WB negotiated an ATT
MTU of 247, but it still required a 37-byte record in two framed writes. When
we sent the record as one write without framing, which fits the MTU, the
lock replied `fragmented`. That session had negotiated 20. The app also
always uses 20. `MAX_WRITE_CBOR_CHARACT_SIZE` is 19, and `setupDataWrite`
always sets `maxOffset = 19`. It does this although it reads a dynamic-MTU
bit from the advertisement (`isDynamicMtuSupported`). We have not tested if
a lock accepts more than 20 when you ask for more.

### Session establishment

The handshake has four steps. The `BleOperations` state machine of the app
runs them. `SAT` and `CAT` come from the cloud device attributes
(`attributes.SAT`, `attributes.CAT`) and are **hex** strings.
`SenseBlePeripheral.setTokens` gives both to the `stringToBytes` function of
the app, which is `(digit(c, 16) << 4) + digit(c + 1, 16)` over the string. A
real `be489wifi` reports a 70-character SAT (35 bytes) and a 92-character CAT
(46 bytes), both only hex. The `catStar` response is also hex.

**1. `SECURE_CONNECTION_REQUEST`**: write, not encrypted:

```
connection_request_byte
uint16  min_version       = 1     (all big-endian)
uint16  max_version       = 2
uint16  max_packet_size   = 20
uint8   crypto_mode       = 2
client_random                     (12 random bytes)
```

These are fixed-width integers, **not CBOR**. The app makes the same bytes
when it adds `0, 1, 0, 2, 0, 20, 2` to a `CborBuilder`. This works only
because CBOR encodes an integer below 24 as itself. With this method, a
packet size of 24 or more would make the record incorrect. The field names
come from libuweave's `handle_connection_request_` (`device_channel.c`) and
`uw_channel_encryption_init_` (`channel_encryption.c`).

| Crypto mode | Meaning |
| --- | --- |
| `0` | passthrough: no encryption, and no random bytes follow |
| `1` | Ed25519, not implemented in libuweave |
| `2` | token (SAT) handshake, followed by 12 random bytes |

The app has a second variant with no security
(`setupUnsecureConnectionRequest`). It uses it for commissioning:

```
secure     00 01  00 02  00 14  02   + 12 random bytes
unsecure   00 01  00 01  00 14  00   + nothing
```

The **crypto mode** removes the security from the second variant. Its lower
`max_version` does not. schlage-uweave asks for version 1 with crypto mode
`2`, and runs fully encrypted sessions with a BE459 in that way.

The lock replies with a connection confirm:

```
uint16  version
uint16  packet_size
uint8   flag                      (version 2 only)
server_random                     (12 random bytes)
```

Both locks that we tested replied `00 02  00 14  <flag>`: version 2 with
20-byte packets. The app reads `server_random` from `response[5:]`. It tests
the flag, `response[4]`, in `checkNZRV` ("check non-zero random value").

**Check the version before you use those offsets.** A version 1 reply has no
flag, in libuweave and in schlage-uweave. Thus, `server_random` is
`response[4:]`. If you read a version 1 reply at the version 2 offsets, you
read the first random byte as a flag and get only 11 random bytes. The BE479
returned a four-byte version 1 header without a nonce for initial pairing.
When offered both versions for the authenticated connection, it returned
17 bytes, consistent with version 2.

Thus, a client that offers only version 1 possibly never sees the flag, and
never needs the new CAT described below. We did not test this on an Encode
or Encode Plus.

**2. `EXTEND_SAT`**: make a session token from the SAT macaroon:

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

A macaroon is **two top-level CBOR items, one after the other**: an array of
caveats, and then the tag as a byte string. It is *not* an array with two
elements. In the app, `Macaroon.encode` is
`CborBuilder().add(array).add(ByteString(tag)).build()`, and
`CborEncoder.encode(List<DataItem>)` writes the items in sequence.
`Macaroon.decode` reads them back as `listDecode.get(0)` and
`listDecode.get(1)` of the top-level stream. An encoder that writes
`[caveats, tag]` adds an array header that the lock does not expect.

A real SAT confirms this. It has 35 bytes, and its first byte is `0x58`. It
holds one byte string of 33 bytes. In that byte string there are exactly two
top-level items: an array of 2 elements and a byte string of 16 bytes.

`Macaroon.decode` also removes an outer byte string if it finds one in the
first position. Thus, a macaroon can be one level deeper than expected.

Tags are HMAC-SHA256 cut to 16 bytes (`Macaroon.computeTag`).

At the same time, if `response[4] != 0`, the app asks the cloud for a new
CAT:

```
POST {catStar}/catstar/{deviceId}
{"value": hex(bytes([response[4]]) + server_random)}
->  {"CAT": "<hex>"}
```

The app then uses that CAT in step 4, not the CAT from the device
attributes.

We tested this path on a BE489WB. We found three things:

- **`catStar` makes a token for any value.** We sent a request with a flag
  byte of `0` and a nonce that the lock did not send. The service returned
  a valid CAT. It cannot know what a lock asked for, so it does not check.
  The endpoint does not give the protection.
- **The lock enforces the binding.** When we gave the lock that token, it
  disconnected and did not authorize the session. Thus, the token is bound
  to the challenge. If the lock refuses a token here, the binding works. It
  does not mean that the request was incorrect.
- A new CAT is a macaroon with the same two items as the other tokens, but
  with more caveats: 13, against 6 for the `attributes.CAT` and 2 for the
  SAT. We have not examined their contents.

`checkNZRV` is the **only** place in the app that calls `catStar`. There is
no TTL, no scheduled refresh and no caveat parser for a time limit. On each
connection, the app reads `attributes.SAT` and `attributes.CAT` from the
device document (`SenseBleDeviceService` is the only caller of `setTokens`).
It gets a new token only when a lock asks for one. The `attributes.CAT` is
different in each push message. This is because the service makes a new one
for each document. It is not a refresh protocol that the client takes part
in.

The app does not interpret the flag byte. `response[4]` occurs exactly two
times, both in `checkNZRV`. The app compares it with zero, and then writes it
without changes as the first byte of the `catStar` request. A value that is
not zero means "get a new CAT". We do not know what the different values
mean. We have seen `0` on the Encode models and `44` on a BE479.

**3. Session key derivation**: the reply of the lock to step 2 must be equal
to `hmac_tag(2)`. The reply is only the 16-byte tag, with nothing else.
`generateSessionData` is `Arrays.equals(response, computeHMACOutput(2))` on
the full reply. The session secrets are then:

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

The salt is a fixed value in the app
(`bluetooth/operations/SenseBlePeripheral.generateSessionData`).

**4. `AUTHORIZE_CAT`**: the first encrypted record:

```
CBOR map {1: 5, 2: 1, 16: {0: 2, 1: 0, 2: <cat_bytes>}}
```

In libuweave, param `0` is the auth mode (`1` pairing, `2` token), `1` is a
deprecated role, and `2` is the token. For tokens that a lock issued when it
was paired locally, schlage-uweave sends mode `1` and does not send param
`1`.

After this, the session is ready, and the RPCs for each operation follow.

### Record encryption

After the session key exists, each record uses AES-128-EAX with a 96-bit
tag:

```python
nonce = session_id + bytes([direction]) + counter.to_bytes(3, "big")
# direction 0x01 = app -> lock, 0x03 = lock -> app
# counter starts at 1 and increments per record, per direction
```

The written ciphertext is
`EAX(key=session_key, nonce=nonce, mac_size=96)` over the CBOR record, with
the tag at the end. The `AES.MODE_EAX` of `pycryptodome` gives the same bytes
as the BouncyCastle `EAXBlockCipher` that the app uses.

A lost connection resets more than the counters.
`SenseData.resetCounters` clears the packet counter, both record counters
**and** the session key and id. Thus, the next connection runs the
handshake again from step 1 and derives new secrets. If you reset the
counters and keep the key, the nonces repeat. EAX is not safe with a
repeated nonce. It is encrypt-then-MAC over CTR, so one repeated nonce shows
the XOR of the two plaintexts and makes the tag unsafe.

**The counter is three bytes, big-endian**, as in libuweave's
`channel_encryption.c`. libuweave stops a session before the counter goes
above 2^24 - 1. The app does this incorrectly. It writes two zero bytes and
then `(byte) counter`, a cast that cuts the value to one byte. The two agree
up to 255. At 256, the app goes back to 0, and from 257 it uses nonces
again. A lock that follows libuweave would expect `00 01 00` at 256 and
could not decrypt. No session in our tests ran that long, so we have not
seen what occurs on hardware after 255.

A second variant encrypts commissioning payloads. It uses `AES-EAX` with a
1-byte nonce: `0x00` to encrypt and `0x01` to decrypt (`EAX.processAESEAX`).
Its key is the first 16 bytes of the SPAKE2 shared secret. schlage-uweave
says this, and libuweave's `pairing_request.c` agrees. Nonce `0x00` is for
the timestamp that the client sends. Nonce `0x01` is for the CAT and SAT that
the lock returns.

### RPC envelope

The record is a CBOR map with integer keys:

| Key | Meaning |
| --- | --- |
| 1 | API id |
| 2 | Request id, sent back in the reply; below, we call it the *method* |
| 3 | Error map, present only on failures |
| 4 | *(in the error map)* error code |
| 5 | *(in the error map)* error message |
| 16 | Params |
| 17 | Result |

API ids that the app uses after pairing: `5` (authorization / CAT), `6`
(lock-state read), `8` (traits). libuweave calls `8` command execution. It
also defines `0` info, `2` and `3` pairing start and confirm, `9` setup, and
`24` and `25` access-control claim and confirm.

**Key 2 is a request id. It does not select a method.** The app makes it
look like a method selector, because it uses a fixed value at each call
site, and it never compares a reply with it. But in libuweave the key is
`PRIVET_RPC_KEY_REQUEST_ID`. libuweave copies it into the reply and does not
use it to dispatch. There, only the trait and the attribute select what an
API 8 call does.

The results from real locks agree. schlage-uweave authorizes with `3` where
the app sends `1`. It reads the access code length (trait 5, attribute 15)
with `4` where the app sends `2`. Both work on its BE459. And when we sent
the "read" method to trait 4, the lock still did the operation of the
attribute.

This has three results:

- **The method gives no protection.** `4` does not make a call a read. Only
  the trait and the attribute decide what occurs.
- **It must be present.** libuweave does not reply to a request without one.
- An id that increases should work, but we did not test it. The safe choice
  is to send the same values as the app, as given in the table below.

The app uses the same values on different APIs and traits. Thus, no value
identifies an operation alone.

| API | Method the app sends | Call | Params |
| --- | --- | --- | --- |
| 5 | 1 | authorize with a CAT | `{0: 2, 1: 0, 2: cat}` |
| 6 | 3 | read the lock state | none: the record is only `{1: 6, 2: 3}` |
| 8 | 2 | *see below* | `{0: trait, 1: attribute}`, or with a `2:` map |
| 8 | 3 | *see below* | `{0: trait, 1: attribute, 2: {...}}` |
| 8 | 4 | get an attribute | `{0: trait, 1: attribute}` |
| 8 | 5 | *see below* | `{0: trait, 1: attribute}` |
| 8 | 7 | set an attribute | `{0: trait, 1: attribute, 2: {0: value, 1: user_id_bytes}}` |

`user_id_bytes` is the 16-byte big-endian UUID of the account.

**Do not name a constant after a method.** On traits other than trait 4, the
app usually sends `2` to read a single lock config value, `3` to update, and
`5` to list. On trait 4 (access codes), it sends `2` to *delete* a code, `3`
to add a code, overwrite a code or move the read cursor, and `5` to delete
all codes. On trait 3, it sends `2` to check for history and also to do a
factory reset of the lock. The number never gave the meaning. The attribute
gives it.

`SenseBlePeripheral.requestDataWithRequest` always uses `4`, `saveData`
always uses `7`, and `sendCATPostPairing` uses `1`. The exception is
`requestLockConfigGroupWithRequestId`, which takes the method as a
parameter. Both of its callers give `2`, to read the access code length
(trait 5, attribute 15). The access code and credential command factories
use `2`, `3` and `5`.

**Errors can come at two levels.** If the lock rejects a request, the error
map is at envelope key `3`. libuweave also has a second place for errors.
The result of an API 8 call is a command object. If a command ran and
failed, the error is in that object, and envelope key `3` is not present.

| Command object key | Meaning |
| --- | --- |
| 4 | state: `0` done, `1` in progress, `2` error, `3` queued, `4` cancelled |
| 5 | command id, when in progress or queued |
| 17 | the result of the command, when done |
| 18 | the error map of the command, when it failed |

Thus, a failed command would look like `{2: 7, 17: {4: 2, 18: {4: 5}}}`. We
have not seen a lock send one. But a client that checks only envelope key
`3` would think that it is a success. Also treat a state that is not zero as
"not done".

The error codes are libuweave's `UwStatus` values (`uweave/status.h`).
schlage-uweave reports four from a BE459: `2` invalid input, `5` command not
found (the lock does not have the attribute), `110` storage error, and `145`
pairing reset required.

The depth of the payload depends on the API. Each operation of the app uses
a fixed path into the reply:

| Reply to | Payload at |
| --- | --- |
| API 8, any method | `envelope[17][17]` |
| API 6, method 3 | `envelope[17][1][0][0][1]` |

For API 8, this is true for **writes and for reads**.
`processLockDataResponse` is `envelope[17][17]`, and
`BleLockUnlock.processLockUnlock` reads the lock-state report from that path
after a trait write. The operating-mode read is not different.
`processLockMode` reads `envelope[17]` and then gets `OP_MODE`, which is also
`17`. Thus, it is the same two-level path, and it gets a single value and
not a map.

The lock-state read is the exception. `BleLockState.processLockState` reads
`envelope[17][1][0][0][1]` to get the report. Thus, a client cannot use the
API 8 path for it.

Each level of that path is a **CBOR map with unsigned integer keys**, not an
array. The full path is five `Map.get(UnsignedInteger)` calls with six
`(Map)` casts. There is no `(Array)` cast and no `getDataItems()`. In the
`cbor-java` library of the app, only `Map` has `get(DataItem)`. An array
level would have to be `((Array) x).getDataItems().get(i)`.

`17` is the result key of the envelope, and it is also the operating-mode key
in a lock-state report. Thus, the rule "use key 17 if it is there" is not
always correct. It is correct for all API 8 replies.

### Traits and attribute IDs

Trait ids: `1` lock data, `3` history and factory reset, `4` access codes and
credentials, `5` lock config group, `6` access-point params.

> **Trait 3, attribute 3 is a factory reset.** It erases the pairing, access
> codes and settings of the lock. schlage-uweave records it from the app as
> `{1: 8, 2: 2, 16: {0: 3, 1: 3}}`, with no other parameters. The method does
> not select the operation. Thus, assume that *any* request for that
> attribute resets the lock, also one that looks like a read. Never try all
> the ids of this trait.
>
> It is easy to make an error with the history read. schlage-uweave
> describes `{1: 8, 2: 3, 16: {0: 3, 1: <n>}}`, where `<n>` is the number of
> entries to fetch in one call. This value is in the same position as the
> attribute. Thus, a request for **three** entries would select the factory
> reset. Its BE459 accepts only `1`. We have not sent any of this to a lock.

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

The lock-state write sends `LockState.ordinal()`, which is the declaration
index of the enum. It does not send `getRawValue()`. The app declares
`UNLOCKED(0)` through `DEADLOCKED(6)` in order, and declares `INVALID(-1)`
**last**. Thus, for each state that the app writes, the ordinal is equal to
the value. A new implementation must send the numeric value. The ordinal is
correct only because of the declaration order of the app. The only state
where the two are different, `INVALID`, is never written.

Lock config group (trait 5). Each write attribute is the read attribute
minus 1:

| Read | Write | Setting |
| --- | --- | --- |
| 3 | 2 | beeper enabled |
| 5 | 4 | auto-lock time |
| 9 | 8 | alarm selection |
| 11 | 10 | alarm sensitivity |
| 13 | 12 | lock-and-leave enabled |
| 15 | — | access code length |
| 21 | 20 | timezone (signed quarter-hours from UTC) |
| 27 | 23 / 26 | operating mode (`23` usually, `26` to enable simultaneous mode, `27` on Sense Pro) |
| — | 28 | max user codes query |

Access codes (trait 4).

**The app reads and writes codes over Bluetooth only on a Sense.**
`SenseDeviceServiceProvider` selects the BLE service by device type. Selene
gets `NextGenDeviceBleService`. All `isWifiLock()` types get
`DenaliBleDeviceService`. All other types (in practice, only `be479`) get
`SenseBleDeviceService`. These are the three services, with the access-code
operations that each one uses:

| Service | For | Access-code operations |
| --- | --- | --- |
| `SenseBleDeviceService` | `be479` | read, save, delete one |
| `DenaliBleDeviceService` | `isWifiLock()` | **delete all, and nothing else** |
| `NextGenDeviceBleService` | Selene | none: it uses credentials |

`isSeleneCompatibleLock()` is a substring test for only `gselent`,
`gselsec`, `sselent` and `sselsec`. Thus, `be499wifi2` does not match it,
and goes to `isWifiLock()`. An Encode Plus gets the Denali service.

Thus, for an Encode, Encode Plus, Encode Lever, Arrive or Sense Pro (**also
in BLE mode**), the cloud manages the codes. The only access-code call that
the app sends to such a lock over Bluetooth is the call that deletes all
codes.

**At least one lock does not agree with the app about this.** A BE499WB2
(Jackalope) answers the read correctly and sends real records. Field 2
matches a code on its account. The app never asks this lock for codes. Thus,
the hardware can do this, but the app does not use it: **that lock answers
an access-code read that its own app never sends to it.** Probably the trait
is in common firmware, and the cloud manages codes for Wi-Fi-family locks.

A BE459 also supports it. schlage-uweave reports that it added, listed and
deleted codes on one. We do **not know** if the other models support it. A
BE489WB seemed not to support it. It answered the select with `0`, and then
returned a map that was not a record. But we withdraw that result. Before
those calls, our tests had deleted the access codes of that lock. Thus, `0`
is the correct answer for an empty store, and it tells us nothing about the
model. We also withdraw our earlier idea of a difference for each firmware,
because it came from that result.

> **The attribute selects the operation, and the method does not protect
> you.** If you send *any* method to an attribute, the lock seems to do the
> operation of that attribute. We sent a `METHOD_GET` to attribute 0 in two
> scans of all ids on a real lock. On other traits, that call is a read. Both
> times, the lock logged event 14, `ACCESS_CODE_USER_ADDED`. This agrees
> with [key 2 being a request id](#rpc-envelope). Treat the attribute as the
> full request. On this trait, do not send an attribute unless you want its
> operation.

The app always uses the same method with each attribute. Thus, the app does
not tell you what other method and attribute pairs do. These are the pairs
that it sends, and the operation of each attribute:

| Attribute | Method the app uses | Params | Operation |
| --- | --- | --- | --- |
| 6 | 3 | `{0: <index>}` | set the read cursor |
| 5 | 4 | — | read the record at the cursor |
| 0 | 3 | record map | **add a code** |
| 4 | 3 | record map | **overwrite a code** |
| 1 | 2 | `{2: <code>}` | **delete that code** |
| 2 | 5 | — | **delete all codes** |

Four of the six attributes write. Only attributes 5 and 6 are safe. 6 is safe
only because the select of a record does nothing else.

A read does not return a list. It also does not use a cursor for each index.
The lock keeps its own position. The app opens the read **one time** and then
reads again and again. `BleReadAccessCodeUsers` does these steps in order:

1. `requestTimeZone()`: trait 5, attribute 21, method 4.
2. `readAccessCodeLength()`: trait 5, attribute 15, **method 2**. The
   payload is only an integer. **If it is `0`, the app stops the full
   read** (`processAccessCodeLength` calls `completeAccessCodeUsersRead`).
   Thus, the app never asks a lock with no fixed code length for its codes.
3. `checkAccessCodeUsersAvailable()`: `{1:8, 2:3, 16:{0:4, 1:6, 2:{0:0}}}`,
   sent one time. The inner map holds only `0: 0`. It has **no user id**,
   unlike all other writes on API 8.
4. The payload of the reply is only an integer, and it is **not the number
   of records**. A lock with one code replied `0`, and a lock with two codes
   replied `1`. schlage-uweave saw `1` from a lock with three codes. Thus, it
   is not the number of records that remain. It could be a flag that means
   "more than one", but three results are not sufficient to be sure.

   But `isAccessCodeUsersAvailable` requires a value more than zero before it
   reads anything. Thus, **the app cannot read a lock that has only one
   code.** This is probably a mistake, not a protocol rule. The credential
   reader on the same trait does the opposite. See below.
5. `readAccessCodeUser()`: `{1:8, 2:4, 16:{0:4, 1:5}}`, sent again while key
   `10` of the record is more than zero. The app does **not** write attribute
   6 again between reads.

An implementation should read one record and then follow key `10`. It should
not depend on the answer to the select. The app does this for the other
collection on this trait. `BleReadCredentialUsers` has **no select**. It
reads `{1:8, 2:4, 16:{0:4, 1:11}}` (attribute 11), and reads again while key
`10` of the record is more than zero.
`CredentialCborParser.isMoreCredentialUsersAvailableToBeRead` checks that the
payload is a map before it reads from it. The access-code code does not
check. Same trait, same "records still to read" key: read first, and then
follow the key.

The timezone and the code length are also inputs to the parser
(`AccessCodeCborParser.parse` takes them). Thus, you need them to understand
a record, although you do not need them to get one.

The value at `envelope[17][17]` is different for each call. It is a map for a
lock-state report or an access code record. It is only an integer for the
code length and for the "available" value. Code that reads all replies in
the same way must accept both.

The app never sends a `GET` to attribute 5 without these first steps.

The record map has the same keys in both directions
(`AccessCodeCborCommandFactory.getAccessCodeCborMap` writes it, and
`AccessCode.parseAccessCodeData` reads it):

| Key | Type | Meaning |
| --- | --- | --- |
| 0 | byte string, 16 bytes | the UUID of the code, big-endian |
| 1 | text string | friendly name |
| 2 | int | the code, as a number |
| 3 | byte string | `schedule1` |
| 4 | byte string | `schedule2` |
| 5 | int (bool) | blocked / disabled |
| 6 | int | activation, local clock time of the lock in seconds since `1970-01-01 00:00:00` (see Cloud Access codes) |
| 7 | int | expiration, local clock time of the lock in seconds since `1970-01-01 00:00:00` (see Cloud Access codes) |
| 8 | int | access code length (read only) |
| 10 | int | records still to read (read only, in the reply) |

We confirmed this on a BE499WB2. All ten ids were in a real record. Field 2
matched a code on the account. Each schedule had five bytes. `8` was equal to
the code length of the lock. A code with no dates had `6: 0` and
`7: 4294967295`.

A BE479 sends fewer keys. Records from a BE479CEN619 had no keys `6`, `7` or
`8`. We added a code with an activation and an expiration. The lock accepted
it, but the record that it sent back had no dates. Thus, do not use dates on a
BE479: the code possibly works at all times. The lock kept one and two weekly
schedules correctly. Its key `10` was `1` for each record but the last, so it is
a flag and not a count. We also added and deleted codes, and the other codes did
not change.

A BE479CEN619 with no codes answers the select with `0`, and then answers the read
with command error `2567`: `{4: 2, 18: {4: 2567, 5: ""}}`. With one code or more,
it answers the select with `1`. If you delete a code that it does not have, it
sends command error `2563`.

A BE479CEN619 keeps 48 bytes of a name, in UTF-8. **Do not send a longer name.**
The lock accepts it, but byte 49 replaces the low byte of the code. We sent the
code `2448` with a name of 49 bytes that ended in `ab`, and the lock stored
`2475` (`0x990` became `0x9ab`). Thus, a code works that the user did not choose.
The lock also cuts a character that crosses the limit, so the name that it sends
back is not always valid UTF-8. It kept a name of 48 bytes in full.

Thus, **the lock stores the friendly name**. The cloud does not add it. The
app writes keys 6 and 7 only when an activation and an expiration are both
set. To delete one code, you send the value of the code, not its UUID.

The add record and the update record are different only in the attribute
(`0` and `4`). Both use method `3`. If you use the wrong attribute, you
overwrite a code and do not add one.

Key `2` is a plain decimal number on all locks except **Sense Pro
(Walton)**. There, the app treats it as packed hex. When it reads from the
lock, `AccessCode.parseAccessCode` checks `isWaltonLock` and formats the
integer with `formatAccessCodeToHexaDecimal`. This function changes the
integer to hex in upper case. If the result contains an `F`, the part after
the last `F` is the code. If it contains no `F`, the function parses the hex
digits again as a decimal string and adds leading zeros to the code length.
When it writes to the lock, `SenseBleDeviceService` adds leading `F` nibbles
to a code of less than eight digits, to make eight. Then it sends the decimal
value of that eight-nibble hex number:

```
"1234"  ->  "FFFF1234"  ->  4294906420     # the value sent to the lock
4294906420  ->  "FFFF1234"  ->  "1234"      # and the value read back
```

Thus, on a Sense Pro, the integer in key `2` is not the code. A reader that
formats it as decimal gets a ten-digit number. Both places are on the CBOR
paths: this Bluetooth record, and the `RemoteCommand` cloud variant for
Sense. We know of no code on the `storage/accesscode` REST path that does
this. We have not tested if the REST records of a Sense Pro use the same
packing. There is no Sense Pro on this account.

Keys in a lock-state response map:

| Key | Meaning |
| --- | --- |
| 0 | lock status (`LockState`) |
| 12 | battery state (`BatteryState`) |
| 14 | alarm selection (`AlarmState`) |
| 17 | operating mode (`LockMode`) |
| 21 | battery level |
| 25 | door state (`DoorState`) |
| 128 | dual-door pairing state (uint: `0` = unpaired, `1` = paired) |
| 129 | dual-door paired MAC address (bstr: raw bytes, formatted uppercase colon-separated) |
| 130 | dual-door config (uint/nint: 3-bit bitmask, or negative sentinel when unconfigured) |

`SimpleDataUtility` reads these keys. The same getters read the lock-state
read and the reply to a lock or unlock. Each getter first checks
`getKeys().contains(...)`, and returns `null` or `INVALID` if the key is not
there. Thus, a report can leave out any key. Neither lock that we tested
reports **25**, door state, because neither has a door position sensor.
Thus, code must accept a missing key. This is necessary, not only a
precaution.

A real report has more keys than the app reads. From a BE489WB, exactly:

```
{0: 0, 12: 0, 21: 41, 13: 0, 14: 0, 15: 0, 16: 0, 17: 1, 18: 1,
 19: 17, 20: '15.00.01367012'}
```

| Key | BE489WB | BE499WB2 | Note |
| --- | --- | --- | --- |
| 13 | `0` | `0` | not known |
| 15 | `0` | `3` | not known; different for each model |
| 16 | `0` | `0` | not known |
| 18 | `1` | `1` | not known, possibly a flag |
| 19 | `17` | `2` | not known; different for each model |
| 20 | firmware version | firmware version | main firmware version |
| 22 | not present | `2` | not known; Encode Plus only |

The app does not read any of these keys. A search of the full 8.2.0 APK
finds no code that reads them. Thus, the app cannot tell us what they mean,
and we record them as we saw them. We do not map them. Key 20 is the same
string that trait 1 attribute 5 returns. The app reads the firmware version
from that trait, and ignores the copy in the report.

Keys 15, 19 and 22 are different on the two models, but do not change
between reads of one lock. Thus, they probably describe the lock (a
capability or a configuration), not its current state. Two locks do not
tell us more than that.

Neither lock sent key 25, door state, because neither lock has a door
position sensor. Thus, we have not seen it. We do not know that it is
absent on other locks.

The app reads key 0 with `LockState.fromValue`, which is the raw value. The
read treats the number as a value, but the write sends an ordinal. They are
the same for each state that the app writes.

Other param keys that commissioning uses: `0` commission status / SSID /
host, `1` password, `2` WiFi security type (value `1` = personal), `7`
dual-door config, `10` network RSSI.

### Operation sequences

Each operation of the app is a small state machine over `BleOperations`. For
example, this is the lock/unlock path:

```
connect -> discover services -> subscribe RxData indications
  -> SECURE_CONNECTION_REQUEST
  -> EXTEND_SAT            (+ catstar fetch if response[4] != 0)
  -> AUTHORIZE_CAT
  -> LOCK_UNLOCK_COMMAND   (trait 1, attribute 0, value = LockState ordinal)
  -> parse lock state / battery / alarm / door state from result
  -> unsubscribe, disconnect
```

These are the operations that the app implements. Each one is a class in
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

The locks do **not** advertise the uWeave service UUID. Their advertisements
have no service UUIDs. Thus, a scan with a filter on the uWeave service finds
nothing. On `bleak`, a service filter discards all advertisements that have
no services, and that is all of them.

The app also does not use a filter. Its scanner leaves the `ScanFilter` list
null and calls `startScan(null, settings, callback)`. Then it matches on the
raw advertisement bytes in `onLeScan`.

A lock is identified by the manufacturer-specific data under company id
**`0x013B`** (Allegion). The app calls this data `companyData`, and it
includes the company id:

| Offset | Bytes | Meaning |
| --- | --- | --- |
| 0-1 | `3B 01` | company id, little-endian (`isAllegion`) |
| 2 | | protocol version (`VERSION_BYTE`) |
| 3-4 | | device platform (`MODEL_BYTE1` / `MODEL_BYTE2`) |
| 5 | | commissioning state, when offset 2 is `01` (`STATUS_BYTE`) |
| 6 | | security version, when offset 2 is `01` (`SECURITYVERSION_BYTE`) |
| 9-14 | | MAC address, in the same order as `attributes.macAddress` |

The commissioning state at offset 5 is `1` factory-default-reset, `2`
commissioned, or `3` not connected. `isCommissioned()` is true when this byte
is `2`. Thus, a client can know if a lock is commissioned or waits for setup,
without a connection.

Offsets 5 and 6 have this meaning only when the version byte is `1`. For
other versions, the app reads a chain of TLV blocks, from offset 5. At each
position there is a length byte, then a protocol id, then that number of
bytes of body. A length of `0` ends the chain. In a matching block, byte 0
is the state and byte 1 is the security version. For the ENGAGE protocol,
the top bit of that byte (`0x80`) is a dynamic-MTU flag.

**The app reads nothing else in the payload.** For version `1`, the app reads
the flat layout above and nothing after offset 6. Thus, the app does not use
the bytes at 7-8 or the four bytes after the MAC. In three scans of one lock,
the MAC did not change, and the bytes after it changed. Thus, a match on the
MAC is safe. Do not give a meaning to the other bytes.

If your Bluetooth stack removes the company id, subtract 2 from each offset.
`bleak`'s `manufacturer_data` and Android's `getManufacturerSpecificData`
both remove it. The MAC is then at offset 7.

A real BE489WB advertised seventeen bytes under `0x013B`, in the format
`01 00 09 02 01 00 49 <6 MAC bytes> b5 00 00 00`. The six bytes at offset 7
(after the company id is removed) were exactly the MAC that the cloud
reported for that device. All the fields above are correct on it. Offset 0
is `01`, so the flat layout applies. Offsets 1-2 are `00 09`, the Denali
platform. Offset 3 is `02`, commissioned, which is correct. Offset 4 is
`01`.

The app reads the same six bytes at fixed positions in the advertisement. It
takes advertisement bytes 14 to 20 (`BEGINNING_UID_INDEX` /
`ENDING_UID_INDEX`). This gets the MAC only because the structures before it
have a fixed length. A new implementation should use the structured lookup.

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

The list continues with many other Allegion products that are not locks.

The advertised MAC is the only identifier that is available on all
platforms. macOS reports its own Core Bluetooth handles and not hardware
addresses. Thus, on macOS, a client has no other value to match with a cloud
device.

#### `macAddress` is not always the Bluetooth address

On an Encode, `attributes.macAddress` is the same as the address that the
lock advertises. On an Encode Plus, it is not. A BE499WB2 advertised an
address that was not related to the `macAddress` in its cloud document. A
BE489WB advertised the address in its document. Thus, a match on
`macAddress` alone cannot find an Encode Plus.

The app knows this, and has a second attribute for it,
`attributes.deviceUid`. `SenseScanner` sets it from the advertisement. It is
the same six bytes as the MAC above. `Settings.saveLock` compares a scanned
lock with a stored lock with
`isMacAddressSame(...) || isDeviceUidSame(...)`. `isDeviceUidSame` applies
only when **both** devices are in the Jackalope family. This agrees with a
real `be489wifi` document, which has no `deviceUid`.

Thus, a client should match on `deviceUid` when the document has one, and on
`macAddress` if not. The app does this. Two other places in the app change
`macAddress` in records only for a Jackalope BLE lock (`SyncManager`,
`DeviceApiService`). This is the same difference again.

We confirmed this on a real account. A `be499wifi2` reports both. Its
`deviceUid` is the address that the lock advertises, and its `macAddress` is
not related to it. A `be489wifi` reports a `macAddress` that matches its
advertisement, and no `deviceUid`.

**One address, three formats.** Normalize the address before you compare:

| Source | Form |
| --- | --- |
| `attributes.macAddress` | colon-separated, upper case — `AA:BB:CC:00:11:22` |
| `attributes.deviceUid` | hex only, lower case, no separators — `aabbcc001122` |
| the advertisement | six raw bytes |

`deviceUid` has this format because the app writes it with its own
`bytesToString`. This function adds `Integer.toHexString(b & 255)`, with a
leading zero, for each byte, and puts nothing between them. A client that
formats the advertisement for display will probably make a fourth format.
Thus, ignore case and remove separators when you compare. The serial number
has the same problem. The cloud reports it in lower case, and the lock
advertises it in upper case.

**The app never matches a lock to a cloud device by name.** Its scanner only
checks that a name is present. The only place that compares a name is
`isLegacyDevice`, a `contains("LEOPARD")` test for Sense-era hardware. Both
locks that we tested advertised `SCHLAGE` followed by the last eight hex
digits of the serial number, in upper case. (The cloud reports the serial
number in lower case.) But the app does not use this, so treat it as a
result that we saw, not a specification.

Also, the name is not always present. A `be499wifi2` advertised with no name
in one scan, and with the name from the serial number in other scans. Thus,
a client that depends on the name sometimes cannot find a lock that it found
one minute before. This is the practical reason to use `deviceUid`, in
addition to the evidence from the app.

**Do not match on the advertised name in any case.** Many Schlage devices
advertise similar names, and it is not easy to see when you have the wrong
one. Step 1 of the handshake needs no secret. Thus, a different device
answers it and then stops answering at step 2, because the SAT is for a
different lock. A wrong device looks the same as a protocol bug. The platform
bytes prevent this, because they identify the device that answered.

`MultiLockScanner` / `ScanLocksManager` handle more than one lock in range.
