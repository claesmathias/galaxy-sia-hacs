"""Switch platform for Galaxy SIA.

Per-zone Omit switches, on each zone's device. They show the omitted state
from SIA4 (ZS501) and SIA reports. With the extra SIA4 commands option on,
switching sends ``SB<zone>*1`` (omit) or ``*0`` (restore); otherwise omitting
is done on the keypad. The panel only omits zones whose Omit attribute is set.
"""

from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .data import GalaxyConfigEntry
from .entity import GalaxyEntity, PointEntities, zone_device_info
from .errors import galaxy_error, sia4_command
from .sia_server import GalaxyState

_LOGGER = logging.getLogger(__name__)

# Entities are push-updated from the shared state, and panel commands already
# queue on the session locks, so Home Assistant need not limit them.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GalaxyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    state: GalaxyState = entry.runtime_data.state
    omit_switches = PointEntities(hass, "zone omit switch", async_add_entities)

    @callback
    def _update() -> None:
        # Configured zones plus zones the panel reported.
        omit_switches.sync(
            state.zone_addresses(), lambda zone: [GalaxyZoneOmitSwitch(entry, state, zone)]
        )

    entry.async_on_unload(state.register_listener(_update))
    _update()


class GalaxyZoneOmitSwitch(GalaxyEntity, SwitchEntity):
    """A zone's omitted (bypassed) state. On = omitted."""

    _attr_translation_key = "zone_omit"
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: ConfigEntry, state: GalaxyState, zone_number: int) -> None:
        super().__init__(entry, state)
        self._zone = zone_number
        self._attr_unique_id = f"{entry.entry_id}_zone_{zone_number}_omit_switch"
        self._attr_device_info = zone_device_info(entry, state, zone_number)

    @property
    def available(self):
        return self._state.panel.reachable

    @property
    def is_on(self) -> bool:
        zs = self._state.zones.get(self._zone)
        return bool(zs and zs.omitted)

    async def async_turn_on(self, **kwargs) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._set(False)

    async def _set(self, omit: bool) -> None:
        sia4 = self._entry.runtime_data.sia4
        if sia4 is None or not getattr(sia4, "extra_commands", False):
            raise galaxy_error("omit_use_keypad")
        await sia4_command(sia4.set_zone_omit(self._zone, omit), "zone omit")
