"""Alarm control panel platform for Honeywell Galaxy — one entity per group."""

from __future__ import annotations

import logging

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .data import GalaxyConfigEntry
from .entity import GalaxyEntity
from .errors import galaxy_error
from .sia_server import GalaxyState

_LOGGER = logging.getLogger(__name__)

# Entities are push-updated from the shared state, and panel commands already
# queue on the session locks, so Home Assistant need not limit them.
PARALLEL_UPDATES = 0

_DEFAULT_GROUP = "A"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GalaxyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    state: GalaxyState = entry.runtime_data.state
    sia4 = entry.runtime_data.sia4
    entities: dict[str, GalaxyAlarmPanel] = {}

    @callback
    def _update() -> None:
        new = []
        for gid in state.groups:
            if gid not in entities:
                ent = GalaxyAlarmPanel(entry, state, gid, sia4)
                entities[gid] = ent
                new.append(ent)
        if new:
            async_add_entities(new)

    if not sia4:
        # Receiver only: SIA3 reports name groups as they happen.
        default = GalaxyAlarmPanel(entry, state, _DEFAULT_GROUP)
        entities[_DEFAULT_GROUP] = default
        async_add_entities([default])
    entry.async_on_unload(state.register_listener(_update))
    _update()


class GalaxyAlarmPanel(GalaxyEntity, AlarmControlPanelEntity):
    """One panel group: its armed state, and full/part set and unset over SIA4.

    Without SIA4 the state comes from SIA3 reports and the entity is read-only.
    """

    _attr_code_arm_required = False

    def __init__(self, entry, state, group_id, sia4=None):
        super().__init__(entry, state)
        self._sia4 = sia4
        # SIA4 has no confirmed night-set command; without SIA4 nothing can be sent.
        self._attr_supported_features = (
            AlarmControlPanelEntityFeature.ARM_AWAY | AlarmControlPanelEntityFeature.ARM_HOME
            if sia4 is not None
            else AlarmControlPanelEntityFeature(0)
        )
        self._group = group_id
        self._attr_unique_id = f"{entry.entry_id}_alarm_{group_id}"
        self._attr_translation_key = "group"
        self._attr_translation_placeholders = {"group": group_id}

    @property
    def available(self):
        if self._sia4 is not None:
            return self._sia4.available and self._group in self._state.groups
        return self._state.panel.online

    @property
    def alarm_state(self):
        gs = self._state.groups.get(self._group)
        if self._sia4 is not None:
            if gs is None:
                return AlarmControlPanelState.DISARMED
            if getattr(gs, "sia4_alarm", 0):
                return AlarmControlPanelState.TRIGGERED
        elif any(z.alarm for z in self._state.zones.values()):
            return AlarmControlPanelState.TRIGGERED
        if gs is None:
            return AlarmControlPanelState.DISARMED
        if gs.armed:
            return (
                AlarmControlPanelState.ARMED_HOME
                if gs.part_set
                else AlarmControlPanelState.ARMED_AWAY
            )
        return AlarmControlPanelState.DISARMED

    @property
    def extra_state_attributes(self):
        gs = self._state.groups.get(self._group)
        if not gs:
            return {"group": self._group, "entry_id": self._entry.entry_id}
        return {
            "entry_id": self._entry.entry_id,
            "group": self._group,
            "part_set": gs.part_set,
            "last_event": gs.last_event,
            "last_event_desc": gs.last_event_desc,
            "last_user": gs.last_user,
            "last_seen": gs.last_seen,
        }

    async def async_alarm_arm_away(self, code=None):
        await self._send("away")

    async def async_alarm_arm_home(self, code=None):
        await self._send("home")

    async def async_alarm_arm_night(self, code=None):
        _LOGGER.debug("Group %s: night set refused; no confirmed SIA4 command", self._group)
        raise galaxy_error("night_set_sia4")

    async def async_alarm_disarm(self, code=None):
        await self._send("disarm")

    async def _sia4_set(self, mode):
        from .sia4 import SIA4Error

        _LOGGER.debug("Group %s: %s requested over SIA4", self._group, mode)
        try:
            await self._sia4.set_alarm(self._group, mode)
        except (SIA4Error, OSError, ValueError) as exc:
            _LOGGER.debug("Group %s: SIA4 %s failed (%s)", self._group, mode, type(exc).__name__)
            raise galaxy_error("sia4_command_unconfirmed") from exc

    async def _send(self, mode):
        """Arm or unset over SIA4."""
        if self._sia4 is None:
            raise galaxy_error("control_needs_sia4")
        await self._sia4_set(mode)
