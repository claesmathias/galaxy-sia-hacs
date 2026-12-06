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
