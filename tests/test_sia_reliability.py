"""Synthetic streams and mocked services only; no live HA or panel calls."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.honeywell_galaxy.sia_server import (
    GalaxySIAServer,
    GalaxyState,
    _checksum,
    _make_ack,
    _make_reject,
    _parse_new_event,
)
from custom_components.honeywell_galaxy.watchdog import SIAWatchdog
from tests.test_notifications import fixture
from tests.test_sia_server import _build_heartbeat


def block(command, payload=b""):
    length = 0x40 + len(payload)
    return bytes([length, command]) + payload + bytes([_checksum(length, command, payload)])


async def transaction(server, frames, heartbeat=False):
    reader = asyncio.StreamReader()
    reader.feed_data(b"".join(frames))
    reader.feed_eof()
    writer = MagicMock(drain=AsyncMock(), wait_closed=AsyncMock())
    if heartbeat:
        await server._handle_heartbeat(reader, writer)
    else:
        await server._handle_event(reader, writer)
    return writer


@pytest.mark.asyncio
async def test_repeated_account_commits_both_events_at_the_end():
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account="012345")
    frames = [
        block(0x23, b"012345"),
        block(0x4E, b"BA1001"),
        block(0x41, b"Door"),
        block(0x23, b"012345"),
        block(0x4F, b"BR1001"),
        block(0x30),
    ]
    writer = await transaction(server, frames)
    assert [e["code"] for e in state.event_log] == ["BA", "BR"]
    assert state.event_log[0]["ascii"] == "Door"
    assert state.event_log[1]["ascii"] == ""
    assert not state.zones[1001].alarm
    assert [c.args[0] for c in writer.write.call_args_list] == [_make_ack()] * 6
    # A Galaxy Dimension ends the report by closing instead of end of data.
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account="012345")
    await transaction(server, frames[:-1])
    assert [e["code"] for e in state.event_log] == ["BA", "BR"]
    # Cut off in the middle of a block: nothing is applied.
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account="012345")
    await transaction(server, [*frames[:4], frames[4][:3]])
    assert not state.event_log


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [None, "012345"])
async def test_account_switch_rejects_whole_transaction(configured):
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account=configured)
    writer = await transaction(
        server,
        [block(0x23, b"012345"), block(0x4E, b"BA1001"), block(0x23, b"999999"), block(0x30)],
    )
    assert writer.write.call_args.args[0] == _make_reject()
    assert not state.event_log


@pytest.mark.asyncio
async def test_watchdog_loss_restoration_and_stop(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(
        "custom_components.honeywell_galaxy.watchdog.time.monotonic", lambda: now[0]
    )
    state = GalaxyState()
    events = []
    state.register_event_listener(events.append)
    monitor = SIAWatchdog(state, threshold=2)
    assert monitor._task is None
    monitor.check()
    assert not events
    try:
        monitor.heartbeat("ip_check", 10, "012345")
        assert state.panel.online
        now[0] = 20
        monitor.check()
        assert not events
        now[0] = 21
        monitor.check()
        monitor.check()
        assert not state.panel.online
        assert len(events) == 1
        assert events[0]["watchdog_event"] == "connection_lost"
        assert events[0]["priority"] == 4
        monitor.heartbeat("ip_check", 30, "012345")
        assert state.panel.online
        assert events[-1]["watchdog_event"] == "connection_restored"
        assert events[-1]["priority"] == 2
        assert len(events) == 2
        assert not state.event_log
        now[0] = 75
        monitor.check()
        assert len(events) == 2
    finally:
        task = monitor._task
        await monitor.stop()
        assert task.done()
        assert monitor._task is None


@pytest.mark.asyncio
async def test_disabled_or_zero_interval_watchdog_does_not_start():
    state = GalaxyState()
    monitor = SIAWatchdog(state, enabled=False)
    monitor.heartbeat("ip_check", 10, "012345")
    assert monitor._task is None
    monitor.enabled = True
    monitor.heartbeat("ip_check", 0, "012345")
    assert monitor._task is None
    monitor.heartbeat("ip_check", 10, "012345")
    monitor.heartbeat("ip_check", 0, "012345")
    assert not monitor.sources
    await monitor.stop()


@pytest.mark.asyncio
async def test_other_heartbeat_path_preserves_connectivity(monkeypatch):
    state = GalaxyState()
    monitor = SIAWatchdog(state)
    try:
        monitor.heartbeat("ip_check", 1, "012345")
        monitor.heartbeat("sia_event", 100, "012345")
        monitor.sources["ip_check"]["seen"] -= 10
        monitor.check()
        assert state.panel.online
        assert monitor.sources["ip_check"]["lost"]
    finally:
        await monitor.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,value,interval",
    [
        ("[HEARTBT.] 00:05", None, 300),
        ("[HEARTBT.]", "0015", 900),
    ],
)
async def test_event_heartbeat_is_consumed_only_when_enabled(text, value, interval):
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, event_heartbeat_enabled=True)
    event = {**_parse_new_event(b"RX"), "is_alarm": False, "value": value}
    try:
        assert server._event_heartbeat(event, text, "012345")
        assert server.watchdog.sources["sia_event"]["interval"] == interval
        assert not server._event_heartbeat({**event, "is_alarm": True}, text, "012345")
        assert not server._event_heartbeat(event, "Manual test", "012345")
        server._event_heartbeat_enabled = False
        assert not server._event_heartbeat(event, text, "012345")
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_event_heartbeat_only_applies_on_completed_transaction():
    state = GalaxyState()
    server = GalaxySIAServer(
        state, "127.0.0.1", 0, 0, account="012345", event_heartbeat_enabled=True
    )
    frames = [block(0x23, b"012345"), block(0x4F, b"RX/va5"), block(0x41, b"[HEARTBT.]")]
    await transaction(server, [*frames[:2], frames[2][:3]])  # cut off mid-block
    assert not server.watchdog.sources
    try:
        await transaction(server, [*frames, block(0x30)])
        assert server.watchdog.sources["sia_event"]["interval"] == 300
        assert not state.event_log
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_invalid_heartbeat_header_and_account_are_not_echoed():
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account="012345")
    invalid = bytearray(_build_heartbeat(account="012345"))
    invalid[0] = 1
    for data in (bytes(invalid), _build_heartbeat(account="999999")):
        writer = await transaction(server, [data], heartbeat=True)
        writer.write.assert_not_called()
        assert not state.panel.online
        assert not server.watchdog.sources
    writer = await transaction(server, [_build_heartbeat(account="012345")], heartbeat=True)
    assert writer.write.called
    assert server.watchdog.sources
    await server.stop()


@pytest.mark.parametrize("code", ["RX", "TS", "TE", "AC", "UA"])
def test_event_descriptions_are_known(code):
    assert "Unknown" not in _parse_new_event(code.encode())["event_desc"]


@pytest.mark.asyncio
async def test_watchdog_alerts_have_separate_toggle_and_preserve_filters():
    hass, state, manager = fixture(
        notifications_enabled=True, notify_categories=["alarm"], notify_codes="BA"
    )
    event = {
        "code": "MSG",
        "desc": "Lost",
        "ascii": "Lost",
        "source": "watchdog",
        "category": "trouble",
        "priority": 4,
    }
    manager.receive(event)
    assert manager.queue.qsize() == 1
    assert hass.bus.async_fire.call_args.args[1]["priority"] == 4
    manager.config["watchdog_notify"] = False
    manager.receive(event)
    assert manager.queue.qsize() == 1
    manager.config["notifications_enabled"] = False
    manager.receive(event)
    assert manager.queue.qsize() == 1


@pytest.mark.asyncio
async def test_retry_sends_only_to_failed_destination_and_is_bounded():
    hass, state, manager = fixture(
        notifications_enabled=True,
        notify_services=["notify.bad", "notify.good"],
        notify_retries=2,
    )

    async def deliver(domain, name, data, **kwargs):
        if name == "bad":
            raise RuntimeError("private payload")

    hass.services.async_call.side_effect = deliver
    event = {"code": "BA", "desc": "Alarm", "category": "alarm", "priority": 5}
    await manager._deliver(event)
    assert hass.services.async_call.await_count == 2
    for expected_attempt in (1, 2):
        _, _, event, services, attempt = manager._pending.pop()
        assert attempt == expected_attempt
        assert services == ["notify.bad"]
        await manager._deliver(event, services, attempt)
    assert not manager._pending
    assert [c.args[1] for c in hass.services.async_call.await_args_list] == [
        "bad",
        "good",
        "bad",
        "bad",
    ]
    assert [manager._retry_delay(i) for i in range(1, 7)] == [60, 120, 240, 480, 900, 900]


@pytest.mark.asyncio
async def test_retry_success_removed_recipients_disabled_delivery_and_queue_bound():
    hass, state, manager = fixture(
        notifications_enabled=True, notify_services=["notify.phone"], notify_retries=0
    )
    event = {"code": "BA", "desc": "Alarm", "category": "alarm", "priority": 5}
    hass.services.async_call.side_effect = RuntimeError("private payload")
    await manager._deliver(event)
    assert not manager._pending  # Zero disables retries.
    manager.config["notify_retries"] = 3
    manager._pending = [None] * 100
    await manager._deliver(event)
    assert len(manager._pending) == 100
    manager._pending.clear()
    hass.services.async_call.reset_mock(side_effect=True)
    await manager._deliver(event, ["notify.phone"], 1)
    assert not manager._pending  # Successful retry terminates.
    hass.services.async_call.reset_mock()
    manager.config["notify_services"] = ["notify.new_phone"]
    await manager._deliver(event, ["notify.phone"], 1)
    hass.services.async_call.assert_not_awaited()  # No broadened recipient list.
    manager.config["notifications_enabled"] = False
    await manager._deliver(event, ["notify.new_phone"], 1)
    hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_delayed_retry_does_not_block_new_alarm_and_stop_discards_retries():
    hass, state, manager = fixture(notifications_enabled=True, notify_services=["notify.phone"])
    delivered = []

    async def deliver(domain, name, payload, **kwargs):
        delivered.append(payload["message"])
        if len(delivered) == 1:
            raise RuntimeError("offline")

    hass.services.async_call.side_effect = deliver
    manager.start()
    try:
        manager.receive({"code": "BA", "desc": "First"})
        await asyncio.wait_for(manager.queue.join(), 1)
        assert len(manager._pending) == 1
        manager.receive({"code": "BA", "desc": "Second"})
        await asyncio.wait_for(manager.queue.join(), 1)
        assert len(delivered) == 2
        assert "Second" in delivered[-1]
    finally:
        await manager.stop()
    assert not manager._pending


@pytest.mark.asyncio
async def test_due_retry_is_processed_by_worker(monkeypatch):
    hass, state, manager = fixture(notifications_enabled=True, notify_services=["notify.phone"])
    monkeypatch.setattr(manager, "_retry_delay", lambda attempt: 0)
    complete = asyncio.Event()
    attempts = []

    async def deliver(*args, **kwargs):
        attempts.append(args)
        if len(attempts) == 1:
            raise RuntimeError("offline")
        complete.set()

    hass.services.async_call.side_effect = deliver
    manager.start()
    try:
        manager.receive({"code": "BA", "desc": "Alarm"})
        await asyncio.wait_for(complete.wait(), 1)
        assert len(attempts) == 2
        assert not manager._pending
    finally:
        await manager.stop()


@pytest.mark.asyncio
async def test_stopped_receiver_cannot_restart_watchdog_from_buffered_input():
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account="012345")
    await server.stop()
    writer = await transaction(server, [_build_heartbeat(account="012345")], heartbeat=True)
    writer.write.assert_not_called()
    assert server.watchdog._task is None
    assert not state.panel.online


@pytest.mark.asyncio
async def test_stopping_delivery_discards_queued_events_and_retries():
    hass, state, manager = fixture(notifications_enabled=True)
    manager.receive({"code": "BA", "desc": "Alarm"})
    assert not manager.queue.empty()
    await manager.stop()
    assert manager.queue.empty()
    await asyncio.wait_for(manager.queue.join(), 1)
    hass.services.async_call.assert_not_awaited()
