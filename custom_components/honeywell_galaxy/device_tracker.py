"""Device tracker platform for Galaxy SIA."""

from __future__ import annotations

import logging

from homeassistant.components.device_tracker import BaseScannerEntity, SourceType
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .data import GalaxyConfigEntry
from .entity import GalaxyEntity

_LOGGER = logging.getLogger(__name__)

# Entities are push-updated from the shared state, and panel commands already
# queue on the session locks, so Home Assistant need not limit them.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GalaxyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    state = entry.runtime_data.state
    async_add_entities([GalaxyPanelTracker(entry, state)])


class GalaxyPanelTracker(GalaxyEntity, BaseScannerEntity):
    """Panel presence on the network: home while a connection reaches the panel.

    A scanner entity, so ``is_connected`` drives the home / not home state.
    """

    _attr_translation_key = "panel"

    def __init__(self, entry, state):
        super().__init__(entry, state)
        self._attr_unique_id = f"{entry.entry_id}_panel_tracker"

    @property
    def source_type(self):
        return SourceType.ROUTER

    @property
    def is_connected(self):
        return self._state.panel.reachable

    @property
    def extra_state_attributes(self):
        p = self._state.panel
        return {
            "account": p.account,
            "hardware_id": p.hardware_id,
            "panel_time": p.panel_time,
            "time_drift_s": p.time_drift_s,
            "heartbeat_interval_s": p.heartbeat_interval_s,
            "last_heartbeat": p.last_heartbeat,
            "ac_ok": p.ac_ok,
            "battery_ok": p.battery_ok,
        }
