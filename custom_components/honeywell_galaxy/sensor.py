"""Sensor platform for Honeywell Galaxy.

Creates:
  * Last-event sensor (state = latest SIA event, attrs = full snapshot).
  * Activity sensor: a log of the SIA3 events, parsed into code, zone, group,
    user and time; plus Last set/unset and Last alarm, the latest of each.
  * Panel time sensor (the panel's own clock as last reported).
  * Time-drift sensor (panel clock minus HA clock, in seconds).
  * Last-heartbeat sensor (timestamp device class).
  * Event-count diagnostic sensor.
  * Panel version (reported by SIA4).

Names and icons come from strings.json and icons.json by translation key.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .activity import ALARMS, ARMING_CODES, ENTRY_FIELDS, activity_entry, restored_entry
from .data import GalaxyConfigEntry
from .entity import GalaxyEntity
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
    sia4_runtime = entry.runtime_data.sia4
    async_add_entities(
        [
            GalaxyEventLogSensor(entry, state),
            GalaxyActivitySensor(entry, state),
            GalaxyLastArmingSensor(entry, state),
            GalaxyLastAlarmSensor(entry, state),
            GalaxyPanelVersionSensor(entry, state, sia4_runtime),
            GalaxyPanelTimeSensor(entry, state),
            GalaxyTimeDriftSensor(entry, state),
            GalaxyLastHeartbeatSensor(entry, state),
            GalaxyEventCountSensor(entry, state),
        ]
    )


class _GalaxyBaseSensor(GalaxyEntity, SensorEntity):
    """Common base for Galaxy sensors."""


class GalaxyEventLogSensor(_GalaxyBaseSensor):
    """State = latest SIA event; attributes carry the full live snapshot."""

    _attr_translation_key = "last_event"
    # Live snapshots for dashboards; kept out of the recorder database.
    _unrecorded_attributes = frozenset({"recent_events", "groups", "zones"})

    def __init__(self, entry: ConfigEntry, state: GalaxyState) -> None:
        super().__init__(entry, state)
        self._attr_unique_id = f"{entry.entry_id}_event_log"

    @property
    def native_value(self) -> str | None:
        if not self._state.event_log:
            return None
        last = self._state.event_log[-1]
        return f"{last['code']} — {last['desc']}"

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "account": self._state.panel.account,
            "event_count": len(self._state.event_log),
            "recent_events": self._state.event_log[-20:],
            "groups": {
                gid: {
                    "armed": g.armed,
                    "part_set": g.part_set,
                    "last_event": g.last_event,
                    "last_user": g.last_user,
                }
                for gid, g in self._state.groups.items()
            },
            "zones": {
                str(z.number): {
                    "name": z.name,
                    "alarm": z.alarm,
                    "tamper": z.tamper,
                    "omitted": z.omitted,
                    "trouble": z.trouble,
                    "last_event": z.last_event,
                }
                for z in self._state.zones.values()
            },
        }


class _GalaxyActivityBase(_GalaxyBaseSensor, RestoreEntity):
    """Keeps the SIA3 events it matches, parsed, across restarts.

    State = the latest entry's one-line message; its fields are attributes.
    Entries are built once, when their event arrives, and the last state is
    restored at startup, so the log survives a restart of Home Assistant.
    """

    # Codes this sensor keeps; None keeps every event.
    _codes: frozenset[str] | None = None
    _keep = 1

    def __init__(self, entry: ConfigEntry, state: GalaxyState, key: str) -> None:
        super().__init__(entry, state)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._entries: list[dict] = []
        self._seen = 0

    async def async_added_to_hass(self) -> None:
        last = await self.async_get_last_state()
        if last is not None:
            self._entries = self._restore(last.state, last.attributes)[-self._keep :]
        self._collect()
        await super().async_added_to_hass()

    def _restore(self, state, attributes) -> list[dict]:
        entry = restored_entry(state, attributes)
        return [entry] if entry else []

    def _collect(self) -> bool:
        """Add the events that arrived since the last call; True if any matched."""
        new = self._state.event_total - self._seen
        self._seen = self._state.event_total
        if new <= 0:
            return False
        added = False
        for event in self._state.event_log[-new:]:
            if self._codes is not None and event.get("code") not in self._codes:
                continue
            zone = event.get("zone")
            name = self._state.name_for_zone(zone) if zone is not None else ""
            self._entries.append(activity_entry(event, name))
            added = True
        del self._entries[: -self._keep]
        return added

    @callback
    def _handle_state_update(self) -> None:
        # The SIA4 poll notifies every second or two; write only on new events.
        if self._collect():
            self.async_write_ha_state()

    @property
    def native_value(self) -> str | None:
        return self._entries[-1]["message"] if self._entries else None

    @property
    def extra_state_attributes(self) -> dict:
        last = self._entries[-1] if self._entries else {}
        return {key: last.get(key) for key in ENTRY_FIELDS if key != "message"}


class GalaxyActivitySensor(_GalaxyActivityBase):
    """Every SIA3 event, newest first in the ``events`` attribute."""

    _attr_translation_key = "activity"
    _keep = 50
    # The list is for dashboards; history already records each entry once,
    # as the state and attributes of its own state change.
    _unrecorded_attributes = frozenset({"events"})

    def __init__(self, entry: ConfigEntry, state: GalaxyState) -> None:
        super().__init__(entry, state, "activity")

    def _restore(self, state, attributes) -> list[dict]:
        events = attributes.get("events") if attributes else None
        if isinstance(events, list):
            restored = (restored_entry(None, item) for item in reversed(events))
            return [entry for entry in restored if entry]
        return super()._restore(state, attributes)

    @property
    def extra_state_attributes(self) -> dict:
        return {
            **super().extra_state_attributes,
            "events": list(reversed(self._entries)),
        }


class GalaxyLastArmingSensor(_GalaxyActivityBase):
    """The latest set or unset the panel reported, with who did it."""

    _attr_translation_key = "last_arming"
    _codes = ARMING_CODES

    def __init__(self, entry: ConfigEntry, state: GalaxyState) -> None:
        super().__init__(entry, state, "last_arming")


class GalaxyLastAlarmSensor(_GalaxyActivityBase):
    """The latest alarm the panel reported, with its zone."""

    _attr_translation_key = "last_alarm"
    _codes = ALARMS

    def __init__(self, entry: ConfigEntry, state: GalaxyState) -> None:
        super().__init__(entry, state, "last_alarm")


class GalaxyPanelTimeSensor(_GalaxyBaseSensor):
    _attr_translation_key = "panel_time"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry, state):
        super().__init__(entry, state)
        self._attr_unique_id = f"{entry.entry_id}_panel_time"

    @property
    def native_value(self):
        epoch = self._state.panel.panel_time_epoch
        return datetime.fromtimestamp(epoch, tz=timezone.utc) if epoch else None


class GalaxyPanelVersionSensor(_GalaxyBaseSensor):
    """Model and firmware string reported by the SIA4 VN command."""

    _attr_translation_key = "panel_version"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry, state: GalaxyState, runtime) -> None:
        super().__init__(entry, state)
        self._runtime = runtime
        self._attr_unique_id = f"{entry.entry_id}_panel_version"

    @property
    def native_value(self) -> str | None:
        version = getattr(self._runtime, "version", "") if self._runtime else ""
        return version or None


class GalaxyTimeDriftSensor(_GalaxyBaseSensor):
    _attr_translation_key = "time_drift"
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry, state):
        super().__init__(entry, state)
        self._attr_unique_id = f"{entry.entry_id}_time_drift"

    @property
    def native_value(self):
        return self._state.panel.time_drift_s

    @property
    def extra_state_attributes(self):
        return {
            "panel_time": self._state.panel.panel_time,
        }


class GalaxyLastHeartbeatSensor(_GalaxyBaseSensor):
    _attr_translation_key = "last_heartbeat"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry, state):
        super().__init__(entry, state)
        self._attr_unique_id = f"{entry.entry_id}_last_heartbeat"

    @property
    def native_value(self):
        hb = self._state.panel.last_heartbeat
        if not hb:
            return None
        try:
            return datetime.strptime(hb, "%Y-%m-%d %H:%M:%S").astimezone()
        except ValueError:
            return None


class GalaxyEventCountSensor(_GalaxyBaseSensor):
    _attr_translation_key = "event_count"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry, state):
        super().__init__(entry, state)
        self._attr_unique_id = f"{entry.entry_id}_event_count"

    @property
    def native_value(self):
        # Events since setup; the log itself only keeps the last 200.
        return self._state.event_total
