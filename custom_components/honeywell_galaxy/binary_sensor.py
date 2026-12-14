"""Binary sensor platform for Honeywell Galaxy.

Per zone, on the zone's own device: state (open/closed, with SIA4; named after
the zone), alarm, tamper, omitted, trouble. Tamper, omitted and trouble are
diagnostics; trouble starts disabled.
Per output, on the Outputs device: on/off where the SIA4 output poll covers
its address.
Panel-level, on the panel device: AC power, battery, connectivity (online),
and with SIA4 a "Reset required" problem sensor per group (SA91 digit 2).
With SIA4, zone tamper (ZS301) and fault (ZS701) are polled live where the
panel supports it; tamper otherwise follows the SIA3 tamper reports. Trouble is
on for an SIA3 trouble report (resistance, fault or PSU fault zone) or a live
SIA4 fault.
Zones and outputs come from what the panel reports, with default labels, plus
any the user configures (config subentries), whose label, function, module and
polarity override the defaults.

Each zone and panel sensor is described by an entity description: its
translation key (names are in strings.json), device class, category and how
its value is read from the shared state.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_FUNCTION,
    CONF_MODULE,
    CONF_POLARITY,
    output_bitmap_address,
)
from .data import GalaxyConfigEntry
from .entity import (
    GalaxyEntity,
    PointEntities,
    async_remove_zone_device,
    async_sync_zone_device_names,
    outputs_device_info,
    zone_device_info,
)
from .sia4 import GROUP_ALARM_RESET_REQUIRED
from .sia_server import PanelInfo, ZoneState

_LOGGER = logging.getLogger(__name__)

# Entities are push-updated from the shared state, and panel commands already
# queue on the session locks, so Home Assistant need not limit them.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class GalaxyZoneDescription(BinarySensorEntityDescription):
    """One aspect of a zone."""

    value_fn: Callable[[ZoneState], bool]


# The state sensor is the zone's main entity: it takes the device (zone) name
# and its device class follows the zone function.
ZONE_DESCRIPTIONS = {
    description.key: description
    for description in (
        GalaxyZoneDescription(key="state", name=None, value_fn=lambda zone: zone.open),
        GalaxyZoneDescription(
            key="alarm",
            translation_key="zone_alarm",
            device_class=BinarySensorDeviceClass.MOTION,
            value_fn=lambda zone: zone.alarm,
        ),
        GalaxyZoneDescription(
            key="tamper",
            translation_key="zone_tamper",
            device_class=BinarySensorDeviceClass.TAMPER,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda zone: zone.tamper,
        ),
        # Enabled by default: omitting over SIA4 is optional (extra commands),
        # so this is the clearest place to see a zone's omitted state.
        GalaxyZoneDescription(
            key="omit",
            translation_key="zone_omitted",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda zone: zone.omitted,
        ),
        GalaxyZoneDescription(
            key="trouble",
            translation_key="zone_trouble",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            value_fn=lambda zone: zone.trouble or zone.fault,
        ),
    )
}


@dataclass(frozen=True, kw_only=True)
class GalaxyPanelDescription(BinarySensorEntityDescription):
    """A panel-level binary sensor."""

    value_fn: Callable[[PanelInfo], bool | None]


PANEL_DESCRIPTIONS = {
    description.key: description
    for description in (
        GalaxyPanelDescription(
            key="ac_power",
            translation_key="ac_power",
            device_class=BinarySensorDeviceClass.POWER,
            value_fn=lambda panel: panel.ac_ok,
        ),
        GalaxyPanelDescription(
            key="battery",
            translation_key="battery",
            device_class=BinarySensorDeviceClass.BATTERY,
            entity_category=EntityCategory.DIAGNOSTIC,
            # The battery device class is on when the battery is low.
            value_fn=lambda panel: None if panel.battery_ok is None else not panel.battery_ok,
        ),
        GalaxyPanelDescription(
            key="online",
            translation_key="connectivity",
            device_class=BinarySensorDeviceClass.CONNECTIVITY,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda panel: panel.reachable,
        ),
        GalaxyPanelDescription(
            key="sia_online",
            translation_key="sia_connectivity",
            device_class=BinarySensorDeviceClass.CONNECTIVITY,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda panel: panel.sia_online,
        ),
        GalaxyPanelDescription(
            key="sia4_online",
            translation_key="sia4_connectivity",
            device_class=BinarySensorDeviceClass.CONNECTIVITY,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda panel: bool(panel.sia4_online),
        ),
    )
}

# Device class of a zone's state sensor, from its Galaxy zone function.
_FUNCTION_CLASS = {
    "fire": BinarySensorDeviceClass.SMOKE,
    "tamper": BinarySensorDeviceClass.TAMPER,
    "bell tamper": BinarySensorDeviceClass.TAMPER,
    "entry": BinarySensorDeviceClass.DOOR,
    "exit": BinarySensorDeviceClass.DOOR,
    "final": BinarySensorDeviceClass.DOOR,
    "secure final": BinarySensorDeviceClass.DOOR,
    "part final": BinarySensorDeviceClass.DOOR,
    "part entry": BinarySensorDeviceClass.DOOR,
    "intruder": BinarySensorDeviceClass.MOTION,
    "24 hours": BinarySensorDeviceClass.MOTION,
    "vibration": BinarySensorDeviceClass.VIBRATION,
}

_OUTPUT_ICON = {
    "bells": "mdi:alarm-bell",
    "strobe": "mdi:alarm-light",
    "fire": "mdi:fire",
    "pa": "mdi:alert-octagon",
    "intruder": "mdi:shield-alert",
    "set": "mdi:shield-lock",
    "part set": "mdi:shield-half-full",
    "zone omit": "mdi:debug-step-over",
    "e/e horn": "mdi:bullhorn",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GalaxyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = entry.runtime_data
    state, sia4 = data.state, data.sia4
    # Entities per zone/output address: configured ones plus any the panel
    # reports. Configuration only changes labels and details, so deleting a
    # configured item falls back to the default label rather than removing it.
    zones = PointEntities(hass, "zone", async_add_entities)
    outputs = PointEntities(hass, "output", async_add_entities)
    # SIA4 reports live zone open state; without it there is no state sensor.
    zone_keys = [key for key in ZONE_DESCRIPTIONS if sia4 or key != "state"]

    @callback
    def _sync_entities() -> None:
        removed = zones.sync(
            state.zone_addresses(),
            lambda zone: [GalaxyZoneSensor(entry, state, zone, key) for key in zone_keys],
        )
        for zone in removed:
            async_remove_zone_device(hass, entry, zone)
        outputs.sync(
            state.output_addresses(),
            lambda address: [GalaxyOutputBinary(entry, state, address, sia4)],
        )
        async_sync_zone_device_names(hass, entry, state)

    panel_keys = ["ac_power", "battery", "online"]
    if data.server:
        panel_keys.append("sia_online")
    if sia4:
        panel_keys.append("sia4_online")
    async_add_entities([GalaxyPanelBinary(entry, state, key) for key in panel_keys])
    reset_sensors: dict[str, GalaxyGroupResetRequired] = {}

    @callback
    def _sync_groups() -> None:
        if not sia4:
            return
        new = [
            GalaxyGroupResetRequired(entry, state, gid, sia4)
            for gid in state.groups
            if gid not in reset_sensors
        ]
        for sensor in new:
            reset_sensors[sensor.galaxy_group] = sensor
        if new:
            async_add_entities(new)

    entry.async_on_unload(state.register_listener(_sync_entities))
    entry.async_on_unload(state.register_listener(_sync_groups))
    _sync_entities()
    _sync_groups()


class GalaxyZoneSensor(GalaxyEntity, BinarySensorEntity):
    """One aspect of a zone; "state" is its live open/closed state."""

    entity_description: GalaxyZoneDescription

    def __init__(self, entry, state, zone: int, kind: str) -> None:
        super().__init__(entry, state)
        self._zone = zone
        self.entity_description = ZONE_DESCRIPTIONS[kind]
        self._attr_unique_id = f"{entry.entry_id}_zone_{zone}_{kind}"
        self._attr_device_info = zone_device_info(entry, state, zone)

    @property
    def _config(self):
        return self._state.zone_config.get(self._zone, {})

    @property
    def device_class(self) -> BinarySensorDeviceClass | None:
        if self.entity_description.key == "state":
            function = str(self._config.get(CONF_FUNCTION, "")).lower()
            return _FUNCTION_CLASS.get(function, BinarySensorDeviceClass.MOTION)
        return self.entity_description.device_class

    @property
    def icon(self) -> str | None:
        # Motion zones keep one icon whether open or closed.
        if (
            self.entity_description.key == "state"
            and self.device_class == BinarySensorDeviceClass.MOTION
        ):
            return "mdi:motion-sensor"
        return None

    @property
    def is_on(self) -> bool:
        zone = self._state.zones.get(self._zone)
        return bool(zone and self.entity_description.value_fn(zone))

    @property
    def extra_state_attributes(self):
        zs = self._state.zones.get(self._zone)
        attributes = {
            "zone_number": self._zone,
            "function": self._config.get(CONF_FUNCTION),
            "module": self._config.get(CONF_MODULE),
        }
        if zs:
            attributes.update(
                {
                    "panel_name": zs.name,
                    "last_event": zs.last_event,
                    "last_event_desc": zs.last_event_desc,
                    "last_seen": zs.last_seen,
                }
            )
        return attributes


class GalaxyOutputBinary(GalaxyEntity, BinarySensorEntity):
    """A configured or reported output. On/off comes from the SIA4 OR1000
    output poll, which only covers RIO addresses 1001–1028; other outputs show
    as unavailable but keep their configured details. Unconfigured outputs use
    the default label "Output <address>"."""

    def __init__(self, entry, state, address, sia4):
        super().__init__(entry, state)
        self._address = address
        self._bit = output_bitmap_address(address)
        self._sia4 = sia4
        self._attr_unique_id = f"{entry.entry_id}_configured_output_{address}"
        self._attr_device_info = outputs_device_info(entry, state)

    @property
    def _config(self):
        return self._state.output_config.get(self._address, {})

    @property
    def name(self):
        return self._state.name_for_output(self._address) or f"Output {self._address}"

    @property
    def icon(self):
        return _OUTPUT_ICON.get(
            str(self._config.get(CONF_FUNCTION, "")).lower(), "mdi:electric-switch"
        )

    @property
    def available(self):
        return bool(self._sia4 and self._sia4.available and self._bit is not None)

    @property
    def is_on(self):
        if self._bit is None:
            return None
        return bool(self._state.sia4_outputs.get(self._bit))

    @property
    def extra_state_attributes(self):
        return {
            "address": self._address,
            "function": self._config.get(CONF_FUNCTION),
            "module": self._config.get(CONF_MODULE),
            "polarity": self._config.get(CONF_POLARITY),
            "state_polled": self._bit is not None,
        }


class GalaxyPanelBinary(GalaxyEntity, BinarySensorEntity):
    """Panel-level AC power, battery and per-connection connectivity."""

    entity_description: GalaxyPanelDescription

    def __init__(self, entry, state, kind: str) -> None:
        super().__init__(entry, state)
        self.entity_description = PANEL_DESCRIPTIONS[kind]
        self._attr_unique_id = f"{entry.entry_id}_panel_{kind}"

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self._state.panel)


class GalaxyGroupResetRequired(GalaxyEntity, BinarySensorEntity):
    """On while the panel reports the group as reset required (SA91 = 2)."""

    _attr_translation_key = "group_reset_required"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, entry, state, group: str, sia4) -> None:
        super().__init__(entry, state)
        self.galaxy_group = group
        self._sia4 = sia4
        self._attr_unique_id = f"{entry.entry_id}_reset_required_{group}"
        self._attr_translation_placeholders = {"group": group}

    @property
    def available(self) -> bool:
        return bool(self._sia4.available and self.galaxy_group in self._state.groups)

    @property
    def is_on(self) -> bool:
        gs = self._state.groups.get(self.galaxy_group)
        return bool(gs and gs.sia4_alarm == GROUP_ALARM_RESET_REQUIRED)
