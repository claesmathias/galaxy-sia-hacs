"""Button platform for Galaxy SIA: a Reset button per group (SIA4 only).

The button sends the SIA4 group reset (``SA<g>*3``). It is available only
while the panel reports the group as *reset required* (SA91 digit 2), the
only state in which the panel accepts a reset. The panel can still refuse:
when Engineer Access 48.2 is *Limited SIA access*, or while a tamper is not
restored.
"""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .data import GalaxyConfigEntry
from .entity import GalaxyEntity
from .errors import sia4_command
from .sia4 import GROUP_ALARM_RESET_REQUIRED
from .sia_server import GalaxyState

# Entities are push-updated from the shared state, and panel commands already
# queue on the session locks, so Home Assistant need not limit them.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GalaxyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    state: GalaxyState = entry.runtime_data.state
    sia4 = entry.runtime_data.sia4
    if sia4 is None:
        return
    buttons: dict[str, GalaxyGroupResetButton] = {}

    @callback
    def _update() -> None:
        new = [
            GalaxyGroupResetButton(entry, state, gid, sia4)
            for gid in state.groups
            if gid not in buttons
        ]
        for button in new:
            buttons[button.galaxy_group] = button
        if new:
            async_add_entities(new)

    entry.async_on_unload(state.register_listener(_update))
    _update()


class GalaxyGroupResetButton(GalaxyEntity, ButtonEntity):
    """Reset one group after an alarm or tamper."""

    _attr_translation_key = "group_reset"

    def __init__(self, entry, state, group: str, sia4) -> None:
        super().__init__(entry, state)
        self.galaxy_group = group
        self._sia4 = sia4
        self._attr_unique_id = f"{entry.entry_id}_reset_{group}"
        self._attr_translation_placeholders = {"group": group}

    @property
    def available(self) -> bool:
        gs = self._state.groups.get(self.galaxy_group)
        return bool(
            self._sia4.available and gs is not None and gs.sia4_alarm == GROUP_ALARM_RESET_REQUIRED
        )

    async def async_press(self) -> None:
        await sia4_command(self._sia4.set_alarm(self.galaxy_group, "reset"), "reset")
