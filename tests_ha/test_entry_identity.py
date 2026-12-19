"""A panel entry keeps its device and entity ids, and asks for a connection."""

import importlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import HomeAssistant
from test_integration import (
    attach,
    load_entity_registry,
    load_registries,
    make_entry,
    sia4_runtime,
)

from custom_components.honeywell_galaxy import async_setup_entry, async_unload_entry
from custom_components.honeywell_galaxy.const import (
    CONF_PANEL_IP,
    CONF_SIA_ENABLED,
    DOMAIN,
    device_identifier,
)
from custom_components.honeywell_galaxy.sia_server import GalaxyState, GroupState

# Changing any of these orphans the entity and its history (E = entry id).
STABLE_UNIQUE_IDS = {
    "E_activity",
    "E_alarm_A",
    "E_configured_output_1002",
    "E_event_count",
    "E_event_log",
    "E_last_alarm",
    "E_last_arming",
    "E_last_heartbeat",
    "E_panel_ac_power",
    "E_panel_battery",
    "E_panel_online",
    "E_panel_sia4_online",
    "E_panel_time",
    "E_panel_tracker",
    "E_panel_version",
    "E_reset_required_A",
    "E_time_drift",
    "E_zone_1001_alarm",
    "E_zone_1001_omit",
    "E_zone_1001_omit_switch",
    "E_zone_1001_state",
    "E_zone_1001_tamper",
    "E_zone_1001_trouble",
}


def hass_with(tmp_path, entry):
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    hass.config_entries._entries[entry.entry_id] = entry
    return hass


@pytest.mark.asyncio
async def test_entities_keep_their_unique_ids(tmp_path):
    from homeassistant.helpers import device_registry as dr

    hass = HomeAssistant(str(tmp_path))
    entry = make_entry()
    state = GalaxyState()
    state.groups["A"] = GroupState("A")
    state.hub_device_id = "hub-device"
    state.zone_config = {1001: {"address": 1001, "label": "Door", "subentry_id": "z"}}
    state.output_config = {
        "1002": {"address": "1002", "label": "Strobe", "polarity": "POS", "subentry_id": "o"}
    }
    attach(entry, state, sia4=sia4_runtime())
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    await load_entity_registry(hass)
    entities = []
    for platform in ("alarm_control_panel", "binary_sensor", "sensor", "switch", "device_tracker"):
        module = importlib.import_module(f"custom_components.honeywell_galaxy.{platform}")
        await module.async_setup_entry(hass, entry, lambda new, **_: entities.extend(new))
    assert {
        entity.unique_id.replace(entry.entry_id, "E") for entity in entities
    } == STABLE_UNIQUE_IDS
    await hass.async_stop()


def test_device_identifier():
    new = make_entry(data={CONF_PANEL_IP: "panel.test"})
    assert device_identifier(new) == new.entry_id
    by_account = make_entry(data={CONF_PANEL_IP: "panel.test", "account": "123456"})
    assert device_identifier(by_account) == "123456"
    sia = make_entry(data={CONF_PANEL_IP: "panel.test", "transport": "sia", "account": "1"})
    assert device_identifier(sia) == "1"
    other = make_entry(data={CONF_PANEL_IP: "panel.test", "transport": "other", "account": "1"})
    assert device_identifier(other) == other.entry_id


@pytest.mark.asyncio
async def test_entry_without_connection_loads_and_asks_for_one(tmp_path):
    from homeassistant.helpers import issue_registry as ir

    entry = make_entry(data={CONF_PANEL_IP: "panel.test", CONF_SIA_ENABLED: False})
    hass = hass_with(tmp_path, entry)
    await load_registries(hass)
    issue_id = f"no_connection_{entry.entry_id}"
    try:
        with (
            patch("custom_components.honeywell_galaxy._start_sia4") as start_sia4,
            patch("custom_components.honeywell_galaxy.GalaxySIAServer") as server,
            patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
            patch.object(
                hass.config_entries, "async_unload_platforms", new=AsyncMock(return_value=True)
            ),
        ):
            assert await async_setup_entry(hass, entry)
            start_sia4.assert_not_called()
            server.assert_not_called()
            issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
            assert issue is not None and issue.translation_key == "no_connection"
            assert await async_unload_entry(hass, entry)
            assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    finally:
        await hass.async_stop()
