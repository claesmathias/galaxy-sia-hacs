"""Each connection raises its "connection lost" Repairs issue only after a
sustained outage, and clears it on recovery or when stopped."""

from unittest.mock import AsyncMock

import pytest

from custom_components.honeywell_galaxy.issues import (
    SIA4_SECONDS_BEFORE_ISSUE,
    ConnectionIssue,
)
from custom_components.honeywell_galaxy.sia4_runtime import SIA4Runtime
from custom_components.honeywell_galaxy.sia_server import GalaxyState
from custom_components.honeywell_galaxy.watchdog import SIAWatchdog


def recording_issue():
    reports = []
    return ConnectionIssue(reports.append), reports


def test_issue_reports_each_change_once():
    issue, reports = recording_issue()
    issue.set(False)
    issue.set(True)
    issue.set(True)
    issue.set(False)
    issue.set(False)
    assert reports == [True, False]


def test_issue_without_reporter_only_tracks_state():
    issue = ConnectionIssue()
    issue.set(True)
    assert issue.raised


@pytest.mark.asyncio
async def test_sia4_issue_after_sustained_outage_and_cleared_on_stop():
    issue, reports = recording_issue()
    runtime = SIA4Runtime(None, None, GalaxyState(), AsyncMock(), {}, connection_issue=issue)
    runtime._session_failed()
    runtime._session_failed()
    assert reports == []  # dropped, but not for long yet
    runtime._down_since -= SIA4_SECONDS_BEFORE_ISSUE
    runtime._session_failed()
    assert reports == [True]
    await runtime.stop()
    assert reports == [True, False]
    assert runtime._down_since is None


@pytest.mark.asyncio
async def test_watchdog_issue_only_when_every_source_is_lost(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(
        "custom_components.honeywell_galaxy.watchdog.time.monotonic", lambda: now[0]
    )
    issue, reports = recording_issue()
    monitor = SIAWatchdog(GalaxyState(), connection_issue=issue)
    try:
        monitor.heartbeat("ip_check", 10, "012345")
        monitor.heartbeat("sia_event", 100, "012345")
        now[0] = 25
        monitor.check()
        assert monitor.sources["ip_check"]["lost"]
        assert reports == []  # the event-path heartbeat is still fresh
        now[0] = 250
        monitor.check()
        assert reports == [True]
        monitor.heartbeat("ip_check", 10, "012345")
        assert reports == [True, False]
        now[0] = 500
        monitor.check()
        assert reports == [True, False, True]
    finally:
        await monitor.stop()
    assert reports == [True, False, True, False]


def test_every_connection_has_a_translated_issue():
    import json
    from pathlib import Path

    component = Path(__file__).parent.parent / "custom_components" / "honeywell_galaxy"
    strings = json.loads((component / "strings.json").read_text())["issues"]
    english = json.loads((component / "translations" / "en.json").read_text())["issues"]
    assert english == strings
    for connection in ("sia4", "sia3"):
        issue = strings[f"connection_lost_{connection}"]
        assert "{name}" in issue["title"] and issue["description"]


class _Hass:
    def async_create_background_task(self, coro, name):
        import asyncio

        return asyncio.ensure_future(coro)


async def _wait_for(predicate, timeout=2.0):
    import asyncio

    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        assert loop.time() < end, "condition not reached"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_sia4_runtime_reconnects_after_an_outage(monkeypatch):
    """Connected, then the network goes, then it comes back: SIA4 recovers."""
    from custom_components.honeywell_galaxy import sia4, sia4_runtime
    from tests.test_sia4_client import FAKE_PIN, FakeConnection

    monkeypatch.setattr(sia4_runtime, "_RECONNECT_MIN", 0.01)
    monkeypatch.setattr(sia4_runtime, "_RECONNECT_MAX", 0.02)
    down = [False]

    class Network(FakeConnection):
        async def connect(self):
            if down[0]:
                raise sia4.SIA4ConnectionError("SIA4 connect failed (OSError)")
            await super().connect()

        async def exchange(self, block):
            if down[0]:
                self.connected = False
                raise sia4.SIA4TimeoutError("SIA4 read timed out")
            return await super().exchange(block)

    client = sia4.SIA4Client("panel.test", 10005, connection_factory=Network)
    client.set_pin(FAKE_PIN)
    state = GalaxyState()
    runtime = SIA4Runtime(_Hass(), None, state, client, {})
    runtime.interval = 0.01
    runtime.start()
    try:
        await _wait_for(lambda: runtime.available)
        down[0] = True
        await _wait_for(lambda: not runtime.available and state.panel.sia4_online is False)
        down[0] = False
        await _wait_for(lambda: runtime.available and state.panel.sia4_online)
        assert not client.unsupported_reads
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_sia4_runtime_reconnects_after_a_failed_clock_read(monkeypatch):
    """A clock read that drops the connection is caught, then SIA4 reconnects."""
    from datetime import datetime

    from custom_components.honeywell_galaxy import sia4, sia4_runtime
    from tests.test_sia4_client import FAKE_PIN, FakeConnection

    monkeypatch.setattr(sia4_runtime, "_RECONNECT_MIN", 0.01)
    connects = []

    class ClockTimeout(FakeConnection):
        async def connect(self):
            connects.append(self)
            await super().connect()

        async def exchange(self, block):
            _, data, _ = sia4.parse_block(block)
            if data == b"TD" and len(connects) == 1:
                self.connected = False  # as SIA4Connection does on a timeout
                raise sia4.SIA4TimeoutError("SIA4 read timed out")
            if data.startswith(b"TD"):
                return sia4.FN_EXTENDED, b"TD*" + sia4.encode_td(datetime.now())
            return await super().exchange(block)

    client = sia4.SIA4Client("panel.test", 10005, connection_factory=ClockTimeout)
    client.set_pin(FAKE_PIN)
    hass = _Hass()
    hass.config = type("Config", (), {"time_zone": "UTC"})()
    runtime = SIA4Runtime(hass, None, GalaxyState(), client, {"sia4_time_sync": True})
    runtime.interval = 0.01
    runtime.start()
    try:
        await _wait_for(lambda: len(connects) >= 2 and runtime.available)
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_watchdog_survives_a_failed_check_and_restarts_if_ended(monkeypatch):
    import asyncio

    monitor = SIAWatchdog(GalaxyState())
    calls = []

    def broken_check():
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(monitor, "check", broken_check)
    try:
        # A tiny interval makes the monitor check every few milliseconds.
        monitor.heartbeat("ip_check", 0.005, "012345")
        await _wait_for(lambda: len(calls) >= 2)  # still running after a failure
        assert not monitor._task.done()
        # A monitor that ended anyway is started again by the next heartbeat.
        monitor._task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await monitor._task
        monitor.heartbeat("ip_check", 0.005, "012345")
        assert not monitor._task.done()
    finally:
        await monitor.stop()


@pytest.mark.asyncio
async def test_sia4_backoff_grows_while_the_panel_answers_only_the_login(monkeypatch, caplog):
    """A panel holding a stale session accepts the login but answers nothing."""
    import logging

    from custom_components.honeywell_galaxy import sia4, sia4_runtime
    from tests.test_sia4_client import FAKE_PIN, FakeConnection

    monkeypatch.setattr(sia4_runtime, "_RECONNECT_MIN", 0.01)
    monkeypatch.setattr(sia4_runtime, "_RECONNECT_MAX", 0.04)

    class LoginOnly(FakeConnection):
        async def exchange(self, block):
            if sia4.parse_block(block)[0] == sia4.FN_LOGIN:
                return await super().exchange(block)
            self.connected = False  # as SIA4Connection does on a timeout
            raise sia4.SIA4TimeoutError("SIA4 read timed out")

    client = sia4.SIA4Client("panel.test", 10005, connection_factory=LoginOnly)
    client.set_pin(FAKE_PIN)
    runtime = SIA4Runtime(_Hass(), None, GalaxyState(), client, {})
    caplog.set_level(logging.INFO, logger=sia4_runtime.__name__)
    runtime.start()
    try:
        await _wait_for(lambda: caplog.text.count("reconnecting in 0.04s") >= 2)
        # The version read timed out: never logged as connected.
        assert "SIA4 connected to panel" not in caplog.text
        assert not runtime.available
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_sia4_backoff_starts_afresh_after_a_session_that_polled(monkeypatch, caplog):
    import logging

    from custom_components.honeywell_galaxy import sia4, sia4_runtime
    from tests.test_sia4_client import FAKE_PIN, FakeConnection

    monkeypatch.setattr(sia4_runtime, "_RECONNECT_MIN", 0.01)
    monkeypatch.setattr(sia4_runtime, "_RECONNECT_MAX", 0.04)

    class DropsAfterOnePoll(FakeConnection):
        """Each connection answers one full poll, then times out."""

        polled = False

        async def exchange(self, block):
            data = sia4.parse_block(block)[1]
            if data == b"ZS1" and self.polled:
                self.connected = False
                raise sia4.SIA4TimeoutError("SIA4 read timed out")
            if data == b"OR1000":
                self.polled = True
            return await super().exchange(block)

    client = sia4.SIA4Client("panel.test", 10005, connection_factory=DropsAfterOnePoll)
    client.set_pin(FAKE_PIN)
    runtime = SIA4Runtime(_Hass(), None, GalaxyState(), client, {})
    runtime.interval = 0.01
    caplog.set_level(logging.WARNING, logger=sia4_runtime.__name__)
    runtime.start()
    try:
        await _wait_for(lambda: caplog.text.count("reconnecting in") >= 3)
        # Every session polled, so the wait never grows.
        assert caplog.text.count("reconnecting in 0.01s") == caplog.text.count("reconnecting in")
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_clock_is_not_written_when_it_could_not_be_read():
    from custom_components.honeywell_galaxy import sia4

    client = AsyncMock()
    client.read_time.side_effect = sia4.SIA4RejectError("SIA4 read was rejected")
    hass = _Hass()
    hass.config = type("Config", (), {"time_zone": "UTC"})()
    runtime = SIA4Runtime(hass, None, GalaxyState(), client, {"sia4_time_sync": True})
    await runtime._maybe_sync_time()
    client.set_time.assert_not_called()


@pytest.mark.asyncio
async def test_tamper_and_fault_clear_when_their_read_turns_off():
    from custom_components.honeywell_galaxy.sia4 import SIA4Poll

    state = GalaxyState()
    runtime = SIA4Runtime(_Hass(), None, state, AsyncMock(), {})
    runtime._apply(SIA4Poll(zone_tamper={1011}, zone_fault={1012}))
    assert state.zones[1011].tamper and state.zones[1012].fault
    runtime._apply(SIA4Poll(zone_tamper={1011}, zone_fault={1012}))
    runtime._apply(SIA4Poll())  # both reads just turned off
    assert not state.zones[1011].tamper and not state.zones[1012].fault
    # From then on SIA3 owns tamper: a later poll does not touch it.
    state.zones[1011].tamper = True
    runtime._apply(SIA4Poll())
    assert state.zones[1011].tamper


@pytest.mark.asyncio
async def test_commands_say_not_connected_while_sia4_is_down():
    from unittest.mock import MagicMock

    from custom_components.honeywell_galaxy.sia4_runtime import SIA4CommandNotAllowed

    client = MagicMock()
    client.connected = False
    client.group_command = AsyncMock()
    runtime = SIA4Runtime(_Hass(), None, GalaxyState(), client, {"sia4_extra_commands": True})
    for command in (
        runtime.set_alarm("A", "away"),
        runtime.set_zone_omit(1011, True),
        runtime.set_output_function(7, True),
    ):
        with pytest.raises(SIA4CommandNotAllowed) as caught:
            await command
        assert caught.value.key == "sia4_not_connected"
    client.group_command.assert_not_called()
