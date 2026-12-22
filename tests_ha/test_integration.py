"""Run with real Home Assistant installed; no local import stubs."""

import asyncio
import logging
import sys
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.config_entries import ConfigEntries, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.honeywell_galaxy import async_setup_entry, async_unload_entry
from custom_components.honeywell_galaxy.alarm_control_panel import GalaxyAlarmPanel
from custom_components.honeywell_galaxy.config_flow import (
    GalaxySIAConfigFlow,
    GalaxySIAOptionsFlow,
    connection_schema,
    schema,
    validate,
)
from custom_components.honeywell_galaxy.const import (
    CONF_ACCOUNT_FILTER,
    CONF_MODEL,
    CONF_PANEL_IP,
    CONF_SIA4_ENABLED,
    CONF_SIA4_PIN,
    CONF_SIA_ENABLED,
    DOMAIN,
    SERVICE_ARM_AWAY,
)
from custom_components.honeywell_galaxy.data import GalaxyData
from custom_components.honeywell_galaxy.sia_server import (
    GalaxyState,
    GroupState,
    ZoneState,
)


def device_fields(info) -> dict:
    """A DeviceInfo's set fields as a plain dict.

    DeviceInfo is a TypedDict up to HA 2026.11 and a class from 2026.12, where
    reading it as a mapping is deprecated.
    """
    return dict(info) if isinstance(info, dict) else info.as_dict()


def sia4_runtime(**overrides):
    """A stand-in for a connected SIA4 runtime."""
    values = {
        "available": True,
        "version": "FX020 V3.52",
        "interval": 2,
        "zone_alarm": True,
        "zone_omit": True,
        "time_sync": False,
        "stop": AsyncMock(),
        "set_alarm": AsyncMock(),
        "set_zone_omit": AsyncMock(),
        "set_output_function": AsyncMock(),
        "extra_commands": False,
    }
    return SimpleNamespace(**{**values, **overrides})


def attach(entry, state=None, *, loaded=False, **connections):
    """Give a test entry its runtime data, as async_setup_entry would."""
    entry.runtime_data = GalaxyData(
        state=state or GalaxyState(), options=dict(entry.options), **connections
    )
    if loaded:
        object.__setattr__(entry, "state", ConfigEntryState.LOADED)
    return entry.runtime_data


async def load_registries(hass):
    """The device and issue registries Home Assistant loads at startup."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import issue_registry as ir

    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    await ir.async_load(hass, load_empty=True)


async def load_entity_registry(hass):
    """The entity registry. From HA 2026.12 it waits for the config entries
    to be loaded, so a bare test instance gets an empty, loaded set."""
    from homeassistant.helpers import entity_registry as er

    if hass.config_entries is None:
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
    await er.async_load(hass, load_empty=True)


def make_entry(data=None, options=None):
    return ConfigEntry(
        domain=DOMAIN,
        title="Galaxy",
        data=data
        or {
            CONF_PANEL_IP: "panel.test",
            CONF_SIA4_ENABLED: True,
            CONF_SIA4_PIN: "1234",
            CONF_SIA_ENABLED: True,
            CONF_ACCOUNT_FILTER: "123456",
        },
        options=options or {},
        source="user",
        version=1,
        minor_version=1,
        unique_id="panel.test",
        discovery_keys={},
        subentries_data=[],
    )


@pytest.mark.asyncio
async def test_config_flow_form_uses_real_selectors(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    flow = GalaxySIAConfigFlow()
    flow.hass = hass
    result = await flow.async_step_user()
    assert result["step_id"] == "user"
    assert result["data_schema"] is not None
    await hass.async_stop()


@pytest.mark.asyncio
async def test_platform_setup_failure_stops_both_connections(tmp_path):
    from homeassistant.exceptions import ConfigEntryNotReady

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    entry = make_entry()
    hass.config_entries._entries[entry.entry_id] = entry
    server = MagicMock(start=AsyncMock(), stop=AsyncMock())
    sia4 = sia4_runtime()
    with (
        patch("custom_components.honeywell_galaxy.GalaxySIAServer", return_value=server),
        patch("custom_components.honeywell_galaxy._start_sia4", return_value=sia4),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new=AsyncMock(side_effect=RuntimeError("platform failed")),
        ),
        pytest.raises(ConfigEntryNotReady),
    ):
        await async_setup_entry(hass, entry)
    server.stop.assert_awaited_once()
    sia4.stop.assert_awaited_once()
    await hass.async_stop()


@pytest.mark.asyncio
async def test_diagnostics_never_include_config_display_or_logs(tmp_path):
    from custom_components.honeywell_galaxy.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    hass = HomeAssistant(str(tmp_path))
    entry = make_entry()
    attach(entry, sia4=sia4_runtime())
    await load_registries(hass)
    result = await async_get_config_entry_diagnostics(hass, entry)
    for private in ("1234", "panel.test", "123456"):
        assert private not in str(result)
    assert result["sia4"]["connected"] is True
    assert result["sia4"]["panel_version"] == "FX020 V3.52"
    assert result["settings"]["sia4_pin"] == "**SET**"
    assert result["settings"]["account_filter"] == "**SET**"
    assert result["settings"]["sia_enabled"] is True
    assert "transport" not in result
    await hass.async_stop()


@pytest.mark.asyncio
async def test_all_platform_entities_load_with_real_home_assistant(tmp_path):
    import importlib

    from homeassistant.helpers import device_registry as dr

    hass = HomeAssistant(str(tmp_path))
    entry = make_entry()
    state = GalaxyState()
    state.panel.online = True
    state.groups["A"] = GroupState("A")
    state.hub_device_id = "hub-device"
    state.zones[1001] = ZoneState(1001, name="Front door")
    # Entities exist only for configured zones/outputs (config subentries).
    state.zone_config = {
        1001: {
            "address": 1001,
            "label": "Front door",
            "function": "Entry",
            "module": "Panel",
            "subentry_id": "zone-sub",
        }
    }
    state.output_config = {
        "1002": {
            "address": "1002",
            "label": "Strobe",
            "function": "Strobe",
            "module": "Panel",
            "polarity": "POS",
            "subentry_id": "output-sub",
        }
    }
    attach(entry, state, sia4=sia4_runtime())
    entities = []
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    await load_entity_registry(hass)
    for platform in [
        "alarm_control_panel",
        "binary_sensor",
        "sensor",
        "switch",
        "device_tracker",
    ]:
        module = importlib.import_module(f"custom_components.honeywell_galaxy.{platform}")
        await module.async_setup_entry(hass, entry, lambda new, **_: entities.extend(new))
    assert len(entities) >= 19
    for entity in entities:
        entity.hass = hass
        # Static names are translated (by key); dynamic ones come from the panel.
        assert entity.translation_key or device_fields(entity.device_info)["name"]
        assert entity.unique_id
        assert entity.device_info
        entity.extra_state_attributes
        entity.available
    assert any(
        entity.translation_key == "zone_alarm"
        and device_fields(entity.device_info)["name"] == "Front door"
        for entity in entities
    )
    # Outputs keep the names the user gave them.
    named = {e.name: e for e in entities if device_fields(e.device_info)["name"] == "Outputs"}
    from custom_components.honeywell_galaxy.device_tracker import GalaxyPanelTracker

    tracker = next(entity for entity in entities if isinstance(entity, GalaxyPanelTracker))
    assert tracker.state == "home"  # is_connected drives the state
    state.panel.online = False
    assert tracker.state == "not_home"
    state.panel.sia4_online = True  # SIA4 alone also reaches the panel.
    assert tracker.state == "home"
    strobe = named["Strobe"]
    assert strobe.extra_state_attributes["polarity"] == "POS"
    assert strobe.available and strobe.is_on is False  # 1002 is in the SIA4 poll
    state.sia4_outputs[1002] = True
    assert strobe.is_on is True
    # Entities sit on the panel device, a device per zone or the Outputs
    # device; sub-devices connect through the panel. State-driven ones share
    # the base class, which subscribes on add and unsubscribes on removal.
    from custom_components.honeywell_galaxy.entity import GalaxyEntity

    devices = {device_fields(e.device_info)["name"]: device_fields(e.device_info) for e in entities}
    assert set(devices) == {"Honeywell Galaxy", "Front door", "Outputs"}
    assert devices["Front door"]["via_device_id"] == "hub-device"
    assert devices["Outputs"]["via_device_id"] == "hub-device"
    assert "via_device_id" not in devices["Honeywell Galaxy"]
    assert {
        e.translation_key for e in entities if device_fields(e.device_info)["name"] == "Front door"
    } == {
        None,  # the zone's open/closed state, named after the zone
        "zone_alarm",
        "zone_tamper",
        "zone_omitted",
        "zone_trouble",
        "zone_omit",
    }
    assert {e.name for e in entities if device_fields(e.device_info)["name"] == "Outputs"} == {
        "Strobe"
    }
    assert all(isinstance(entity, GalaxyEntity) for entity in entities)
    listeners = len(state._listeners)
    await strobe.async_added_to_hass()
    assert len(state._listeners) == listeners + 1
    strobe._call_on_remove_callbacks()
    assert len(state._listeners) == listeners
    await hass.async_stop()


@pytest.mark.asyncio
async def test_receiver_only_entry_runs_without_sia4(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    entry = make_entry(data={CONF_PANEL_IP: "panel.test", CONF_SIA_ENABLED: True})
    hass.config_entries._entries[entry.entry_id] = entry
    server = MagicMock()
    server.start = AsyncMock()
    server.stop = AsyncMock()
    try:
        with (
            patch("custom_components.honeywell_galaxy._start_sia4") as start_sia4,
            patch(
                "custom_components.honeywell_galaxy.GalaxySIAServer",
                return_value=server,
            ),
            patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
            patch.object(
                hass.config_entries,
                "async_unload_platforms",
                new=AsyncMock(return_value=True),
            ),
        ):
            assert await async_setup_entry(hass, entry)
            start_sia4.assert_not_called()
            assert entry.runtime_data.sia4 is None
            server.start.assert_awaited_once()
            assert await async_unload_entry(hass, entry)
            server.stop.assert_awaited_once()
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_sia4_only_entry_does_not_bind_receiver_ports(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    entry = make_entry(
        data={CONF_PANEL_IP: "panel.test", CONF_SIA4_ENABLED: True, CONF_SIA4_PIN: "1234"}
    )
    hass.config_entries._entries[entry.entry_id] = entry
    sia4 = sia4_runtime()
    try:
        with (
            patch("custom_components.honeywell_galaxy._start_sia4", return_value=sia4),
            patch("custom_components.honeywell_galaxy.GalaxySIAServer") as server,
            patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
            patch.object(
                hass.config_entries,
                "async_unload_platforms",
                new=AsyncMock(return_value=True),
            ),
        ):
            assert await async_setup_entry(hass, entry)
            server.assert_not_called()
            assert entry.runtime_data.sia4 is sia4
            assert entry.runtime_data.server is None and entry.runtime_data.notifications is None
            assert await async_unload_entry(hass, entry)
            sia4.stop.assert_awaited_once()
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_notification_options_validate_without_sending(tmp_path):
    from custom_components.honeywell_galaxy.const import (
        CONF_NOTIFICATIONS_ENABLED,
        CONF_NOTIFY_CODES,
        CONF_NOTIFY_SERVICES,
        CONF_SIA_ENABLED,
    )

    hass = HomeAssistant(str(tmp_path))
    values = {**make_entry().data, CONF_SIA_ENABLED: False, CONF_NOTIFICATIONS_ENABLED: True}
    assert await validate(hass, values) == {CONF_NOTIFICATIONS_ENABLED: "sia_required"}
    values.update({CONF_SIA_ENABLED: True, CONF_NOTIFY_SERVICES: ["homeassistant.stop"]})
    assert await validate(hass, values) == {CONF_NOTIFY_SERVICES: "invalid_notify_service"}
    values[CONF_NOTIFY_SERVICES] = ["persistent_notification.create"]
    values[CONF_NOTIFY_CODES] = "not-a-code"
    assert await validate(hass, values) == {CONF_NOTIFY_CODES: "invalid_notify_codes"}
    values[CONF_NOTIFY_CODES] = "BA FA"
    assert await validate(hass, values) == {}
    await hass.async_stop()


@pytest.mark.asyncio
async def test_sia_notification_uses_real_ha_bus_and_service_lifecycle(tmp_path):
    from custom_components.honeywell_galaxy.const import EVENT_SIA
    from custom_components.honeywell_galaxy.notifications import GalaxyNotifications
    from custom_components.honeywell_galaxy.sia_server import _parse_new_event

    hass = HomeAssistant(str(tmp_path))
    received = []
    delivered = []

    async def notify(call):
        delivered.append(call.data)

    hass.services.async_register("notify", "test_phone", notify)
    unsubscribe = hass.bus.async_listen(EVENT_SIA, lambda e: received.append(e.data))
    state = GalaxyState()
    manager = GalaxyNotifications(
        hass,
        "entry",
        state,
        {
            "notifications_enabled": True,
            "notify_categories": ["alarm"],
            "notify_services": ["notify.test_phone"],
            "notify_title": "Test alarm",
        },
    )
    manager.start()
    try:
        state.update_from_event(_parse_new_event(b"ti0851/BA1001"), "Front door", "012345")
        await asyncio.wait_for(manager.queue.join(), 1)
        await hass.async_block_till_done()
        assert delivered[0]["title"] == "Test alarm: 012345"
        assert "Front door" in delivered[0]["message"]
        assert received[0]["entry_id"] == "entry"
    finally:
        await manager.stop()
        unsubscribe()
        await hass.async_stop()


def test_legacy_time_sync_removed_new_sia4_present():
    # The connection schema never carried SIA4 or the old time-sync keys; SIA4
    # lives in its own options step. The retired DC-09 sender and time-sync
    # module stay gone.
    fields = {key.schema for key in connection_schema({}).schema}
    assert not any(key.startswith("time_sync") for key in fields)
    assert "sia4_pin" not in fields
    component = Path(__file__).resolve().parents[1] / "custom_components/honeywell_galaxy"
    assert not (component / "time_sync.py").exists()
    assert not (component / "sia_client.py").exists()
    # The confirmed SIA Level 4 protocol module is now present.
    assert (component / "sia4.py").exists()
    from custom_components.honeywell_galaxy import sia4

    assert sia4.build_group_command(1, sia4.GROUP_FULL_SET).endswith(b"\xc1")


@pytest.mark.asyncio
async def test_notification_menu_preserves_sia4_pin_and_validates_settings(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    flow = GalaxySIAOptionsFlow(make_entry())
    flow.hass = hass
    menu = await flow.async_step_init()
    assert menu["menu_options"] == [
        "connection",
        "zone_names",
        "output_names",
        "sia4",
        "notifications",
        "priorities",
        "troubleshooting",
    ]
    form = await flow.async_step_notifications()
    fields = {key.schema for key in form["data_schema"].schema}
    assert {
        "site_name",
        "account_filter",
        "event_port",
        "heartbeat_port",
        "notify_priority",
        "notifications_enabled",
    } <= fields
    assert CONF_SIA4_PIN not in fields
    values = {
        "site_name": "Home",
        "sia_enabled": True,
        "notifications_enabled": True,
        "account_filter": "001234, 005678",
        "event_port": 12000,
        "heartbeat_port": 12001,
        "notify_services": ["persistent_notification.create"],
        "notify_priority": "4",
    }
    saved = await flow.async_step_notifications(values)
    assert saved["data"][CONF_SIA4_PIN] == "1234"  # never shown, never lost
    assert saved["data"]["account_filter"] == "001234, 005678"
    bad = await flow.async_step_notifications({**values, "account_filter": "12"})
    assert bad["errors"] == {"account_filter": "invalid_account_filter"}
    assert saved["data"]["site_name"] == "Home"
    conflict = await flow.async_step_notifications({**values, "heartbeat_port": 12000})
    assert conflict["errors"] == {"heartbeat_port": "ports_conflict"}
    disabled = await flow.async_step_notifications(
        {
            **values,
            "notifications_enabled": False,
            "ip_check_enabled": False,
            "heartbeat_port": 12000,
        }
    )
    assert disabled["data"]["notifications_enabled"] is False
    duplicate = await flow.async_step_priorities({"notify_priority_1": "BA"})
    assert duplicate["errors"] == {"notify_priority_5": "duplicate_priority_code"}
    await hass.async_stop()


def test_event_priorities_match_reference_and_respect_overrides():
    from custom_components.honeywell_galaxy.notifications import (
        event_priority,
        mobile_priority_data,
    )

    assert [event_priority(code, {}) for code in ("RX", "OP", "XR", "BA", "ZZ")] == [
        2,
        3,
        4,
        5,
        5,
    ]
    assert event_priority("BA", {"notify_priority": "1"}) == 1
    assert event_priority("ZZ", {"notify_default_priority": "3"}) == 3
    assert event_priority("ZZ", {"notify_priority_2": "zz, rx"}) == 2
    assert mobile_priority_data(5)["push"]["interruption-level"] == "time-sensitive"
    assert mobile_priority_data(5, True)["push"]["sound"]["critical"] == 1
    assert mobile_priority_data(2, True)["push"]["interruption-level"] == "passive"


@pytest.mark.asyncio
async def test_notification_site_mobile_priority_and_disabled_queue(tmp_path):
    from custom_components.honeywell_galaxy.notifications import GalaxyNotifications

    hass = HomeAssistant(str(tmp_path))
    delivered = []

    async def notify(call):
        delivered.append(call.data)

    hass.services.async_register("notify", "mobile_app_test", notify)
    config = {
        "notifications_enabled": True,
        "site_name": "Home",
        "notify_services": ["notify.mobile_app_test"],
    }
    manager = GalaxyNotifications(hass, "entry", GalaxyState(), config)
    event = {"code": "BA", "desc": "Burglary"}
    try:
        manager.receive(event)
        config["notifications_enabled"] = False
        manager.start()
        await asyncio.wait_for(manager.queue.join(), 1)
        assert delivered == []
        config["notifications_enabled"] = True
        manager.receive(event)
        await asyncio.wait_for(manager.queue.join(), 1)
        assert delivered[0]["title"] == "Galaxy alarm: Home"
        assert delivered[0]["message"] == "?? Event: BA (Burglary)"
        assert delivered[0]["data"]["push"]["interruption-level"] == "time-sensitive"
    finally:
        await manager.stop()
        await hass.async_stop()


@pytest.mark.asyncio
async def test_sia_ip_check_listener_can_be_disabled():
    from custom_components.honeywell_galaxy.sia_server import GalaxySIAServer

    listener = MagicMock(wait_closed=AsyncMock())
    with patch(
        "custom_components.honeywell_galaxy.sia_server.asyncio.start_server",
        new=AsyncMock(return_value=listener),
    ) as start:
        server = GalaxySIAServer(GalaxyState(), "127.0.0.1", 12000, 12001, heartbeat_enabled=False)
        await server.start()
        assert start.await_count == 1
        assert start.call_args.args[2] == 12000
        await server.stop()
        listener.close.assert_called_once()


@pytest.mark.asyncio
async def test_device_picker_and_recipient_validation(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.services.async_register("notify", "mobile_app_phone", AsyncMock())
    hass.services.async_register("notify", "mobile_app_tablet", AsyncMock())
    hass.services.async_register("notify", "email", AsyncMock())
    flow = GalaxySIAOptionsFlow(make_entry())
    flow.hass = hass
    form = await flow.async_step_notifications()
    picker = next(
        value for key, value in form["data_schema"].schema.items() if key.schema == "notify_devices"
    )
    assert {option["value"] for option in picker.config["options"]} == {
        "notify.mobile_app_phone",
        "notify.mobile_app_tablet",
    }
    config = {
        **make_entry().data,
        "sia_enabled": True,
        "notifications_enabled": True,
        "notify_device_mode": "selected",
        "notify_devices": ["notify.mobile_app_phone"],
        "notify_services": [],
    }
    assert await validate(hass, config) == {}
    saved = await flow.async_step_notifications(config)
    assert saved["data"]["notify_devices"] == ["notify.mobile_app_phone"]
    assert await validate(hass, {**config, "notify_devices": []}) == {
        "notify_devices": "select_mobile_devices"
    }
    assert await validate(hass, {**config, "notify_devices": ["notify.email"]}) == {
        "notify_devices": "select_mobile_devices"
    }
    assert await validate(hass, {**config, "notify_device_mode": "all", "notify_devices": []}) == {}
    hass.services.async_remove("notify", "mobile_app_phone")
    hass.services.async_remove("notify", "mobile_app_tablet")
    assert await validate(hass, {**config, "notify_device_mode": "all"}) == {
        "notify_device_mode": "no_mobile_devices"
    }
    await hass.async_stop()


@pytest.mark.asyncio
async def test_all_devices_refresh_on_delivery_and_selected_never_broadcast(tmp_path):
    from custom_components.honeywell_galaxy.notifications import (
        GalaxyNotifications,
        notification_destinations,
    )

    hass = HomeAssistant(str(tmp_path))
    delivered = []

    async def notify(call):
        delivered.append(call.service)

    hass.services.async_register("notify", "mobile_app_phone", notify)
    hass.services.async_register("notify", "email", notify)
    config = {
        "notifications_enabled": True,
        "notify_device_mode": "all",
        "notify_services": ["notify.email"],
    }
    manager = GalaxyNotifications(hass, "entry", GalaxyState(), config)
    manager.start()
    try:
        manager.receive({"code": "BA", "desc": "Burglary"})
        await asyncio.wait_for(manager.queue.join(), 1)
        assert delivered == ["mobile_app_phone"]
        hass.services.async_register("notify", "mobile_app_tablet", notify)
        manager.receive({"code": "BA", "desc": "Burglary"})
        await asyncio.wait_for(manager.queue.join(), 1)
        assert delivered == [
            "mobile_app_phone",
            "mobile_app_phone",
            "mobile_app_tablet",
        ]
        delivered.clear()
        config.update(
            notify_device_mode="selected",
            notify_devices=["notify.mobile_app_tablet", "notify.mobile_app_tablet"],
        )
        manager.receive({"code": "BA", "desc": "Burglary"})
        await asyncio.wait_for(manager.queue.join(), 1)
        assert delivered == ["mobile_app_tablet"]
        hass.services.async_remove("notify", "mobile_app_tablet")
        assert notification_destinations(hass, config) == []
        delivered.clear()
        manager.receive({"code": "BA", "desc": "Burglary"})
        await asyncio.wait_for(manager.queue.join(), 1)
        assert delivered == []
        assert notification_destinations(hass, {"notify_services": ["notify.email"]}) == [
            "notify.email"
        ]
    finally:
        await manager.stop()
        await hass.async_stop()


@pytest.mark.asyncio
async def test_device_configuration_link_and_missing_iphone_guidance(tmp_path):
    from homeassistant.helpers import device_registry as dr

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    entry = make_entry()
    hass.config_entries._entries[entry.entry_id] = entry
    entity = GalaxyAlarmPanel(entry, GalaxyState(), "A")
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **device_fields(entity.device_info)
    )
    assert (
        device.configuration_url
        == "homeassistant://config/integrations/integration/honeywell_galaxy"
    )
    flow = GalaxySIAOptionsFlow(entry)
    flow.hass = hass
    form = await flow.async_step_notifications()
    guidance = form["description_placeholders"]["mobile_device_status"]
    assert "No mobile notification devices" in guidance
    assert "iPhone" in guidance and "same server" in guidance
    hass.services.async_register("notify", "mobile_app_iphone", AsyncMock())
    form = await flow.async_step_notifications()
    assert form["description_placeholders"]["mobile_device_status"].startswith("1 mobile")
    await hass.async_stop()


@pytest.mark.asyncio
async def test_sia_reliability_settings_are_exposed_and_validated(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    flow = GalaxySIAOptionsFlow(make_entry())
    flow.hass = hass
    try:
        form = await flow.async_step_notifications()
        fields = {key.schema for key in form["data_schema"].schema}
        assert {
            "watchdog_enabled",
            "watchdog_threshold",
            "watchdog_notify",
            "event_heartbeat_enabled",
            "notify_retries",
        } <= fields
        saved = await flow.async_step_notifications(
            {
                "watchdog_enabled": True,
                "watchdog_threshold": 3.0,
                "watchdog_notify": False,
                "event_heartbeat_enabled": True,
                "notify_retries": 4,
            }
        )
        assert saved["type"] == "create_entry"
        assert saved["data"]["watchdog_threshold"] == 3.0
        assert saved["data"]["notify_retries"] == 4
        assert saved["data"][CONF_SIA4_PIN] == "1234"
        for options in (
            {"watchdog_threshold": 0},
            {"watchdog_threshold": float("nan")},
            {"notify_retries": -1},
            {"notify_retries": 1.5},
            {"notify_retries": 11},
        ):
            assert await validate(hass, {**make_entry().data, **options})
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_sia_connectivity_is_independent_of_sia4_connectivity(tmp_path):
    from custom_components.honeywell_galaxy.binary_sensor import GalaxyPanelBinary

    hass = HomeAssistant(str(tmp_path))
    state = GalaxyState()
    entry = make_entry()
    attach(entry, state, sia4=sia4_runtime())
    sia3 = GalaxyPanelBinary(entry, state, "sia_online")
    sia4 = GalaxyPanelBinary(entry, state, "sia4_online")
    online = GalaxyPanelBinary(entry, state, "online")
    for sensor in (sia3, sia4, online):
        sensor.hass = hass
    assert sia3.is_on is None and sia4.is_on is False and online.is_on is False
    state.panel.sia_online = True
    state.panel.sia4_online = False
    assert sia3.is_on is True and sia4.is_on is False
    state.panel.sia_online = False
    state.panel.sia4_online = True
    assert sia3.is_on is False and sia4.is_on is True
    # The panel counts as online while either connection reaches it.
    assert online.is_on is True
    assert all(sensor.available for sensor in (sia3, sia4, online))
    await hass.async_stop()


@pytest.mark.asyncio
async def test_power_entities_use_sia_reports(tmp_path):
    from custom_components.honeywell_galaxy.binary_sensor import GalaxyPanelBinary
    from custom_components.honeywell_galaxy.sia_server import _parse_new_event

    hass = HomeAssistant(str(tmp_path))
    entry, state = make_entry(), GalaxyState()
    attach(entry, state, server=MagicMock())
    ac = GalaxyPanelBinary(entry, state, "ac_power")
    battery = GalaxyPanelBinary(entry, state, "battery")
    ac.hass = battery.hass = hass
    try:
        assert ac.available and battery.available
        assert ac.is_on is None and battery.is_on is None
        state.update_from_event(_parse_new_event(b"AT"))
        assert ac.is_on is False and battery.is_on is None
        state.update_from_event(_parse_new_event(b"YT"))
        assert battery.is_on is True  # HA battery class means low/problem.
        state.update_from_event(_parse_new_event(b"AR"))
        state.update_from_event(_parse_new_event(b"YR"))
        assert ac.is_on is True and battery.is_on is False
        assert ac.available and battery.available
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_zone_devices_follow_labels_and_only_orphans_can_be_deleted(tmp_path):
    from homeassistant.helpers import device_registry as dr

    from custom_components.honeywell_galaxy import async_remove_config_entry_device
    from custom_components.honeywell_galaxy.entity import (
        async_sync_zone_device_names,
        galaxy_device_info,
        outputs_device_info,
        zone_device_info,
    )

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    entry = make_entry()
    hass.config_entries._entries[entry.entry_id] = entry
    state = GalaxyState()
    state.zone_config = {1001: {"address": 1001, "label": "Front door"}}
    attach(entry, state)
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    registry = dr.async_get(hass)
    hub = registry.async_get_or_create(
        config_entry_id=entry.entry_id, **device_fields(galaxy_device_info(entry))
    )
    state.hub_device_id = hub.id
    zone = registry.async_get_or_create(
        config_entry_id=entry.entry_id, **device_fields(zone_device_info(entry, state, 1001))
    )
    outputs = registry.async_get_or_create(
        config_entry_id=entry.entry_id, **device_fields(outputs_device_info(entry, state))
    )
    assert zone.name == "Front door" and zone.via_device_id == hub.id
    assert outputs.via_device_id == hub.id

    # A new label renames the device; a name the user set still wins.
    state.zone_config[1001]["label"] = "Hall"
    async_sync_zone_device_names(hass, entry, state)
    assert registry.async_get(zone.id).name == "Hall"
    registry.async_update_device(zone.id, name_by_user="Hallway PIR")
    state.zone_config[1001]["label"] = "Hall 2"
    async_sync_zone_device_names(hass, entry, state)
    assert registry.async_get(zone.id).name_by_user == "Hallway PIR"

    # Only a zone the panel, model and configuration no longer have is
    # deletable, and the Outputs device while no output is configured.
    state.output_config = {"1002": {"address": "1002", "label": "Strobe"}}
    for device in (hub, outputs, zone):
        assert not await async_remove_config_entry_device(hass, entry, device)
    state.zone_config = {}
    assert await async_remove_config_entry_device(hass, entry, zone)
    state.output_config = {}
    assert await async_remove_config_entry_device(hass, entry, outputs)
    assert not await async_remove_config_entry_device(hass, entry, hub)
    await hass.async_stop()


@pytest.mark.real_hub_device
@pytest.mark.asyncio
async def test_hub_device_is_registered_before_sub_devices(tmp_path):
    from homeassistant.helpers import device_registry as dr

    from custom_components.honeywell_galaxy import _async_register_hub_device
    from custom_components.honeywell_galaxy.entity import galaxy_device_info

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    entry = make_entry()
    hass.config_entries._entries[entry.entry_id] = entry
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    hub_id = _async_register_hub_device(hass, entry)
    identifier = next(iter(device_fields(galaxy_device_info(entry))["identifiers"]))
    hub = dr.async_get(hass).async_get_device_by_identifier(identifier, entry.entry_id)
    assert hub is not None and hub.id == hub_id and hub.name == "Honeywell Galaxy"
    # Registering again on reload finds the same device.
    assert _async_register_hub_device(hass, entry) == hub_id
    await hass.async_stop()


@pytest.mark.asyncio
async def test_device_diagnostics_cover_zone_outputs_and_panel_without_names(tmp_path):
    from homeassistant.helpers import device_registry as dr

    from custom_components.honeywell_galaxy.diagnostics import async_get_device_diagnostics
    from custom_components.honeywell_galaxy.entity import (
        galaxy_device_info,
        outputs_device_info,
        zone_device_info,
    )

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    entry = make_entry()
    hass.config_entries._entries[entry.entry_id] = entry
    await load_registries(hass)
    state = GalaxyState()
    state.zones[1001] = ZoneState(1001, name="Secret hallway", open=True)
    state.zone_config = {1001: {"address": 1001, "label": "Secret hallway", "function": "Entry"}}
    state.output_config = {"1002": {"address": "1002", "label": "Secret siren", "polarity": "POS"}}
    attach(entry, state)
    registry = dr.async_get(hass)
    hub = registry.async_get_or_create(
        config_entry_id=entry.entry_id, **device_fields(galaxy_device_info(entry))
    )
    state.hub_device_id = hub.id
    zone = registry.async_get_or_create(
        config_entry_id=entry.entry_id, **device_fields(zone_device_info(entry, state, 1001))
    )
    outputs = registry.async_get_or_create(
        config_entry_id=entry.entry_id, **device_fields(outputs_device_info(entry, state))
    )

    zone_result = await async_get_device_diagnostics(hass, entry, zone)
    assert zone_result["zone"]["open"] is True and zone_result["zone"]["function"] == "Entry"
    assert zone_result["zone"]["has_label"] is True
    output_result = await async_get_device_diagnostics(hass, entry, outputs)
    assert output_result["outputs"][0]["polarity"] == "POS"
    panel_result = await async_get_device_diagnostics(hass, entry, hub)
    assert panel_result["zones"]["open"] == 1 and panel_result["devices"] == 3
    for result in (zone_result, output_result, panel_result):
        assert "Secret" not in str(result) and "1234" not in str(result)
    await hass.async_stop()


@pytest.mark.asyncio
async def test_actions_are_registered_once_and_check_the_target_entry(tmp_path):
    from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

    from custom_components.honeywell_galaxy import async_setup

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    assert await async_setup(hass, {})
    for service in ("arm_away", "arm_home", "disarm", "reset", "force_arm", "set_output_function"):
        assert hass.services.has_service(DOMAIN, service)
    for retired in ("arm_night", "omit_zone", "keypad_key", "fetch_logs"):
        assert not hass.services.has_service(DOMAIN, retired)
    entry = make_entry()
    hass.config_entries._entries[entry.entry_id] = entry
    group = {"group": "B"}
    with pytest.raises(ServiceValidationError, match="not loaded"):
        await hass.services.async_call(
            DOMAIN, SERVICE_ARM_AWAY, {**group, "entry_id": entry.entry_id}, blocking=True
        )
    with pytest.raises(ServiceValidationError, match="Select a configured"):
        await hass.services.async_call(
            DOMAIN, SERVICE_ARM_AWAY, {**group, "entry_id": "missing"}, blocking=True
        )
    # Without entry_id an action needs exactly one loaded panel.
    with pytest.raises(ServiceValidationError, match="Select a configured"):
        await hass.services.async_call(DOMAIN, SERVICE_ARM_AWAY, group, blocking=True)
    data = attach(entry, loaded=True)
    with pytest.raises(HomeAssistantError, match="SIA Level 4"):
        await hass.services.async_call(DOMAIN, SERVICE_ARM_AWAY, group, blocking=True)
    data.sia4 = sia4_runtime()
    await hass.services.async_call(DOMAIN, SERVICE_ARM_AWAY, group, blocking=True)
    data.sia4.set_alarm.assert_awaited_once_with("B", "away")
    await hass.services.async_call(DOMAIN, "reset", {"group": "b"}, blocking=True)
    data.sia4.set_alarm.assert_awaited_with("B", "reset")
    with pytest.raises(ServiceValidationError, match="Group must be"):
        await hass.services.async_call(DOMAIN, "reset", {"group": "A1"}, blocking=True)
    await hass.services.async_call(
        DOMAIN, "set_output_function", {"function": 7, "on": True}, blocking=True
    )
    data.sia4.set_output_function.assert_awaited_once_with(7, True, "all")
    await hass.async_stop()


@pytest.mark.asyncio
async def test_setup_form_asks_for_sia_connections_only(tmp_path):
    fields = {key.schema for key in schema().schema}
    assert {CONF_MODEL, CONF_PANEL_IP, CONF_SIA4_ENABLED, CONF_SIA4_PIN, CONF_SIA_ENABLED} <= fields
    for old_field in ("user_number", "pin", "password", "keypad_enabled", "transport"):
        assert old_field not in fields
    assert {key.schema for key in connection_schema({}).schema} == {CONF_MODEL, CONF_PANEL_IP}


def setup_flow(hass):
    hass.config_entries = ConfigEntries(hass, {})
    flow = GalaxySIAConfigFlow()
    flow.hass = hass
    flow.context = {"source": "user"}
    return flow


@pytest.mark.asyncio
async def test_setup_flow_creates_entry_with_sia4_and_receiver(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    flow = setup_flow(hass)
    try:
        result = await flow.async_step_user(
            {
                CONF_MODEL: "flex_20",
                CONF_PANEL_IP: "new.panel.test",
                CONF_SIA4_ENABLED: True,
                CONF_SIA4_PIN: " 907162 ",
                CONF_SIA_ENABLED: True,
                CONF_ACCOUNT_FILTER: "",
            }
        )
        assert result["type"] == "create_entry"
        assert result["title"] == "Galaxy (new.panel.test)"
        assert result["data"][CONF_SIA4_PIN] == "907162"
        assert result["data"][CONF_SIA_ENABLED] is True
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_setup_flow_needs_a_connection_and_a_valid_pin(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    flow = setup_flow(hass)
    base = {CONF_PANEL_IP: "new.panel.test", CONF_SIA_ENABLED: False}
    try:
        cases = [
            ({CONF_SIA4_ENABLED: True, CONF_SIA4_PIN: ""}, {CONF_SIA4_PIN: "sia4_pin_required"}),
            ({CONF_SIA4_ENABLED: True, CONF_SIA4_PIN: "12ab"}, {CONF_SIA4_PIN: "invalid_sia4_pin"}),
            ({CONF_SIA4_ENABLED: False, CONF_SIA4_PIN: ""}, {"base": "no_connection"}),
        ]
        for values, errors in cases:
            result = await flow.async_step_user({**base, **values})
            assert result["type"] == "form" and result["errors"] == errors
            assert "12ab" not in str(result)
        # Receiver only: a PIN typed with SIA4 off is not kept.
        result = await flow.async_step_user(
            {**base, CONF_SIA_ENABLED: True, CONF_SIA4_ENABLED: False, CONF_SIA4_PIN: "1234"}
        )
        assert result["type"] == "create_entry"
        assert CONF_SIA4_PIN not in result["data"]
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_options_keep_at_least_one_connection(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    entry = make_entry(
        data={CONF_PANEL_IP: "panel.test", CONF_SIA4_ENABLED: True, CONF_SIA4_PIN: "1234"}
    )
    flow = GalaxySIAOptionsFlow(entry)
    flow.hass = hass
    try:
        form = await flow.async_step_sia4()
        assert form["step_id"] == "sia4"
        result = await flow.async_step_sia4({CONF_SIA4_ENABLED: False})
        assert result["errors"] == {"base": "no_connection"}
        result = await flow.async_step_sia4({CONF_SIA4_ENABLED: True, CONF_SIA4_PIN: "x1"})
        assert result["errors"] == {CONF_SIA4_PIN: "invalid_sia4_pin"}
        saved = await flow.async_step_sia4({CONF_SIA4_ENABLED: True, CONF_SIA4_PIN: ""})
        assert saved["type"] == "create_entry" and saved["data"][CONF_SIA4_PIN] == "1234"
        panel = await flow.async_step_connection({CONF_MODEL: "flex_50", CONF_PANEL_IP: "new.test"})
        assert panel["type"] == "create_entry"
        assert panel["data"][CONF_PANEL_IP] == "new.test" and panel["data"][CONF_MODEL] == "flex_50"
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_receiver_only_alarm_panel_is_read_only(tmp_path):
    from homeassistant.components.alarm_control_panel import AlarmControlPanelEntityFeature
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.honeywell_galaxy.sia_server import _parse_new_event

    hass = HomeAssistant(str(tmp_path))
    entry, state = make_entry(), GalaxyState()
    panel = GalaxyAlarmPanel(entry, state, "A")
    panel.hass = hass
    try:
        assert panel.supported_features == AlarmControlPanelEntityFeature(0)
        assert not panel.available
        # Nothing reported since start: the armed state is unknown, not unset.
        assert panel.alarm_state is None
        # Without IP-check heartbeats, the first report makes it available.
        state.update_from_event(_parse_new_event(b"ti10:28/BA1011"))
        assert panel.available
        assert panel.alarm_state is AlarmControlPanelState.TRIGGERED
        state.update_from_event(_parse_new_event(b"CLA"))
        assert panel.alarm_state is AlarmControlPanelState.TRIGGERED  # zone still in alarm
        # An unset cancels the alarm: SIA3 sends no restore for it.
        state.update_from_event(_parse_new_event(b"OPA"))
        assert panel.alarm_state is AlarmControlPanelState.DISARMED
        state.update_from_event(_parse_new_event(b"CLA"))
        assert panel.alarm_state is AlarmControlPanelState.ARMED_AWAY
        # Once heartbeats are monitored they decide.
        state.panel.sia_online, state.panel.online = False, False
        assert not panel.available
        state.panel.sia_online, state.panel.online = True, True
        assert panel.available
        with pytest.raises(HomeAssistantError, match="SIA Level 4"):
            await panel.async_alarm_arm_away()
        with pytest.raises(HomeAssistantError, match="Night setting"):
            await panel.async_alarm_arm_night()
        controlled = GalaxyAlarmPanel(entry, state, "A", sia4_runtime())
        assert controlled.supported_features == (
            AlarmControlPanelEntityFeature.ARM_AWAY | AlarmControlPanelEntityFeature.ARM_HOME
        )
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_last_event_records_the_parsed_event_block(tmp_path):
    from custom_components.honeywell_galaxy.sensor import GalaxyEventLogSensor
    from custom_components.honeywell_galaxy.sia_server import _parse_new_event

    hass = HomeAssistant(str(tmp_path))
    entry, state = make_entry(), GalaxyState()
    attach(entry, state, server=MagicMock())
    sensor = GalaxyEventLogSensor(entry, state)
    sensor.hass = hass
    try:
        assert "code" not in sensor.extra_state_attributes
        state.update_from_event(_parse_new_event(b"ti10:28/id007/ri1/CL"), "Mathias", "012345")
        attributes = sensor.extra_state_attributes
        assert sensor.native_value == "CL — Closing (Arm)"
        assert attributes["code"] == "CL"
        assert attributes["user"] == "007"
        assert attributes["group_id"] == "1"
        assert attributes["text"] == "Mathias"
        assert attributes["panel_time"] == "10:28"
        assert attributes["raw"] == "ti10:28/id007/ri1/CL"
        state.update_from_event(_parse_new_event(b"ti10:30/BA1011"), "Front door", "012345")
        attributes = sensor.extra_state_attributes
        assert attributes["zone"] == 1011 and attributes["zone_name"] == "Front door"
        assert attributes["user"] is None
        # The parsed fields are recorded; only the live snapshots are not.
        assert sensor._unrecorded_attributes == {"recent_events", "groups", "zones"}
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_traffic_log_option_applies_live_without_reloading(tmp_path):
    """Switching the traffic log keeps the SIA4 session; other changes reload."""
    from custom_components.honeywell_galaxy import _async_update_listener, traffic

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = MagicMock()
    hass.config_entries.async_reload = AsyncMock()
    entry = make_entry(options={"sia4_interval": 2})
    client, server = SimpleNamespace(log_traffic=False), SimpleNamespace(log_traffic=False)
    attach(entry, sia4=sia4_runtime(client=client), server=server)
    flow = GalaxySIAOptionsFlow(entry)
    flow.hass = hass
    try:
        form = await flow.async_step_troubleshooting()
        assert form["step_id"] == "troubleshooting"
        result = await flow.async_step_troubleshooting({"log_traffic": True})
        assert result["data"]["log_traffic"] is True
        object.__setattr__(entry, "options", MappingProxyType(dict(result["data"])))
        await _async_update_listener(hass, entry)
        hass.config_entries.async_reload.assert_not_called()
        assert client.log_traffic and server.log_traffic
        assert traffic.LOGGER.level == logging.DEBUG
        # Off again: still no reload, and the logger is reset.
        object.__setattr__(
            entry, "options", MappingProxyType({**result["data"], "log_traffic": False})
        )
        await _async_update_listener(hass, entry)
        hass.config_entries.async_reload.assert_not_called()
        assert not client.log_traffic and not server.log_traffic
        assert traffic.LOGGER.level == logging.NOTSET
        # Any other change still reloads the entry.
        object.__setattr__(
            entry,
            "options",
            MappingProxyType({**result["data"], "log_traffic": False, "sia4_interval": 5}),
        )
        await _async_update_listener(hass, entry)
        hass.config_entries.async_reload.assert_awaited_once()
    finally:
        traffic.set_enabled(entry.entry_id, False)
        await hass.async_stop()
