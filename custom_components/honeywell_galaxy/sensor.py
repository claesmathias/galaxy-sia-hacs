"""Sensor platform for Honeywell Galaxy.

Creates:
  * Last-event sensor (state = latest SIA3 event, attrs = its parsed event
    block, recorded so history is the activity log, plus a live snapshot).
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
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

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
            **self._last_event_fields(),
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

    def _last_event_fields(self) -> dict:
        """The latest event block, parsed. Recorded, so history keeps each one."""
        if not self._state.event_log:
            return {}
        last = self._state.event_log[-1]
        zone = last.get("zone")
        return {
            "event_time": last.get("time"),
            "code": last.get("code"),
            "description": last.get("desc"),
            "zone": zone,
            "zone_name": (self._state.name_for_zone(zone) or None) if zone is not None else None,
            # Not "group": Home Assistant 2026.12 gave entities a group of its own.
            "group_id": last.get("group"),
            "user": last.get("user"),
            "text": last.get("ascii") or None,
            "panel_time": last.get("panel_ti"),
            "panel_date": last.get("panel_date"),
            "peripheral": last.get("peripheral"),
            "value": last.get("value"),
            "raw": last.get("raw"),
        }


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
