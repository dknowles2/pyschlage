"""Tests for the Bluetooth LE transport and backend."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Self, cast
from unittest import mock

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError
import cbor2
import pytest

from pyschlage.aio.backend import Setting
from pyschlage.aio.lock import Lock
from pyschlage.ble import backend, framing, uweave
from pyschlage.device import (
    AlarmMode,
    BatteryState,
    DoorState,
    LockState,
    OperatingMode,
)
from pyschlage.exceptions import BleSessionError, UWeaveError
from pyschlage.lock import DualDoorConfig

from .test_session import CAT, USER_ID, FakeLock, sat


class FakeBleakClient:
    """A bleak client that records writes and replays packets."""

    def __init__(self, device: Any = "AA:BB:CC:00:11:22") -> None:
        self.device = device
        self.writes: list[tuple[str, bytes, bool | None]] = []
        self.notified: list[str] = []
        self.unnotified: list[str] = []
        self.entered = False
        self.is_connected = True
        self._callback: Any = None

    async def __aenter__(self) -> Self:
        self.entered = True
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.entered = False

    async def start_notify(self, char: str, callback: Any) -> None:
        self.notified.append(char)
        self._callback = callback

    async def stop_notify(self, char: str) -> None:
        self.unnotified.append(char)

    async def write_gatt_char(
        self, char: str, data: Any, response: bool | None = None
    ) -> None:
        self.writes.append((char, bytes(data), response))
        await self.on_write(bytes(data))

    async def on_write(self, packet: bytes) -> None:
        """Hook for a subclass that answers. The base client stays silent."""

    def send(self, packet: bytes) -> None:
        """Delivers a packet as the lock would."""
        self._callback(None, bytearray(packet))


class FakeRadio(FakeBleakClient):
    """A bleak client that frames for, and answers as, a scripted lock."""

    def __init__(self, device: Any = "AA:BB:CC:00:11:22") -> None:
        super().__init__(device)
        self.lock = FakeLock()
        self._reassembler = framing.Reassembler()
        self._packetizer = framing.Packetizer()

    async def on_write(self, packet: bytes) -> None:
        # The connection request of the app has a role nibble of zero. On
        # receive, zero means "middle of a record". Thus, the lock must use
        # the high bit to identify the request.
        if packet[0] >> 4 >= 8:
            await self.lock.write_connection_request(packet[1:])
        else:
            record = self._reassembler.feed(packet)
            if record is None:
                return
            await self.lock.write(record)
        for reply_packet in self._packetizer.split(await self.lock.read()):
            self.send(reply_packet)


@pytest.fixture
def client() -> FakeBleakClient:
    return FakeBleakClient()


@pytest.fixture
def channel(client: FakeBleakClient) -> backend.GattChannel:
    return backend.GattChannel(client, timeout=0.05)  # type: ignore[arg-type]


@pytest.fixture
def wifi_lock_snapshot(wifi_lock_json: dict[str, Any]) -> Lock:
    return Lock.from_json(wifi_lock_json)


class TestGattChannel:
    async def test_subscribes_and_unsubscribes(
        self, channel: backend.GattChannel, client: FakeBleakClient
    ) -> None:
        await channel.start()
        assert client.notified == [backend.RX_DATA]
        await channel.stop()
        assert client.unnotified == [backend.RX_DATA]

    async def test_write_splits_into_acknowledged_packets(
        self, channel: backend.GattChannel, client: FakeBleakClient
    ) -> None:
        await channel.write(bytes(40))
        assert len(client.writes) == 3
        for char, data, response in client.writes:
            assert char == backend.TX_DATA
            assert len(data) <= framing.PACKET_SIZE
            assert response is True

    async def test_connection_request_is_one_write(
        self, channel: backend.GattChannel, client: FakeBleakClient
    ) -> None:
        await channel.write_connection_request(bytes(40))
        assert len(client.writes) == 1
        assert client.writes[0][1][1:] == bytes(40)

    async def test_read_reassembles(
        self, channel: backend.GattChannel, client: FakeBleakClient
    ) -> None:
        await channel.start()
        for packet in framing.Packetizer().split(b"a" * 30):
            client.send(packet)
        assert await channel.read() == b"a" * 30

    async def test_read_times_out(self, channel: backend.GattChannel) -> None:
        await channel.start()
        with pytest.raises(BleSessionError, match="no record from the lock"):
            await channel.read()

    async def test_read_keeps_waiting_while_the_lock_is_connected(
        self, client: FakeBleakClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(backend, "_LINK_CHECK_INTERVAL", 0.001)
        channel = backend.GattChannel(cast(BleakClient, client), timeout=30.0)
        await channel.start()
        reading = asyncio.create_task(channel.read())
        await asyncio.sleep(0.02)
        client.send(bytes([0x0C]) + b"late")
        assert await reading == b"late"

    async def test_read_fails_fast_when_the_lock_disconnects(
        self, client: FakeBleakClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(backend, "_LINK_CHECK_INTERVAL", 0.001)
        channel = backend.GattChannel(cast(BleakClient, client), timeout=30.0)
        await channel.start()
        client.is_connected = False
        with pytest.raises(BleSessionError, match="disconnected"):
            await asyncio.wait_for(channel.read(), 5.0)

    async def test_a_failed_subscription_is_a_session_error(
        self, channel: backend.GattChannel, client: FakeBleakClient
    ) -> None:
        with (
            mock.patch.object(client, "start_notify", side_effect=BleakError("gone")),
            pytest.raises(BleSessionError, match="could not subscribe .*: gone"),
        ):
            await channel.start()

    @pytest.mark.parametrize(
        ("error", "reason"),
        [(BleakError("gone"), "gone"), (TimeoutError(), "TimeoutError")],
    )
    async def test_a_failed_write_is_a_session_error(
        self,
        channel: backend.GattChannel,
        client: FakeBleakClient,
        error: Exception,
        reason: str,
    ) -> None:
        with (
            mock.patch.object(client, "on_write", side_effect=error),
            pytest.raises(BleSessionError, match=f"write to the lock: {reason}"),
        ):
            await channel.write(b"x")

    async def test_read_surfaces_a_bad_packet(
        self, channel: backend.GattChannel, client: FakeBleakClient
    ) -> None:
        await channel.start()
        client.send(bytes([0x02]) + b"junk")
        with pytest.raises(BleSessionError, match="unknown packet role"):
            await channel.read()

    async def test_records_queue_up(
        self, channel: backend.GattChannel, client: FakeBleakClient
    ) -> None:
        await channel.start()
        client.send(bytes([0x0C]) + b"one")
        client.send(bytes([0x1C]) + b"two")
        assert await channel.read() == b"one"
        assert await channel.read() == b"two"


class TestMergeLockState:
    def test_maps_the_lock_state(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot, {uweave.REPORT_LOCK_STATE: LockState.JAMMED}
        )
        assert lock.is_locked is False
        assert lock.is_jammed is True
        assert lock.lock_state is LockState.JAMMED

    def test_deadlocked_is_locked(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot, {uweave.REPORT_LOCK_STATE: LockState.DEADLOCKED}
        )
        assert lock.is_locked is True
        assert lock.is_jammed is False
        assert lock.lock_state is LockState.DEADLOCKED

    def test_an_unknown_state_is_unavailable(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot, {uweave.REPORT_LOCK_STATE: 99}
        )
        assert lock.is_locked is None
        assert lock.is_jammed is None
        assert lock.lock_state is LockState.UNKNOWN

    def test_none_lock_state_is_none(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot, {uweave.REPORT_LOCK_STATE: None}
        )
        assert lock.is_locked is None
        assert lock.is_jammed is None
        assert lock.lock_state is None

    def test_takes_the_battery_level(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot, {uweave.REPORT_BATTERY_LEVEL: 42}
        )
        assert lock.battery_level == 42

    def test_keeps_what_only_the_cloud_knows(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot, {uweave.REPORT_LOCK_STATE: LockState.UNLOCKED}
        )
        assert lock.name == "Door Lock"
        assert lock.users == wifi_lock_snapshot.users

    def test_takes_the_enum_fields(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot,
            {
                uweave.REPORT_BATTERY_STATE: 1,
                uweave.REPORT_ALARM_SELECTION: 2,
                uweave.REPORT_OPERATING_MODE: 2,
                uweave.REPORT_DOOR_STATE: 1,
            },
        )
        assert lock.battery_low_state is BatteryState.LOW
        assert lock.alarm_mode is AlarmMode.TAMPER
        assert lock.operating_mode is OperatingMode.HOMEKIT
        assert lock.door_state is DoorState.OPEN

    def test_merges_a_report_a_real_lock_sent(self, wifi_lock_snapshot: Lock) -> None:
        # Copied exactly from a BE489WB. No source describes keys 13, 15, 16,
        # 18, 19 and 20, so we ignore them and do not guess. Key 25 is not
        # there, because that lock has no door sensor.
        report = {
            0: 0,
            12: 0,
            21: 41,
            13: 0,
            14: 0,
            15: 0,
            16: 0,
            17: 1,
            18: 1,
            19: 17,
            20: "15.00.01367012",
        }
        start = replace(
            wifi_lock_snapshot, is_locked=True, battery_level=95, door_state=None
        )
        lock = backend.merge_lock_state(start, report)
        assert lock.is_locked is False
        assert lock.is_jammed is False
        assert lock.battery_level == 41
        assert lock.battery_low_state is BatteryState.NORMAL
        assert lock.alarm_mode is AlarmMode.DISABLED
        assert lock.operating_mode is OperatingMode.SCHLAGE
        assert lock.door_state is None
        # We do not use the firmware version in key 20. A trait read already
        # reports it, and no source confirms what the key means.
        assert lock.firmware_version == start.firmware_version

    def test_drops_keys_with_no_field(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(wifi_lock_snapshot, {13: 0, 19: 17})
        assert lock == wifi_lock_snapshot

    def test_a_non_map_report_changes_nothing(self, wifi_lock_snapshot: Lock) -> None:
        assert backend.merge_lock_state(wifi_lock_snapshot, None) is wifi_lock_snapshot

    def test_decodes_dual_door_keys(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot,
            {
                uweave.REPORT_DUAL_DOOR_PAIRING: 1,
                uweave.REPORT_DUAL_DOOR_MAC: bytes.fromhex("aabbccddeeff"),
                uweave.REPORT_DUAL_DOOR_CONFIG: 5,
            },
        )
        assert lock.dual_door == DualDoorConfig(
            paired=True,
            linked_device_mac_address="AA:BB:CC:DD:EE:FF",
            unlock_together=True,
            lock_together=False,
            deadlock_together=True,
        )

    def test_merges_partial_dual_door_update_preserving_existing(
        self, wifi_lock_snapshot: Lock
    ) -> None:
        existing = DualDoorConfig(
            paired=True,
            linked_device_mac_address="AA:BB:CC:DD:EE:FF",
            unlock_together=True,
            lock_together=False,
            deadlock_together=False,
        )
        start = replace(wifi_lock_snapshot, dual_door=existing)
        lock = backend.merge_lock_state(start, {uweave.REPORT_DUAL_DOOR_CONFIG: 6})
        assert lock.dual_door == DualDoorConfig(
            paired=True,
            linked_device_mac_address="AA:BB:CC:DD:EE:FF",
            unlock_together=False,
            lock_together=True,
            deadlock_together=True,
        )

    def test_dual_door_negative_config_sentinel_clears_flags(
        self, wifi_lock_snapshot: Lock
    ) -> None:
        start = replace(
            wifi_lock_snapshot,
            dual_door=DualDoorConfig(
                paired=True,
                linked_device_mac_address="AA:BB:CC:DD:EE:FF",
                unlock_together=True,
                lock_together=True,
                deadlock_together=True,
            ),
        )
        lock = backend.merge_lock_state(
            start,
            {
                uweave.REPORT_DUAL_DOOR_PAIRING: 0,
                uweave.REPORT_DUAL_DOOR_MAC: b"",
                uweave.REPORT_DUAL_DOOR_CONFIG: -1,
            },
        )
        assert lock.dual_door == DualDoorConfig(
            paired=False,
            linked_device_mac_address=None,
            unlock_together=False,
            lock_together=False,
            deadlock_together=False,
        )

    @pytest.mark.parametrize(
        ("raw_mac", "expected_mac"),
        [
            ("AA:BB:CC:DD:EE:FF", "AA:BB:CC:DD:EE:FF"),
            ("", None),
            (None, None),
        ],
    )
    def test_dual_door_mac_str_and_none(
        self,
        wifi_lock_snapshot: Lock,
        raw_mac: str | None,
        expected_mac: str | None,
    ) -> None:
        start = replace(
            wifi_lock_snapshot,
            dual_door=DualDoorConfig(
                paired=True, linked_device_mac_address="11:22:33:44:55:66"
            ),
        )
        lock = backend.merge_lock_state(start, {uweave.REPORT_DUAL_DOOR_MAC: raw_mac})
        assert lock.dual_door is not None
        assert lock.dual_door.linked_device_mac_address == expected_mac

    def test_dual_door_ignores_malformed_values(self, wifi_lock_snapshot: Lock) -> None:
        lock = backend.merge_lock_state(
            wifi_lock_snapshot,
            {
                uweave.REPORT_DUAL_DOOR_PAIRING: 2,
                uweave.REPORT_DUAL_DOOR_MAC: 123,
                uweave.REPORT_DUAL_DOOR_CONFIG: True,
            },
        )
        assert lock.dual_door is None


class TestBleBackend:
    async def opened(self) -> tuple[backend.BleBackend, FakeLock]:
        lock = FakeLock()
        from pyschlage.ble.session import Session

        session = Session(lock)
        await session.open(sat(), CAT)
        return backend.BleBackend(session, USER_ID), lock

    async def test_set_locked_merges_the_report(self, wifi_lock_snapshot: Lock) -> None:
        ble, lock = await self.opened()
        # Start from a snapshot that is different from the report. Then a
        # merge that did nothing cannot pass this test.
        start = replace(wifi_lock_snapshot, is_locked=False, battery_level=95)
        lock.replies_with(
            {
                uweave.REPORT_LOCK_STATE: LockState.LOCKED,
                uweave.REPORT_BATTERY_LEVEL: 77,
            }
        )
        got = await ble.set_locked(start, True)
        assert got.is_locked is True
        assert got.battery_level == 77
        params = cbor2.loads(lock.plaintexts[1])[16]
        assert params[1] == uweave.LOCK_STATE_WRITE

    @pytest.mark.parametrize(
        ("report", "expected"),
        [
            ({0: LockState.UNLOCKED}, False),
            ({0: LockState.LOCKED}, True),
            ({0: LockState.UNKNOWN}, None),
            ({}, None),
        ],
    )
    async def test_unlock_ack_without_bolt_position(
        self, wifi_lock_snapshot: Lock, report: dict[int, int], expected: bool | None
    ) -> None:
        ble, lock = await self.opened()
        start = replace(wifi_lock_snapshot, is_locked=True, is_jammed=True)
        lock.replies_with_envelope(
            {1: 8, 2: uweave.METHOD_SET, 17: {17: {}}},
            {1: 6, 2: 3, 17: {1: {0: {0: {1: report}}}}},
        )
        got = await ble.set_locked(start, False)
        assert got.is_locked is expected
        assert got.is_jammed is (None if expected is None else False)
        assert [cbor2.loads(msg) for msg in lock.plaintexts[2:]] == [{1: 6, 2: 3}]

    @pytest.mark.parametrize(
        "error", [BleSessionError("disconnected"), UWeaveError("missing state")]
    )
    async def test_acknowledged_unlock_survives_failed_state_read(
        self, wifi_lock_snapshot: Lock, error: Exception
    ) -> None:
        ble, lock = await self.opened()
        start = replace(wifi_lock_snapshot, is_locked=True, is_jammed=True)
        lock.replies_with_envelope({1: 8, 2: uweave.METHOD_SET, 17: {17: {}}})
        with mock.patch.object(ble, "get_state", side_effect=error) as read:
            got = await ble.set_locked(start, False)
        read.assert_awaited_once()
        assert got.is_locked is None
        assert got.is_jammed is None
        assert got.lock_state is None

    @pytest.mark.parametrize(
        ("setting", "value", "attribute", "field", "want"),
        [
            (Setting.BEEPER_ENABLED, 0, 2, "beeper_enabled", False),
            (Setting.LOCK_AND_LEAVE_ENABLED, 1, 12, "lock_and_leave_enabled", True),
            (Setting.AUTO_LOCK_TIME, 15, 4, "auto_lock_time", 15),
            (Setting.BEEPER_ENABLED, True, 2, "beeper_enabled", True),
            (Setting.ALARM_SELECTION, 3, 8, "alarm_mode", AlarmMode.FORCED_ENTRY),
            (Setting.ALARM_SENSITIVITY, 2, 10, "alarm_sensitivity", 2),
        ],
    )
    async def test_set_setting(
        self,
        wifi_lock_snapshot: Lock,
        setting: Setting,
        value: int,
        attribute: int,
        field: str,
        want: Any,
    ) -> None:
        ble, lock = await self.opened()
        got = await ble.set_setting(wifi_lock_snapshot, setting, value)
        params = cbor2.loads(lock.plaintexts[1])[16]
        assert params[0] == uweave.TRAIT_LOCK_CONFIG
        assert params[1] == attribute
        assert params[2][0] == value
        # Not a bool, because CBOR does not encode a bool as an integer.
        assert type(params[2][0]) is int
        # The lock does not send back the setting, so the snapshot has the
        # requested value.
        assert getattr(got, field) == want

    async def test_get_state_refreshes_from_the_lock(
        self, wifi_lock_snapshot: Lock
    ) -> None:
        ble, lock = await self.opened()
        start = replace(wifi_lock_snapshot, is_locked=True, battery_level=95)
        report = {
            uweave.REPORT_LOCK_STATE: LockState.UNLOCKED,
            uweave.REPORT_BATTERY_LEVEL: 61,
        }
        lock.replies_with_envelope({1: 6, 2: 3, 17: {1: {0: {0: {1: report}}}}})
        got = await ble.get_state(start)
        assert got.is_locked is False
        assert got.battery_level == 61
        # The refresh keeps all data that only the cloud has.
        assert got.name == start.name
        assert got.users == start.users
        assert cbor2.loads(lock.plaintexts[1]) == {1: 6, 2: 3}

    async def test_a_failed_command_is_not_taken_for_success(
        self, wifi_lock_snapshot: Lock
    ) -> None:
        # The envelope has no error. The lock accepted the request and then
        # could not do it.
        ble, lock = await self.opened()
        failed = {2: 7, 17: {4: 2, 18: {4: 5}}}
        lock.replies_with_envelope(failed, failed)
        with pytest.raises(UWeaveError, match="command error 5"):
            await ble.set_setting(wifi_lock_snapshot, Setting.BEEPER_ENABLED, 1)
        with pytest.raises(UWeaveError, match="command error 5"):
            await ble.set_locked(wifi_lock_snapshot, True)

    def test_every_setting_has_a_ble_attribute(self) -> None:
        assert set(backend._BLE_ATTRIBUTES) == set(Setting)


# A BE489WB advertises the address that the cloud reports. A BE499WB2
# advertises the address of its Bluetooth radio. We can identify it only by
# the name that it makes from its serial number.
BE489_PAYLOAD = bytes.fromhex("0100090201004902ec335aa6d2b5000000")
BE499_PAYLOAD = bytes.fromhex("01001702010005e92a3877019d00000000")


def advertisement(
    payload: bytes | None = None, local_name: str | None = None
) -> AdvertisementData:
    """Builds a real AdvertisementData, so the matching sees bleak's types."""
    return AdvertisementData(
        local_name=local_name,
        manufacturer_data=({backend.ALLEGION_COMPANY_ID: payload} if payload else {}),
        service_data={},
        service_uuids=[],
        tx_power=None,
        rssi=-60,
        platform_data=(),
    )


def device(address: str, name: str | None = None) -> BLEDevice:
    return BLEDevice(address, name, None)


class TestAdvertisedMac:
    def test_reads_it_out_of_the_payload(self) -> None:
        got = backend.advertised_mac(advertisement(BE489_PAYLOAD))
        assert got == "02:EC:33:5A:A6:D2"

    def test_none_without_an_allegion_payload(self) -> None:
        assert backend.advertised_mac(advertisement()) is None

    def test_none_when_the_payload_is_too_short(self) -> None:
        assert backend.advertised_mac(advertisement(b"\x01\x00\x09")) is None


class TestAdvertisedName:
    @pytest.mark.parametrize(
        ("serial", "want"),
        [
            # The cloud reports the hex in lower case, and the locks
            # advertise it in upper case. Thus, a case-sensitive comparison
            # never matched, and gave no error.
            ("310000000003e374", "SCHLAGE0003E374"),
            ("350000000018b5b2", "SCHLAGE0018B5B2"),
            ("350000000018B5B2", "SCHLAGE0018B5B2"),
        ],
    )
    def test_derives_it_from_the_serial(self, serial: str, want: str) -> None:
        assert (
            backend.advertised_name(Lock(device_id="x", serial_number=serial)) == want
        )

    @pytest.mark.parametrize("serial", [None, "", "short"])
    def test_none_without_enough_serial(self, serial: str | None) -> None:
        assert (
            backend.advertised_name(Lock(device_id="x", serial_number=serial)) is None
        )


class TestMatches:
    def test_on_the_platform_s_own_address(self) -> None:
        lock = Lock(device_id="x", mac_address="02:EC:33:5A:A6:D2")
        found_device = device("02:ec:33:5a:a6:d2")
        assert backend.matches(lock, found_device, advertisement())

    def test_on_the_mac_in_the_payload(self) -> None:
        # A BE489WB gives the address that the cloud reports, and no
        # deviceUid.
        lock = Lock(device_id="x", mac_address="02:EC:33:5A:A6:D2", device_uid=None)
        found_device = device("some-core-bluetooth-handle")
        assert backend.matches(lock, found_device, advertisement(BE489_PAYLOAD))

    def test_on_the_device_uid(self) -> None:
        # The app uses this second match for the Encode Plus family.
        # macAddress is the address that the lock reports to the cloud.
        # deviceUid is the address of its Bluetooth radio. On this family, the
        # two are different. The value is in the cloud format: lower-case hex
        # with no separators. The advertisement uses upper case and colons.
        lock = Lock(
            device_id="x",
            mac_address="F0:42:8B:10:71:B1",
            device_uid="e92a3877019d",
        )
        found_device = device("handle")
        seen = advertisement(BE499_PAYLOAD)
        assert backend.advertised_mac(seen) != lock.mac_address
        assert backend.matches(lock, found_device, seen)

    def test_device_uid_needs_no_name(self) -> None:
        # This is important because the lock does not always advertise a
        # name. The same lock has advertised with no name.
        lock = Lock(device_id="x", device_uid="e92a3877019d")
        assert backend.matches(lock, device("handle"), advertisement(BE499_PAYLOAD))

    def test_a_wrong_device_uid_does_not_match(self) -> None:
        lock = Lock(device_id="x", device_uid="001122334455")
        assert not backend.matches(lock, device("handle"), advertisement(BE499_PAYLOAD))

    def test_on_the_serial_derived_name(self) -> None:
        # A BE499WB2 needs this match, because it advertises a MAC that the
        # cloud does not report. The serial number is in the cloud format,
        # lower case. The advertisement uses upper case.
        lock = Lock(
            device_id="x",
            mac_address="F0:42:8B:10:71:B1",
            serial_number="350000000018b5b2",
        )
        found_device = device("handle")
        seen = advertisement(BE499_PAYLOAD, "SCHLAGE0018B5B2")
        assert backend.advertised_mac(seen) != lock.mac_address
        assert backend.matches(lock, found_device, seen)

    def test_falls_back_to_the_device_name(self) -> None:
        lock = Lock(device_id="x", serial_number="350000000018b5b2")
        found_device = device("handle", "SCHLAGE0018B5B2")
        assert backend.matches(lock, found_device, advertisement(BE499_PAYLOAD))

    def test_never_on_a_name_merely_being_schlage_ish(self) -> None:
        # This test prevents this failure: a different lock answers the first
        # step of the handshake and then stops answering.
        lock = Lock(
            device_id="x",
            mac_address="F0:42:8B:10:71:B1",
            serial_number="350000000018b5b2",
        )
        found_device = device("handle", "SCHLAGE0003E374")
        assert not backend.matches(lock, found_device, advertisement(BE489_PAYLOAD))

    def test_no_match_without_any_identifier(self) -> None:
        lock = Lock(device_id="x")
        found_device = device("handle", "SCHLAGE0018B5B2")
        # No MAC and no serial number, so there is nothing to match.
        assert not backend.matches(lock, found_device, advertisement(BE499_PAYLOAD))


class TestDiscover:
    async def test_scans_unfiltered_and_keeps_allegion_devices(self) -> None:
        lock_device = device("lock")
        other = device("someone else")
        found = {
            "lock": (lock_device, advertisement(BE489_PAYLOAD)),
            "other": (other, advertisement(None, "kitchen-esphome")),
        }
        with mock.patch.object(
            backend.BleakScanner, "discover", new=mock.AsyncMock(return_value=found)
        ) as discover:
            got = await backend.discover(timeout=1.0)
        # No filter. A service filter discards advertisements that have no
        # service UUIDs, and none of these have service UUIDs.
        discover.assert_awaited_once_with(timeout=1.0, return_adv=True)
        assert list(got) == ["lock"]

    @pytest.mark.parametrize(
        ("mac_address", "found"),
        [("02:EC:33:5A:A6:D2", True), ("F0:42:8B:10:71:B1", False)],
    )
    async def test_find_lock_stops_at_the_match(
        self, mac_address: str, found: bool
    ) -> None:
        lock = Lock(device_id="x", mac_address=mac_address)
        found_device = device("handle")

        async def scan(
            wanted: Callable[[BLEDevice, AdvertisementData], bool], timeout: float
        ) -> BLEDevice | None:
            assert timeout == 1.0
            seen = advertisement(BE489_PAYLOAD)
            return found_device if wanted(found_device, seen) else None

        with mock.patch.object(backend.BleakScanner, "find_device_by_filter", new=scan):
            got = await backend.find_lock(lock, timeout=1.0)
        assert got is (found_device if found else None)


class TestConnect:
    async def test_opens_a_session_and_tears_it_down(
        self, wifi_lock_snapshot: Lock
    ) -> None:
        radio = FakeRadio()
        with mock.patch.object(backend, "BleakClient", return_value=radio):
            async with backend.connect(
                "AA:BB:CC:00:11:22",
                sat=sat().hex(),
                cat=CAT.hex(),
                user_id=USER_ID,
                timeout=1.0,
            ) as ble:
                assert radio.entered
                radio.lock.replies_with({uweave.REPORT_LOCK_STATE: LockState.LOCKED})
                got = await ble.set_locked(
                    replace(wifi_lock_snapshot, is_locked=False), True
                )
                assert got.is_locked is True
        assert radio.unnotified == [backend.RX_DATA]
        assert not radio.entered

    async def test_rejects_the_none_find_lock_returns(self) -> None:
        with pytest.raises(TypeError, match="find_lock"):
            async with backend.connect(
                cast(BLEDevice, None), sat=sat(), cat=CAT, user_id=USER_ID
            ):
                pass  # pragma: no cover

    async def test_unsubscribes_when_the_handshake_fails(self) -> None:
        radio = FakeRadio()
        radio.lock.bad_handshake = True
        with (
            mock.patch.object(backend, "BleakClient", return_value=radio),
            pytest.raises(BleSessionError, match="did not verify"),
        ):
            async with backend.connect(
                "AA:BB:CC:00:11:22", sat=sat(), cat=CAT, user_id=USER_ID, timeout=1.0
            ):
                pass  # pragma: no cover
        assert radio.unnotified == [backend.RX_DATA]

    async def test_uses_a_connected_client_and_leaves_it_connected(self) -> None:
        # Home Assistant connects through bleak-retry-connector, so it gives a
        # client, not a device.
        radio = FakeRadio()
        async with radio:
            async with backend.connect(
                cast(BleakClient, radio),
                sat=sat(),
                cat=CAT,
                user_id=USER_ID,
                auth_mode=uweave.AuthMode.PAIRING,
                timeout=1.0,
            ):
                assert cbor2.loads(radio.lock.plaintexts[0])[16][0] == 1
            assert radio.unnotified == [backend.RX_DATA]
            assert radio.entered
