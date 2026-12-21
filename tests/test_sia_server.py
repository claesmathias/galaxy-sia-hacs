"""
tests/test_sia_server.py
========================
Unit tests for the SIA DC-09 framing helpers, event parsing and the
``GalaxyState`` model in ``custom_components.honeywell_galaxy.sia_server``,
plus integration tests for the two TCP listeners exposed by
``GalaxySIAServer``.
"""

from __future__ import annotations

import asyncio
import os
import struct
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "stubs"))

from custom_components.honeywell_galaxy.const import CMD_ACK, CMD_REJECT
from custom_components.honeywell_galaxy.sia_server import (
    HEARTBEAT_LEN,
    GalaxySIAServer,
    GalaxyState,
    _checksum,
    _make_ack,
    _make_reject,
    _parse_block,
    _parse_new_event,
    decode_galaxy_text,
)


def _find_free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _build_block(cmd: int, payload: bytes) -> bytes:
    lb = 0x40 + len(payload)
    cs = _checksum(lb, cmd, payload)
    return bytes([lb, cmd]) + payload + bytes([cs])


def _build_heartbeat(account="543210", hw_id_hex="aabbccddeeff", ts=None, interval=300) -> bytes:
    data = bytearray(HEARTBEAT_LEN)
    data[1:9] = account.rjust(8, "0").encode("ascii")
    data[9:15] = bytes.fromhex(hw_id_hex)
    struct.pack_into("<I", data, 15, ts if ts is not None else int(time.time()))
    struct.pack_into("<I", data, 20, interval)
    return bytes(data)


class TestChecksum:
    def test_checksum_is_deterministic(self):
        assert _checksum(0x41, CMD_ACK, b"hi") == _checksum(0x41, CMD_ACK, b"hi")

    def test_checksum_changes_with_payload(self):
        assert _checksum(0x41, CMD_ACK, b"hi") != _checksum(0x41, CMD_ACK, b"ho")

    def test_make_ack_validates_via_parse_block(self):
        block = _make_ack()
        parsed = _parse_block(block)
        assert parsed == (CMD_ACK, b"")

    def test_make_reject_validates_via_parse_block(self):
        block = _make_reject()
        parsed = _parse_block(block)
        assert parsed == (CMD_REJECT, b"")


class TestParseBlock:
    def test_valid_block_roundtrips(self):
        block = _build_block(0x4E, b"hello")
        assert _parse_block(block) == (0x4E, b"hello")

    def test_too_short_returns_none(self):
        assert _parse_block(b"\x40\x4e") is None

    def test_negative_payload_len_returns_none(self):
        # lb < 0x40 makes payload_len negative
        assert _parse_block(bytes([0x10, 0x4E, 0x00])) is None

    def test_truncated_payload_returns_none(self):
        # claims a 5-byte payload but only provides 2
        assert _parse_block(bytes([0x45, 0x4E, 0x01, 0x02])) is None

    def test_bad_checksum_is_rejected(self, caplog):
        block = _build_block(0x4E, b"hello")
        corrupted = block[:-1] + bytes([block[-1] ^ 0xFF])
        assert _parse_block(corrupted) is None


class TestDecodeGalaxyText:
    def test_plain_ascii(self):
        assert decode_galaxy_text(b"Front Door") == "Front Door"

    def test_strips_whitespace(self):
        assert decode_galaxy_text(b"  Garage  ") == "Garage"

    def test_nordic_override(self):
        assert decode_galaxy_text(bytes([0xE9])) == "Ø"
        assert decode_galaxy_text(bytes([0x99])) == "Ö"


class TestParseNewEvent:
    def test_zone_event(self):
        result = _parse_new_event(b"ti12:00:00/ZA001")
        assert result["event_code"] == "ZA"
        assert result["zone"] == 1
        assert result["group"] is None
        assert result["time"] == "12:00:00"

    def test_group_event(self):
        result = _parse_new_event(b"idA1B2/CGA")
        assert result["event_code"] == "CG"
        assert result["group"] == "A"
        assert result["user_id"] == "A1B2"

    def test_unknown_code_description(self):
        result = _parse_new_event(b"ZZ001")
        assert result["event_desc"] == "Unknown [ZZ]"

    def test_partition_field(self):
        result = _parse_new_event(b"pi01/OP")
        assert result["peripheral"] == "01"
        assert result["group"] is None
        assert result["event_code"] == "OP"


class TestGalaxyStateZoneEvents:
    def _event(self, code, zone=1, group=None, uid=None):
        from custom_components.honeywell_galaxy.const import SIA_EVENT_CODES

        return {
            "event_code": code,
            "event_desc": SIA_EVENT_CODES.get(code, ""),
            "zone": zone,
            "group": group,
            "user_id": uid,
            "time": None,
            "partition": None,
        }

    def test_zone_alarm_and_restore(self):
        s = GalaxyState()
        s.update_from_event(self._event("ZA"))
        assert s.zones[1].alarm is True
        s.update_from_event(self._event("ZR"))
        assert s.zones[1].alarm is False

    def test_zone_tamper_and_restore(self):
        s = GalaxyState()
        s.update_from_event(self._event("TA"))
        assert s.zones[1].tamper is True
        s.update_from_event(self._event("TR"))
        assert s.zones[1].tamper is False

    def test_zone_omit_and_restore(self):
        """Galaxy reports omit as xB and un-omit as xU (Flex manual, appendix B)."""
        s = GalaxyState()
        for omit, unomit in (("BB", "BU"), ("ZB", "ZU"), ("FB", "FU"), ("ZO", "ZU")):
            s.update_from_event(self._event(omit))
            assert s.zones[1].omitted is True
            s.update_from_event(self._event(unomit))
            assert s.zones[1].omitted is False

    def test_alarm_restore_does_not_unomit(self):
        s = GalaxyState()
        s.update_from_event(self._event("ZB"))
        s.update_from_event(self._event("ZA"))
        s.update_from_event(self._event("ZR"))
        assert s.zones[1].omitted is True and s.zones[1].alarm is False

    def test_zone_name_set_from_ascii_only_once(self):
        s = GalaxyState()
        s.update_from_event(self._event("ZA"), ascii_text="Front Door")
        s.update_from_event(self._event("ZR"), ascii_text="Other Name")
        assert s.zones[1].name == "Front Door"

    def test_event_log_capped_at_200(self):
        s = GalaxyState()
        for _ in range(250):
            s.update_from_event(self._event("ZA"))
        assert len(s.event_log) == 200


class TestGalaxyStateGroupEvents:
    def _event(self, code, group="A", uid=None):
        from custom_components.honeywell_galaxy.const import SIA_EVENT_CODES

        return {
            "event_code": code,
            "event_desc": SIA_EVENT_CODES.get(code, ""),
            "zone": None,
            "group": group,
            "user_id": uid,
            "time": None,
            "partition": None,
        }

    def test_full_arm_sets_armed_not_part_set(self):
        s = GalaxyState()
        s.update_from_event(self._event("CL"))
        assert s.groups["A"].armed is True
        assert s.groups["A"].part_set is False

    def test_part_arm_sets_both_flags(self):
        s = GalaxyState()
        s.update_from_event(self._event("CG"))
        assert s.groups["A"].armed is True
        assert s.groups["A"].part_set is True

    def test_disarm_clears_flags(self):
        s = GalaxyState()
        s.update_from_event(self._event("CL"))
        s.update_from_event(self._event("OP"))
        assert s.groups["A"].armed is False
        assert s.groups["A"].part_set is False

    def test_last_user_tracked(self):
        s = GalaxyState()
        s.update_from_event(self._event("CL", uid="0007"))
        assert s.groups["A"].last_user == "0007"
        assert s.users["0007"].startswith("CL")


class TestGalaxyStatePowerFlags:
    def _event(self, code):
        return {
            "event_code": code,
            "event_desc": "",
            "zone": None,
            "group": None,
            "user_id": None,
            "time": None,
            "partition": None,
        }

    def test_ac_trouble_and_restore(self):
        s = GalaxyState()
        s.update_from_event(self._event("AT"))
        assert s.panel.ac_ok is False
        s.update_from_event(self._event("AR"))
        assert s.panel.ac_ok is True

    def test_battery_trouble_and_restore(self):
        s = GalaxyState()
        s.update_from_event(self._event("YT"))
        assert s.panel.battery_ok is False
        s.update_from_event(self._event("YR"))
        assert s.panel.battery_ok is True


class TestGalaxyStateHeartbeatAndListeners:
    def test_heartbeat_marks_online_and_records_fields(self):
        s = GalaxyState()
        s.update_heartbeat("aabbcc", "2026-01-01 00:00:00 UTC", 300, account="543210")
        assert s.panel.online is True
        assert s.panel.hardware_id == "aabbcc"
        assert s.panel.heartbeat_interval_s == 300
        assert s.panel.account == "543210"

    def test_heartbeat_without_epoch_leaves_drift_none(self):
        s = GalaxyState()
        s.update_heartbeat("aa", "t", 300, panel_epoch=0)
        assert s.panel.time_drift_s is None

    def test_set_offline_flips_flag_once(self):
        s = GalaxyState()
        s.update_heartbeat("aa", "t", 300)
        s.set_offline()
        assert s.panel.online is False

    def test_listener_called_on_update(self):
        s = GalaxyState()
        calls = []
        s.register_listener(lambda: calls.append(1))
        s.update_from_event(
            {
                "event_code": "ZA",
                "event_desc": "",
                "zone": 1,
                "group": None,
                "user_id": None,
                "time": None,
                "partition": None,
            }
        )
        assert calls == [1]

    def test_listener_unsubscribe(self):
        s = GalaxyState()
        calls = []
        unsub = s.register_listener(lambda: calls.append(1))
        unsub()
        s.update_heartbeat("aa", "t", 300)
        assert calls == []

    def test_listener_exception_does_not_propagate(self):
        s = GalaxyState()

        def _boom():
            raise RuntimeError("boom")

        s.register_listener(_boom)
        s.update_heartbeat("aa", "t", 300)  # must not raise


class TestGalaxySIAServerEventHandler:
    @pytest.mark.asyncio
    async def test_full_event_sequence_updates_state_and_acks(self):
        state = GalaxyState()
        port = _find_free_port()
        srv = GalaxySIAServer(state, "127.0.0.1", port, _find_free_port())
        await srv.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(_build_block(0x23, b"543210"))  # CMD_ACCOUNT_ID
            writer.write(_build_block(0x4E, b"ZA001"))  # CMD_NEW_EVENT
            writer.write(_build_block(0x41, b"Front Door"))  # CMD_ASCII
            writer.write(_build_block(0x30, b""))  # CMD_END_OF_DATA
            await writer.drain()

            ack = _make_ack()
            for _ in range(4):
                resp = await asyncio.wait_for(reader.read(len(ack)), timeout=3)
                assert resp == ack
            assert state.zones[1].alarm is True
            assert state.zones[1].name == "Front Door"
            assert state.panel.account == "543210"
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_malformed_block_gets_rejected(self):
        state = GalaxyState()
        port = _find_free_port()
        srv = GalaxySIAServer(state, "127.0.0.1", port, _find_free_port())
        await srv.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            # lb < 0x40 -> negative payload length -> immediate reject
            writer.write(bytes([0x10, 0x4E]))
            await writer.drain()
            resp = await asyncio.wait_for(reader.read(3), timeout=3)
            assert resp[1] == CMD_REJECT
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_report_ended_by_closing_applies_events(self):
        """A Galaxy Dimension ends a report by closing, without end of data."""
        state = GalaxyState()
        port = _find_free_port()
        srv = GalaxySIAServer(state, "127.0.0.1", port, _find_free_port())
        await srv.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(_build_block(0x23, b"543210"))
            writer.write(_build_block(0x4E, b"ti11:46/BA1011"))
            writer.write(_build_block(0x41, b"+INTRUDER"))
            writer.write(_build_block(0x23, b"543210"))
            writer.write(_build_block(0x4E, b"ti11:47/TA1012"))
            await writer.drain()
            ack = _make_ack()
            for _ in range(5):
                assert await asyncio.wait_for(reader.readexactly(len(ack)), timeout=3) == ack
            writer.close()
            await writer.wait_closed()
            for _ in range(50):
                if 1012 in state.zones:
                    break
                await asyncio.sleep(0.02)
            assert state.zones[1011].alarm is True
            assert state.zones[1012].tamper is True
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_report_that_goes_silent_applies_acknowledged_events(self, monkeypatch):
        """Blocks already acknowledged are delivered as far as the panel knows."""
        from custom_components.honeywell_galaxy import sia_server

        monkeypatch.setattr(sia_server, "REPORT_BLOCK_TIMEOUT", 0.2)
        state = GalaxyState()
        port = _find_free_port()
        srv = GalaxySIAServer(state, "127.0.0.1", port, _find_free_port())
        await srv.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(_build_block(0x23, b"543210"))
            writer.write(_build_block(0x4E, b"ti11:46/BA1011"))
            await writer.drain()
            ack = _make_ack()
            for _ in range(2):
                assert await asyncio.wait_for(reader.readexactly(len(ack)), timeout=3) == ack
            # The panel sends nothing more and keeps the connection open.
            for _ in range(100):
                if 1011 in state.zones:
                    break
                await asyncio.sleep(0.02)
            assert state.zones[1011].alarm is True
            writer.close()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_stop_during_a_report_applies_acknowledged_events(self):
        """Shutdown closes the connection: blocks already acknowledged still count."""
        state = GalaxyState()
        port = _find_free_port()
        srv = GalaxySIAServer(state, "127.0.0.1", port, _find_free_port())
        await srv.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(_build_block(0x23, b"543210"))
            writer.write(_build_block(0x4E, b"ti11:46/BA1011"))
            await writer.drain()
            ack = _make_ack()
            for _ in range(2):
                assert await asyncio.wait_for(reader.readexactly(len(ack)), timeout=3) == ack
        finally:
            await asyncio.wait_for(srv.stop(), timeout=5)
            writer.close()
        assert state.zones[1011].alarm is True

    @pytest.mark.asyncio
    async def test_close_in_the_middle_of_a_block_applies_nothing(self):
        state = GalaxyState()
        port = _find_free_port()
        srv = GalaxySIAServer(state, "127.0.0.1", port, _find_free_port())
        await srv.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(_build_block(0x23, b"543210"))
            writer.write(_build_block(0x4E, b"ti11:46/BA1011"))
            await writer.drain()
            ack = _make_ack()
            for _ in range(2):
                await asyncio.wait_for(reader.readexactly(len(ack)), timeout=3)
            writer.write(_build_block(0x4E, b"ti11:47/BA1012")[:4])  # half a block
            await writer.drain()
            writer.close()
            await writer.wait_closed()
            await asyncio.sleep(0.1)
            assert state.zones == {}
        finally:
            await srv.stop()


class TestGalaxySIAServerHeartbeatHandler:
    @pytest.mark.asyncio
    async def test_heartbeat_connection_is_left_for_the_panel_to_close(self):
        """Closing first makes the panel report IPCHECK ERR; stop still is quick."""
        state = GalaxyState()
        port = _find_free_port()
        srv = GalaxySIAServer(state, "127.0.0.1", _find_free_port(), port)
        await srv.start()
        stopped = False
        try:
            packet = _build_heartbeat(account="112233")
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(packet)
            await writer.drain()
            assert await asyncio.wait_for(reader.readexactly(HEARTBEAT_LEN), timeout=3) == packet
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(reader.read(1), timeout=0.3)  # still open
            started = time.monotonic()
            await asyncio.wait_for(srv.stop(), timeout=5)
            stopped = True
            assert time.monotonic() - started < 2
            assert await asyncio.wait_for(reader.read(1), timeout=3) == b""  # closed by stop
            writer.close()
        finally:
            if not stopped:
                await srv.stop()

    @pytest.mark.asyncio
    async def test_heartbeat_echoed_and_state_updated(self):
        state = GalaxyState()
        port = _find_free_port()
        srv = GalaxySIAServer(state, "127.0.0.1", _find_free_port(), port)
        await srv.start()
        try:
            packet = _build_heartbeat(account="112233", hw_id_hex="aabbccddeeff", interval=300)
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(packet)
            await writer.drain()
            echo = await asyncio.wait_for(reader.read(HEARTBEAT_LEN), timeout=3)
            assert echo == packet
            assert state.panel.online is True
            assert state.panel.hardware_id == "aabbccddeeff"
            assert state.panel.heartbeat_interval_s == 300
            assert state.panel.account == "00112233"
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()


@pytest.mark.asyncio
async def test_fragmented_multi_event_transaction_and_account_validation():
    from unittest.mock import AsyncMock, MagicMock

    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account="012345")
    reader = asyncio.StreamReader()
    writer = MagicMock(drain=AsyncMock(), wait_closed=AsyncMock())
    frames = [
        _build_block(0x23, b"012345"),
        _build_block(0x4E, b"ti0851/ri0001/BA1001"),
        _build_block(0x41, b"Front door"),
        _build_block(0x4F, b"ti0852/id0025/OP"),
        _build_block(0x30, b""),
    ]
    task = asyncio.create_task(server._handle_event(reader, writer))
    for byte in b"".join(frames):
        reader.feed_data(bytes([byte]))
        await asyncio.sleep(0)
    reader.feed_eof()
    await task
    assert len(state.event_log) == 2
    assert state.event_log[0]["ascii"] == "Front door"
    assert state.event_log[1]["is_alarm"] is False
    assert writer.write.call_count == 5
    assert all(c.args[0] == _make_ack() for c in writer.write.call_args_list)
    # Wrong account must produce no state or notification, even with a valid CRC.
    reader = asyncio.StreamReader()
    reader.feed_data(_build_block(0x23, b"999999") + b"".join(frames[1:]))
    reader.feed_eof()
    await server._handle_event(reader, writer)
    assert len(state.event_log) == 2
    assert writer.write.call_args.args[0] == _make_reject()


@pytest.mark.asyncio
async def test_receiver_reports_port_in_use_and_releases_partial_bind():
    """A busy port raises ReceiverPortError; a half-started receiver unbinds."""
    import socket

    from custom_components.honeywell_galaxy.sia_server import (
        GalaxySIAServer,
        GalaxyState,
        ReceiverPortError,
    )

    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    busy_port = busy.getsockname()[1]
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    free_port = free.getsockname()[1]
    free.close()
    try:
        # Event port busy.
        server = GalaxySIAServer(
            GalaxyState(), "127.0.0.1", busy_port, free_port, heartbeat_enabled=False
        )
        with pytest.raises(ReceiverPortError) as exc:
            await server.start()
        assert exc.value.in_use and exc.value.port == busy_port
        # Event port free but heartbeat port busy: the event port is released.
        server = GalaxySIAServer(
            GalaxyState(), "127.0.0.1", free_port, busy_port, heartbeat_enabled=True
        )
        with pytest.raises(ReceiverPortError) as exc:
            await server.start()
        assert exc.value.port == busy_port and server._event_srv is None
        probe = socket.socket()
        probe.bind(("127.0.0.1", free_port))
        probe.close()
    finally:
        busy.close()


def test_account_filter_parsing():
    from custom_components.honeywell_galaxy.const import effective_account_filter
    from custom_components.honeywell_galaxy.sia_server import parse_account_filter

    assert parse_account_filter("") == set()
    assert parse_account_filter("012345, 678901") == {12345, 678901}
    assert parse_account_filter("0123 4567") == {123, 4567}
    with pytest.raises(ValueError):
        parse_account_filter("12")
    with pytest.raises(ValueError):
        parse_account_filter("12ab56")
    assert effective_account_filter({"account_filter": " 012345 "}) == "012345"
    assert effective_account_filter({"account_filter": None}) == ""
    assert effective_account_filter({}) == ""


@pytest.mark.asyncio
async def test_receiver_accepts_any_account_without_filter_and_enforces_filter():
    """No filter accepts every account; a filter rejects other accounts."""
    import socket

    from custom_components.honeywell_galaxy.sia_server import GalaxySIAServer, GalaxyState

    def block(cmd, payload=b""):
        body = bytes([0x40 + len(payload), cmd]) + payload
        c = 0xFF
        for b in body:
            c ^= b
        return body + bytes([c])

    async def send(port, account):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(block(0x23, account))
        await writer.drain()
        reply = await asyncio.wait_for(reader.readexactly(3), 2)
        writer.close()
        return reply[1]

    for accounts, account, expected in (
        (None, b"024680", 0x38),
        ({12345}, b"012345", 0x38),
        ({12345}, b"024680", 0x39),
    ):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        server = GalaxySIAServer(
            GalaxyState(), "127.0.0.1", port, 0, heartbeat_enabled=False, accounts=accounts
        )
        await server.start()
        try:
            assert await send(port, account) == expected
        finally:
            await server.stop()


@pytest.mark.asyncio
async def test_busy_receiver_keeps_retrying_and_binds_once_free(monkeypatch):
    """A busy port (or an address not up yet) is retried until it binds."""
    import socket

    from custom_components.honeywell_galaxy import sia_server
    from custom_components.honeywell_galaxy.sia_server import (
        GalaxySIAServer,
        GalaxyState,
        ReceiverPortError,
    )

    monkeypatch.setattr(sia_server, "RECEIVER_RETRY_MIN", 0.01)
    monkeypatch.setattr(sia_server, "RECEIVER_RETRY_MAX", 0.02)
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    port = busy.getsockname()[1]
    results = []
    server = GalaxySIAServer(GalaxyState(), "127.0.0.1", port, 0, heartbeat_enabled=False)
    try:
        with pytest.raises(ReceiverPortError):
            await server.start()
        assert not server.listening
        server.retry_start(results.append)
        for _ in range(200):
            if len(results) >= 2:
                break
            await asyncio.sleep(0.01)
        assert len(results) >= 2 and all(isinstance(r, ReceiverPortError) for r in results)
        busy.close()
        for _ in range(200):
            if server.listening:
                break
            await asyncio.sleep(0.01)
        assert server.listening and results[-1] is None
    finally:
        busy.close()
        await server.stop()
    assert server._retry_task is None


@pytest.mark.asyncio
async def test_stop_ends_a_pending_receiver_retry(monkeypatch):
    import socket

    from custom_components.honeywell_galaxy import sia_server
    from custom_components.honeywell_galaxy.sia_server import GalaxySIAServer, GalaxyState

    monkeypatch.setattr(sia_server, "RECEIVER_RETRY_MIN", 0.05)
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    port = busy.getsockname()[1]
    server = GalaxySIAServer(GalaxyState(), "127.0.0.1", port, 0, heartbeat_enabled=False)
    try:
        server.retry_start(lambda result: None)
        task = server._retry_task
        await server.stop()
        assert task.done() and not server.listening
        busy.close()
        await asyncio.sleep(0.1)
        assert not server.listening  # nothing binds after stop
    finally:
        busy.close()
