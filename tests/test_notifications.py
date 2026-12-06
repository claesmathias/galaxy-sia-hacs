"""No external delivery: test filtering and queue isolation with fake HA services."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.honeywell_galaxy.notifications import GalaxyNotifications
from custom_components.honeywell_galaxy.sia_server import GalaxyState, _parse_new_event


def _background_task(coro, name):
    return asyncio.get_running_loop().create_task(coro, name=name)


def fixture(**options):
    hass = SimpleNamespace(
        bus=SimpleNamespace(async_fire=MagicMock()),
        services=SimpleNamespace(async_call=AsyncMock()),
        async_create_background_task=_background_task,
    )
    state = GalaxyState()
    manager = GalaxyNotifications(hass, "entry", state, options)
    return hass, state, manager


def test_disabled_notifications_still_emit_structured_automation_events():
    hass, state, manager = fixture()
    state.update_from_event(
        _parse_new_event(b"da1025/ti0851/id0025/ri0001/BA1001"), "Front door", "012345"
    )
    event = hass.bus.async_fire.call_args.args[1]
    assert event["zone"] == 1001
    assert event["group"] == "0001"
    assert event["user"] == "0025"
    assert event["category"] == "alarm"
    assert event["entry_id"] == "entry"
    assert manager.queue.empty()


@pytest.mark.asyncio
async def test_filters_duplicates_and_delivery_failure_do_not_block_other_targets():
    hass, state, manager = fixture(
        notifications_enabled=True,
        notify_categories=["alarm"],
        notify_codes="BA FA",
        notify_services=["notify.bad", "persistent_notification.create"],
    )
    hass.services.async_call.side_effect = [RuntimeError("private payload"), None]
    manager.start()
    try:
        alarm = _parse_new_event(b"ti0851/BA1001")
        state.update_from_event(alarm, "Door", "012345")
        state.update_from_event(alarm, "Door", "012345")
        state.update_from_event(_parse_new_event(b"ti0851/CL"), "", "012345")
        await asyncio.wait_for(manager.queue.join(), 1)
        assert hass.services.async_call.await_count == 2
        assert hass.services.async_call.call_args.args[:2] == (
            "persistent_notification",
            "create",
        )
        assert "Door" in hass.services.async_call.call_args.args[2]["message"]
        assert hass.bus.async_fire.call_count == 2
    finally:
        await manager.stop()
    state.update_from_event(_parse_new_event(b"ti0852/BA1001"), "", "012345")
    assert hass.bus.async_fire.call_count == 2


@pytest.mark.parametrize(
    "event, expected",
    [
        ({"panel_ti": "0851", "ascii": "Front door", "zone": 1001}, "0851 Front door (Zone 1001)"),
        ({"panel_ti": "0851", "ascii": "Zone 101 open", "zone": 101}, "0851 Zone 101 open"),
        ({"ascii": "Zone 1010 open", "zone": 101}, "?? Zone 1010 open (Zone 101)"),
        (
            {
                "panel_ti": "0851",
                "code": "BA",
                "desc": "Burglary",
                "user": "0025",
                "zone": 1001,
                "group": "0001",
                "peripheral": "0002",
                "value": "012",
            },
            "0851 Event: BA (Burglary) User: 25 Zone: 1001 Area: 1 Peripheral: 2 Value: 012",
        ),
        ({"code": "RX", "desc": "Manual Test"}, "?? Event: RX (Manual Test)"),
    ],
)
def test_sia_server_message_layout(event, expected):
    from custom_components.honeywell_galaxy.notifications import format_notification_text

    assert format_notification_text(event) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "site, expected", [("Home", "Galaxy alarm: Home"), ("", "Galaxy alarm: 001234")]
)
async def test_sia_server_title_uses_site_or_account(site, expected):
    hass, state, manager = fixture(
        notifications_enabled=True,
        site_name=site,
    )
    manager.start()
    try:
        manager.receive({"code": "BA", "desc": "Burglary", "account": "001234"})
        await asyncio.wait_for(manager.queue.join(), 1)
        payload = hass.services.async_call.call_args.args[2]
        assert payload == {"title": expected, "message": "?? Event: BA (Burglary)"}
    finally:
        await manager.stop()
