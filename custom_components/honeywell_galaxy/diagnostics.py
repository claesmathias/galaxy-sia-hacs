"""Diagnostics for troubleshooting: a whitelist, so nothing private leaves.

Available from the integration page (the whole entry) and from each device
page: the panel device, a zone device or the Outputs device. Home Assistant
adds its own version, the integration version and setup times to the file.

Never included: PINs, passwords, IP addresses, account numbers, phone or
notification targets and zone/output/user names. Settings outside the whitelist only show whether they are set.
"""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_FUNCTION,
    CONF_MODULE,
    CONF_POLARITY,
    DOMAIN,
    output_bitmap_address,
)
from .data import galaxy_data
from .entity import is_outputs_device, zone_from_device

# Settings whose values are safe to share: ports, intervals, switches, model
# and notification policy. Anything else is reported as set / not set.
_SAFE_SETTINGS = {
    "model",
    "sia_enabled",
    "event_port",
    "heartbeat_port",
    "event_heartbeat_enabled",
    "ip_check_enabled",
    "sia4_enabled",
    "sia4_port",
    "sia4_interval",
    "sia4_zone_alarm",
    "sia4_zone_omit",
    "sia4_zone_open",
    "sia4_zone_tamper",
    "sia4_zone_fault",
    "sia4_extra_commands",
    "sia4_time_sync",
    "sia4_time_sync_interval",
    "sia4_time_tolerance",
    "notifications_enabled",
    "notify_categories",
    "notify_codes",
    "notify_priority",
    "notify_default_priority",
    "notify_critical",
    "notify_device_mode",
    "notify_retries",
    "watchdog_enabled",
    "watchdog_threshold",
    "watchdog_notify",
}
_SET = "**SET**"
_NOT_SET = "**NOT SET**"


def _setting(key: str, value):
    if key in _SAFE_SETTINGS:
        return value
    return _SET if value not in (None, "", [], {}) else _NOT_SET


def _settings(values: dict) -> dict:
    return {key: _setting(key, value) for key, value in sorted(values.items())}


def _sia4_diagnostics(sia4) -> dict:
    """Safe SIA4 status only; never the PIN."""
    return {
        "connected": sia4.available,
        "panel_version": sia4.version,
        "poll_interval": sia4.interval,
        "zone_alarm_polled": sia4.zone_alarm,
        "zone_omit_polled": sia4.zone_omit,
        "zone_open_polled": getattr(sia4, "zone_true_open", None),
        "zone_tamper_polled": getattr(sia4, "zone_tamper", None),
        "zone_fault_polled": getattr(sia4, "zone_fault", None),
        "extra_commands": getattr(sia4, "extra_commands", None),
        # Optional reads the panel refused, so no longer sent (e.g. ZS201).
        "unsupported_reads": sorted(
            command.decode() for command in getattr(sia4.client, "unsupported_reads", ())
        )
        if getattr(sia4, "client", None) is not None
        else [],
        "time_sync_enabled": sia4.time_sync,
    }


def _panel_diagnostics(state) -> dict:
    panel = state.panel
    return {
        "online": panel.online,
        "sia_online": panel.sia_online,
        "sia4_online": panel.sia4_online,
        "ac_ok": panel.ac_ok,
        "battery_ok": panel.battery_ok,
        "time_drift_s": panel.time_drift_s,
        "heartbeat_interval_s": panel.heartbeat_interval_s,
        "heartbeat_received": bool(panel.last_heartbeat),
        "groups": {
            gid: {
                "armed": group.armed,
                "part_set": group.part_set,
                "sia4_state": group.sia4_state,
                "sia4_alarm": group.sia4_alarm,
            }
            for gid, group in sorted(state.groups.items())
        },
        "event_count": len(state.event_log),
        # Event codes only; descriptions can carry zone and user names.
        "recent_event_codes": [event.get("code") for event in state.event_log[-20:]],
    }


def _zone_diagnostics(state, number: int) -> dict:
    config = state.zone_config.get(number, {})
    zone = state.zones.get(number)
    result = {
        "address": number,
        "configured": number in state.zone_config,
        "in_model": number in state.model_zones,
        "reported": zone is not None,
        "has_label": bool(state.name_for_zone(number)),
        "function": config.get(CONF_FUNCTION),
        "module": config.get(CONF_MODULE),
    }
    if zone is not None:
        result.update(
            open=zone.open,
            alarm=zone.alarm,
            tamper=zone.tamper,
            omitted=zone.omitted,
            trouble=zone.trouble,
            fault=zone.fault,
            last_event_code=zone.last_event or None,
            last_seen=zone.last_seen or None,
        )
    return result


def _output_diagnostics(state, address: str) -> dict:
    config = state.output_config.get(address, {})
    bit = output_bitmap_address(address)
    return {
        "address": address,
        "configured": address in state.output_config,
        "has_label": bool(state.name_for_output(address)),
        "function": config.get(CONF_FUNCTION),
        "module": config.get(CONF_MODULE),
        "polarity": config.get(CONF_POLARITY),
        "state_polled": bit is not None,
        "on": state.sia4_outputs.get(bit) if bit is not None else None,
    }


def _repair_issues(hass, entry) -> list[dict]:
    return [
        {"issue": issue.translation_key, "severity": issue.severity, "active": issue.active}
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and entry.entry_id in issue_id
    ]


async def async_get_config_entry_diagnostics(hass, entry):
    values = {**entry.data, **entry.options}
    data = galaxy_data(entry)
    sia4 = data.sia4 if data else None
    state = data.state if data else None
    result = {
        "loaded": data is not None,
        "settings": _settings(values),
        "repair_issues": _repair_issues(hass, entry),
        "configured_zones": len(state.zone_config) if state else 0,
        "configured_outputs": len(state.output_config) if state else 0,
    }
    if sia4 is not None:
        result["sia4"] = _sia4_diagnostics(sia4)
    result["log_traffic"] = bool({**entry.data, **entry.options}.get("log_traffic", False))
    result["sia3_receiver"] = {
        "running": bool(data and data.server and data.server.listening),
        "notifications": bool(data and data.notifications),
    }
    if state is not None:
        result["panel"] = _panel_diagnostics(state)
        result["zones"] = {
            "addresses": len(state.zone_addresses()),
            "reported": len(state.zones),
            "open": sum(zone.open for zone in state.zones.values()),
            "alarm": sum(zone.alarm for zone in state.zones.values()),
            "tamper": sum(zone.tamper for zone in state.zones.values()),
            "omitted": sum(zone.omitted for zone in state.zones.values()),
            "trouble": sum(zone.trouble for zone in state.zones.values()),
            "fault": sum(zone.fault for zone in state.zones.values()),
        }
        result["outputs"] = {
            "addresses": len(state.output_addresses()),
            "polled_on": sum(bool(on) for on in state.sia4_outputs.values()),
        }
        devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        result["devices"] = len(devices)
    return result


async def async_get_device_diagnostics(hass, entry, device):
    """One device: a zone, the Outputs device, or the panel (whole entry)."""
    data = galaxy_data(entry)
    state = data.state if data else None
    zone = zone_from_device(entry, device)
    if zone is not None:
        return {"zone": _zone_diagnostics(state, zone) if state else {"address": zone}}
    if is_outputs_device(entry, device):
        if state is None:
            return {"outputs": []}
        addresses = sorted(state.output_addresses())
        return {"outputs": [_output_diagnostics(state, address) for address in addresses]}
    return await async_get_config_entry_diagnostics(hass, entry)
