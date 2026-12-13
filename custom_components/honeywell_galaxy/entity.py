"""Shared base for the integration's entities.

Each config entry has one panel device (the hub), registered during setup,
with sub-devices linked to it through ``via_device_id``:

* one device per zone, holding that zone's state, alarm, tamper, trouble and
  omit entities, so each zone can be placed in its own area;
* one "Outputs" device holding every output entity.

Panel-wide entities (groups, connectivity, diagnostics) stay on the panel
device.

Every entity is push-updated: the shared :class:`.sia_server.GalaxyState` calls
its listeners whenever the SIA4 poller or the SIA3 receiver changes something, and each entity simply rewrites its state. Nothing polls.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Hashable, Iterable

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo, Entity

from .const import DOMAIN, MANUFACTURER, MODEL, device_identifier

_LOGGER = logging.getLogger(__name__)
_ZONE_PREFIX = "_zone_"
_OUTPUTS_SUFFIX = "_outputs"


def galaxy_device_fields(entry) -> dict:
    """The panel device's registry fields, as keyword arguments.

    A plain dict, so it can be passed to ``async_get_or_create`` without
    reading a ``DeviceInfo`` as a mapping (deprecated since HA 2026.12).
    """
    return {
        "identifiers": {(DOMAIN, device_identifier(entry))},
        "name": "Honeywell Galaxy",
        "manufacturer": MANUFACTURER,
        "model": MODEL,
        "configuration_url": f"homeassistant://config/integrations/integration/{DOMAIN}",
    }


def galaxy_device_info(entry) -> DeviceInfo:
    """The panel device: the hub every sub-device is connected through."""
    return DeviceInfo(**galaxy_device_fields(entry))


def zone_device_identifier(entry, zone: int) -> tuple[str, str]:
    return (DOMAIN, f"{device_identifier(entry)}{_ZONE_PREFIX}{zone}")


def outputs_device_identifier(entry) -> tuple[str, str]:
    return (DOMAIN, f"{device_identifier(entry)}{_OUTPUTS_SUFFIX}")


def zone_device_name(state, zone: int) -> str:
    return state.name_for_zone(zone) or f"Zone {zone}"


def _connected_through_panel(state, **fields) -> DeviceInfo:
    # Passed to the constructor: setting a DeviceInfo key afterwards is
    # deprecated since HA 2026.12.
    if state.hub_device_id:
        fields["via_device_id"] = state.hub_device_id
    return DeviceInfo(**fields)


def zone_device_info(entry, state, zone: int) -> DeviceInfo:
    """A zone's own device, connected through the panel."""
    return _connected_through_panel(
        state,
        identifiers={zone_device_identifier(entry, zone)},
        name=zone_device_name(state, zone),
        manufacturer=MANUFACTURER,
        model="Zone",
    )


def outputs_device_info(entry, state) -> DeviceInfo:
    """The device grouping all of the panel's outputs."""
    return _connected_through_panel(
        state,
        identifiers={outputs_device_identifier(entry)},
        name="Outputs",
        manufacturer=MANUFACTURER,
        model="Outputs",
    )


def zone_from_device(entry, device: dr.DeviceEntry) -> int | None:
    """The zone number a device of this entry stands for, else None."""
    prefix = f"{device_identifier(entry)}{_ZONE_PREFIX}"
    for domain, identifier in device.identifiers:
        if domain == DOMAIN and identifier.startswith(prefix):
            number = identifier[len(prefix) :]
            if number.isdigit():
                return int(number)
    return None


def is_outputs_device(entry, device: dr.DeviceEntry) -> bool:
    return outputs_device_identifier(entry) in device.identifiers


@callback
def async_sync_zone_device_names(hass, entry, state) -> None:
    """Rename zone devices whose label changed (configured, typed or reported).

    Only the integration's own name is updated; a name the user set in Home
    Assistant (``name_by_user``) takes precedence and is left alone.
    """
    registry = dr.async_get(hass)
    for zone in state.zone_addresses():
        device = registry.async_get_device_by_identifier(
            zone_device_identifier(entry, zone), entry.entry_id
        )
        if device is None:
            continue
        name = zone_device_name(state, zone)
        if device.name != name:
            registry.async_update_device(device.id, name=name)


@callback
def async_remove_zone_device(hass, entry, zone: int) -> None:
    """Remove a zone's device, and with it any entities still attached."""
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier(
        zone_device_identifier(entry, zone), entry.entry_id
    )
    if device is not None:
        registry.async_remove_device(device.id)


class PointEntities:
    """Entities created per zone or output address as it appears.

    Platforms call :meth:`sync` from a state listener with the addresses that
    exist now. New addresses get their entities; an address that disappears
    (a configured point that was deleted and never reported by the panel)
    has its entities removed from the entity registry.
    """

    def __init__(self, hass, kind: str, async_add_entities: Callable) -> None:
        self._hass = hass
        self._kind = kind
        self._add = async_add_entities
        self._entities: dict[Hashable, list[Entity]] = {}

    @callback
    def sync(
        self,
        addresses: Iterable[Hashable],
        create: Callable[[Hashable], list[Entity]],
        *,
        remove: bool = True,
    ) -> set[Hashable]:
        """Add entities for new addresses; return the addresses removed.

        With ``remove=False`` entities are only ever added.
        """
        wanted = set(addresses)
        for address in wanted - set(self._entities):
            self._entities[address] = create(address)
            _LOGGER.debug("Adding %s %s", self._kind, address)
            self._add(self._entities[address])
        removed = set(self._entities) - wanted if remove else set()
        if removed:
            registry = er.async_get(self._hass)
            for address in removed:
                _LOGGER.debug(
                    "Removing %s %s: no longer configured or reported", self._kind, address
                )
                for entity in self._entities.pop(address):
                    if entity.entity_id and registry.async_get(entity.entity_id):
                        registry.async_remove(entity.entity_id)
        return removed


class GalaxyEntity(Entity):
    """An entity that renders part of an entry's ``GalaxyState``.

    List it before the platform class (``class X(GalaxyEntity, SensorEntity)``)
    so these defaults take precedence. It belongs to the panel device unless a
    subclass sets another ``_attr_device_info`` after calling ``__init__``.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry, state) -> None:
        self._entry = entry
        self._state = state
        self._attr_device_info = galaxy_device_info(entry)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._state.register_listener(self._handle_state_update))

    @callback
    def _handle_state_update(self) -> None:
        self.async_write_ha_state()
