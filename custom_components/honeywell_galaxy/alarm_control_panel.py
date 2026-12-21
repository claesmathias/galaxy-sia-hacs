"""Alarm control panel platform for Honeywell Galaxy — one entity per group.

With SIA4 the state follows the panel's group state (SA92) and group alarm
(SA91): *Triggered* only while the group is in alarm. A group whose alarm is
over but that still needs a reset shows its real armed state, with
``reset_required`` set; the group's Reset button and Repairs issue go with it.

With SIA3 only, the state follows set and unset reports and is unknown until
the first one; any zone in alarm shows *Triggered* until its restore, an unset
or a system reset. Without IP-check heartbeats the entity is available once a
report has arrived.
"""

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
from .errors import galaxy_error, sia4_command
from .sia4 import GROUP_ALARM_ACTIVE, GROUP_ALARM_RESET_REQUIRED
from .sia_server import GalaxyState

_LOGGER = logging.getLogger(__name__)

# Entities are push-updated from the shared state, and panel commands already
# queue on the session locks, so Home Assistant need not limit them.
PARALLEL_UPDATES = 0

_DEFAULT_GROUP = "A"

# SA91 and SA92 digits, as attribute values.
_ALARM_NAMES = {0: "normal", 1: "alarm", 2: "reset_required"}
_READY_NAMES = {0: "not_ready", 1: "set", 2: "part_set", 3: "ready", 4: "time_locked"}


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
        # SIA4 has no night-set command; without SIA4 nothing can be sent.
        # Forced set ("arm custom bypass": set and omit the open zones) needs the
        # extra SIA4 commands option.
        features = AlarmControlPanelEntityFeature(0)
        if sia4 is not None:
            features = (
                AlarmControlPanelEntityFeature.ARM_AWAY | AlarmControlPanelEntityFeature.ARM_HOME
            )
            if getattr(sia4, "extra_commands", False):
                features |= AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS
        self._attr_supported_features = features
        self._group = group_id
        self._attr_unique_id = f"{entry.entry_id}_alarm_{group_id}"
        self._attr_translation_key = "group"
        self._attr_translation_placeholders = {"group": group_id}

    @property
    def available(self):
        if self._sia4 is not None:
            return self._sia4.available and self._group in self._state.groups
        panel = self._state.panel
        if panel.sia_online is not None:
            # Heartbeats are monitored: they decide.
            return panel.online
        # No heartbeats (IP-check is optional): available once a report arrived.
        return self._state.event_total > 0

    @property
    def alarm_state(self):
        gs = self._state.groups.get(self._group)
        if self._sia4 is not None:
            if gs is None:
                return AlarmControlPanelState.DISARMED
            if getattr(gs, "sia4_alarm", 0) == GROUP_ALARM_ACTIVE:
                return AlarmControlPanelState.TRIGGERED
        elif any(z.alarm for z in self._state.zones.values()):
            return AlarmControlPanelState.TRIGGERED
        if gs is None or not gs.state_known:
            # Never reported since Home Assistant started: unknown, never a
            # guessed "Disarmed".
            return None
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
        attributes = {
            "entry_id": self._entry.entry_id,
            "group": self._group,
            "part_set": gs.part_set,
            "last_event": gs.last_event,
            "last_event_desc": gs.last_event_desc,
            "last_user": gs.last_user,
            "last_seen": gs.last_seen,
        }
        if self._sia4 is not None:
            attributes.update(
                {
                    "alarm_state": _ALARM_NAMES.get(gs.sia4_alarm),
                    "ready_state": _READY_NAMES.get(gs.sia4_state),
                    "reset_required": gs.sia4_alarm == GROUP_ALARM_RESET_REQUIRED,
                }
            )
        return attributes

    async def async_alarm_arm_away(self, code=None):
        await self._send("away")

    async def async_alarm_arm_home(self, code=None):
        await self._send("home")

    async def async_alarm_arm_custom_bypass(self, code=None):
        await self._send("force")

    async def async_alarm_arm_night(self, code=None):
        _LOGGER.debug("Group %s: night set refused; no SIA4 command", self._group)
        raise galaxy_error("night_set_sia4")

    async def async_alarm_disarm(self, code=None):
        await self._send("disarm")

    async def _send(self, mode):
        """Set, unset or force set over SIA4."""
        if self._sia4 is None:
            raise galaxy_error("control_needs_sia4")
        _LOGGER.debug("Group %s: %s requested over SIA4", self._group, mode)
        await sia4_command(self._sia4.set_alarm(self._group, mode), mode)
