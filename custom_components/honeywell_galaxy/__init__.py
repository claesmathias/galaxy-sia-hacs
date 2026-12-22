"""Honeywell Galaxy alarm panels in Home Assistant, over SIA.

One config entry per panel runs up to two independent connections:

============  =====  ===========  ===========================================
Connection    Port   Direction    Module / purpose
============  =====  ===========  ===========================================
SIA4 control  10005  HA → panel   :mod:`.sia4`, :mod:`.sia4_runtime`: live
                                  zone/group/output state, arming, clock sync
SIA3 events   10000  panel → HA   :mod:`.sia_server`, :mod:`.notifications`:
                                  passive reports and notifications
IP check      10001  panel → HA   :mod:`.sia_server`, :mod:`.watchdog`:
                                  heartbeat monitoring (a socket on HA's host)
============  =====  ===========  ===========================================

Both feed one :class:`.sia_server.GalaxyState`, which the entity platforms
read. A failure in one connection never stops the other: for example a
receiver port already in use only disables SIA3 reception and raises a
Repairs issue. A connection that stays down also raises a Repairs issue,
which clears itself on reconnect (see :mod:`.issues`).

Arming goes over SIA4. Night and forced setting, zone omission and installer
configuration have no confirmed SIA4 command; they are refused and done on
the panel keypad.

Credentials: the SIA4 PIN is stored in the config entry; it is never logged
or included in diagnostics.
"""

from __future__ import annotations

import logging

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError

from . import traffic
from .const import (
    CONF_EVENT_HEARTBEAT_ENABLED,
    CONF_EVENT_PORT,
    CONF_HEARTBEAT_PORT,
    CONF_IP_CHECK_ENABLED,
    CONF_LISTEN_IP,
    CONF_LOG_TRAFFIC,
    CONF_MODEL,
    CONF_OUTPUT_NAMES,
    CONF_PANEL_IP,
    CONF_SIA4_PIN,
    CONF_SIA4_PORT,
    CONF_WATCHDOG_ENABLED,
    CONF_WATCHDOG_THRESHOLD,
    CONF_ZONE_NAMES,
    DEFAULT_EVENT_PORT,
    DEFAULT_HEARTBEAT_PORT,
    DEFAULT_LISTEN_IP,
    DEFAULT_SIA4_PORT,
    DOMAIN,
    SERVICE_ARM_AWAY,
    SERVICE_ARM_HOME,
    SERVICE_DISARM,
    SERVICE_FORCE_ARM,
    SERVICE_RESET,
    SERVICE_SET_OUTPUT_FUNCTION,
    effective_account_filter,
    model_output_addresses,
    model_zone_addresses,
    output_config,
    receiver_enabled,
    sia4_enabled,
    zone_config,
)
from .data import GalaxyConfigEntry, GalaxyData, galaxy_data
from .errors import galaxy_error, sia4_command
from .issues import connection_issue, no_connection_issue, receiver_issue
from .notifications import GalaxyNotifications
from .sia_server import (
    GalaxySIAServer,
    GalaxyState,
    ReceiverPortError,
    parse_account_filter,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    "alarm_control_panel",
    "binary_sensor",
    "button",
    "sensor",
    "device_tracker",
    "switch",
]

_GROUP_SCHEMA = vol.Schema(
    {
        vol.Optional("group", default="A"): cv.string,
        vol.Optional("entry_id"): cv.string,
    }
)

_OUTPUT_FUNCTION_SCHEMA = vol.Schema(
    {
        vol.Required("function"): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
        vol.Required("on"): vol.Boolean(),
        # A group, or "all" for the outputs of this function in every group.
        vol.Optional("group", default="all"): cv.string,
        vol.Optional("entry_id"): cv.string,
    }
)


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the integration's actions once, for every panel entry."""
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GalaxyConfigEntry) -> bool:
    opts = {**entry.data, **entry.options}
    # An entry with neither connection on: Repairs says how to switch one on.
    no_connection_issue(hass, entry, not receiver_enabled(opts) and not sia4_enabled(opts))
    state = GalaxyState()
    _load_configuration(state, entry)
    data = GalaxyData(state=state, options=dict(entry.options))
    entry.runtime_data = data
    try:
        if receiver_enabled(opts):
            await _async_start_receiver(hass, entry, data, opts)
        if sia4_enabled(opts):
            data.sia4 = _start_sia4(hass, entry, state, opts)
        _apply_log_traffic(entry, data)
        state.hub_device_id = _async_register_hub_device(hass, entry)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    except Exception as exc:
        for connection in data.connections():
            await connection.stop()
        raise galaxy_error("setup_failed", ConfigEntryNotReady) from exc
    return True


async def _async_start_receiver(hass, entry, data: GalaxyData, opts: dict) -> None:
    """Notifications and the SIA3 receiver; a busy port only disables reception."""
    try:
        accounts = parse_account_filter(effective_account_filter(opts))
    except ValueError:
        # The options form validates this; a hand-edited value can't.
        _LOGGER.warning("Ignoring invalid SIA account filter; accepting all accounts")
        accounts = set()
    _LOGGER.debug(
        "Session %s: SIA receiver accepts %s",
        entry.entry_id,
        f"accounts {sorted(accounts)}" if accounts else "all accounts",
    )
    server = GalaxySIAServer(
        data.state,
        opts.get(CONF_LISTEN_IP, DEFAULT_LISTEN_IP),
        opts.get(CONF_EVENT_PORT, DEFAULT_EVENT_PORT),
        opts.get(CONF_HEARTBEAT_PORT, DEFAULT_HEARTBEAT_PORT),
        accounts=accounts,
        heartbeat_enabled=opts.get(CONF_IP_CHECK_ENABLED, True),
        watchdog_enabled=opts.get(CONF_WATCHDOG_ENABLED, True),
        watchdog_threshold=opts.get(CONF_WATCHDOG_THRESHOLD, 2.0),
        event_heartbeat_enabled=opts.get(CONF_EVENT_HEARTBEAT_ENABLED, False),
        create_task=lambda coro, name: entry.async_create_background_task(hass, coro, name),
        connection_issue=connection_issue(hass, entry, "sia3"),
    )
    data.notifications = GalaxyNotifications(hass, entry.entry_id, data.state, opts)
    data.notifications.start()
    data.server = server
    try:
        await server.start()
    except ReceiverPortError as exc:
        # Another container/service owns the port, or the listen address is
        # not up yet. Keep SIA4 running and keep trying to bind in the
        # background; until then passive SIA3 reception is unavailable.
        _LOGGER.error(
            "SIA receiver not listening: %s. Retrying in the background; free "
            "the port or choose another SIA event/IP-check port in the "
            "integration options.",
            exc.strerror,
        )
        receiver_issue(hass, entry, exc)

        def _bind_result(error) -> None:
            receiver_issue(hass, entry, error)
            if error is None:
                _LOGGER.info("SIA receiver is listening now")

        server.retry_start(_bind_result)
    else:
        receiver_issue(hass, entry, None)


def _start_sia4(hass, entry, state: GalaxyState, opts: dict):
    """The SIA4 control session; it connects and reconnects by itself."""
    from .sia4 import SIA4Client
    from .sia4_runtime import SIA4Runtime

    client = SIA4Client(opts[CONF_PANEL_IP], opts.get(CONF_SIA4_PORT, DEFAULT_SIA4_PORT))
    client.set_pin(str(opts[CONF_SIA4_PIN]))
    runtime = SIA4Runtime(
        hass, entry, state, client, opts, connection_issue=connection_issue(hass, entry, "sia4")
    )
    _LOGGER.debug(
        "Session %s: starting SIA4 control on %s:%s (interval=%ss, time_sync=%s)",
        entry.entry_id,
        opts[CONF_PANEL_IP],
        opts.get(CONF_SIA4_PORT, DEFAULT_SIA4_PORT),
        runtime.interval,
        runtime.time_sync,
    )
    runtime.start()
    return runtime


def _async_register_hub_device(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """Register the panel device first; sub-devices reference it by id."""
    from homeassistant.helpers import device_registry as dr

    from .entity import galaxy_device_fields

    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **galaxy_device_fields(entry)
    )
    return device.id


async def async_remove_config_entry_device(hass: HomeAssistant, entry: ConfigEntry, device) -> bool:
    """Let the user delete a device nothing uses any more.

    That is a zone device for a zone that no longer exists, or the Outputs
    device without configured outputs. The panel device is always kept, as are zones
    the model, the configuration or the panel still has.
    """
    from .entity import is_outputs_device, zone_from_device

    data = galaxy_data(entry)
    if is_outputs_device(entry, device):
        # Registered again with the first configured output.
        return data is None or not data.state.output_config
    zone = zone_from_device(entry, device)
    if zone is None:
        return False
    if data is None:
        return True
    return zone not in data.state.zone_addresses()


async def async_unload_entry(hass: HomeAssistant, entry: GalaxyConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    for connection in entry.runtime_data.connections():
        await connection.stop()
    traffic.set_enabled(entry.entry_id, False)
    receiver_issue(hass, entry, None)
    no_connection_issue(hass, entry, False)
    return True


def _load_configuration(state, entry):
    """Copy the model's points, configured zones/outputs and names into the state."""
    values = {**entry.data, **entry.options}
    state.zone_config = zone_config(entry)
    state.output_config = output_config(entry)
    state.model_zones = model_zone_addresses(values.get(CONF_MODEL))
    state.model_outputs = model_output_addresses(values.get(CONF_MODEL))
    state.zone_names = {
        int(address): name
        for address, name in (values.get(CONF_ZONE_NAMES) or {}).items()
        if str(address).isdigit() and name
    }
    state.output_names = {
        str(address): name
        for address, name in (values.get(CONF_OUTPUT_NAMES) or {}).items()
        if name
    }


def _apply_log_traffic(entry, data: GalaxyData) -> None:
    """Turn the panel traffic log on or off for both connections, live."""
    enabled = bool({**entry.data, **entry.options}.get(CONF_LOG_TRAFFIC, False))
    traffic.set_enabled(entry.entry_id, enabled)
    for connection in (getattr(data.sia4, "client", None), data.server):
        if connection is not None:
            connection.log_traffic = enabled


def _without_log_traffic(entry, options: dict) -> dict:
    values = {**entry.data, **options}
    values.pop(CONF_LOG_TRAFFIC, None)
    return values


async def _async_update_listener(hass, entry):
    data = galaxy_data(entry)
    if (
        data is not None
        and data.options != dict(entry.options)
        and _without_log_traffic(entry, data.options)
        == _without_log_traffic(entry, dict(entry.options))
    ):
        # Only the traffic log changed: apply it without dropping the SIA4
        # session, which is often what is being looked into.
        data.options = dict(entry.options)
        _apply_log_traffic(entry, data)
        return
    if data is not None and data.options == dict(entry.options):
        # Only zones/outputs (subentries) changed. Apply them live: a reload
        # would needlessly drop the SIA4 session.
        state = data.state
        _load_configuration(state, entry)
        _LOGGER.debug(
            "Session %s: %d zones and %d outputs configured (no reload)",
            entry.entry_id,
            len(state.zone_config),
            len(state.output_config),
        )
        state.notify()
        return
    await hass.config_entries.async_reload(entry.entry_id)


# Group actions and the SIA4 group command each sends.
_GROUP_MODES = {
    SERVICE_ARM_AWAY: "away",
    SERVICE_ARM_HOME: "home",
    SERVICE_DISARM: "disarm",
    SERVICE_RESET: "reset",
    SERVICE_FORCE_ARM: "force",
}
ALL_SERVICES = (*_GROUP_MODES, SERVICE_SET_OUTPUT_FUNCTION)


def _resolve(hass, call) -> GalaxyData:
    """The panel an action targets: its entry_id, or the only loaded one."""
    key = call.data.get("entry_id")
    if key is None:
        loaded = hass.config_entries.async_loaded_entries(DOMAIN)
        entry = loaded[0] if len(loaded) == 1 else None
    else:
        entry = hass.config_entries.async_get_entry(key)
    if entry is None or entry.domain != DOMAIN:
        raise galaxy_error("unknown_entry", ServiceValidationError)
    if entry.state is not ConfigEntryState.LOADED:
        raise galaxy_error("entry_not_loaded", ServiceValidationError)
    return entry.runtime_data


def _sia4_of(hass, call):
    data = _resolve(hass, call)
    if data.sia4 is None:
        raise galaxy_error("control_needs_sia4", ServiceValidationError)
    return data.sia4


def _valid_group(group) -> str:
    from .const import group_index

    try:
        group_index(group)
    except ValueError as exc:
        raise galaxy_error("invalid_group", ServiceValidationError) from exc
    return str(group).upper()


def _register_services(hass) -> None:
    async def group_command(call):
        sia4 = _sia4_of(hass, call)
        group = _valid_group(call.data.get("group", "A"))
        await sia4_command(sia4.set_alarm(group, _GROUP_MODES[call.service]), call.service)

    async def output_function(call):
        sia4 = _sia4_of(hass, call)
        if call.data["group"].lower() != "all":
            _valid_group(call.data["group"])
        await sia4_command(
            sia4.set_output_function(call.data["function"], call.data["on"], call.data["group"]),
            call.service,
        )

    for service in _GROUP_MODES:
        hass.services.async_register(DOMAIN, service, group_command, schema=_GROUP_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_SET_OUTPUT_FUNCTION, output_function, schema=_OUTPUT_FUNCTION_SCHEMA
    )
