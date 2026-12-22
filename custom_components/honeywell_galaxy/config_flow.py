"""Config, options and subentry flows.

Setup asks for the panel model and address, SIA Level 4 control (with its
PIN) and the passive SIA3 receiver; at least one of the two must be on. It
never connects. The options menu covers the panel, zone and output names,
SIA Level 4 control, SIA3 notifications and notification priorities. Zones
and outputs can also be added as config subentries with a label, function,
module and polarity. The PIN is validated locally and never shown back in a
form: a blank PIN field keeps the stored value.
"""

from __future__ import annotations

import ipaddress
import logging
import re

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_ACCOUNT_FILTER,
    CONF_ADDRESS,
    CONF_EVENT_HEARTBEAT_ENABLED,
    CONF_EVENT_PORT,
    CONF_FUNCTION,
    CONF_HEARTBEAT_PORT,
    CONF_IP_CHECK_ENABLED,
    CONF_LABEL,
    CONF_LISTEN_IP,
    CONF_LOG_TRAFFIC,
    CONF_MODEL,
    CONF_MODULE,
    CONF_NOTIFICATIONS_ENABLED,
    CONF_NOTIFY_CATEGORIES,
    CONF_NOTIFY_CODES,
    CONF_NOTIFY_CRITICAL,
    CONF_NOTIFY_DEFAULT_PRIORITY,
    CONF_NOTIFY_DEVICE_MODE,
    CONF_NOTIFY_DEVICES,
    CONF_NOTIFY_PRIORITY,
    CONF_NOTIFY_RETRIES,
    CONF_NOTIFY_SERVICES,
    CONF_NOTIFY_TITLE,
    CONF_OUTPUT_NAMES,
    CONF_PANEL_IP,
    CONF_POLARITY,
    CONF_SIA4_ENABLED,
    CONF_SIA4_EXTRA_COMMANDS,
    CONF_SIA4_INTERVAL,
    CONF_SIA4_PIN,
    CONF_SIA4_PORT,
    CONF_SIA4_TIME_SYNC,
    CONF_SIA4_TIME_SYNC_INTERVAL,
    CONF_SIA4_TIME_TOLERANCE,
    CONF_SIA4_ZONE_ALARM,
    CONF_SIA4_ZONE_FAULT,
    CONF_SIA4_ZONE_OMIT,
    CONF_SIA4_ZONE_OPEN,
    CONF_SIA4_ZONE_TAMPER,
    CONF_SIA_ENABLED,
    CONF_SITE_NAME,
    CONF_WATCHDOG_ENABLED,
    CONF_WATCHDOG_NOTIFY,
    CONF_WATCHDOG_THRESHOLD,
    CONF_ZONE_NAMES,
    DEFAULT_EVENT_PORT,
    DEFAULT_HEARTBEAT_PORT,
    DEFAULT_LISTEN_IP,
    DEFAULT_PRIORITY_CODES,
    DEFAULT_SIA4_INTERVAL,
    DEFAULT_SIA4_PORT,
    DEFAULT_SIA4_TIME_SYNC_INTERVAL,
    DEFAULT_SIA4_TIME_TOLERANCE,
    DOMAIN,
    MODEL_NONE,
    MODULES,
    NOTIFY_CATEGORIES,
    OUTPUT_FUNCTIONS,
    PANEL_MODELS,
    POLARITIES,
    PRIORITY_LABELS,
    SUBENTRY_OUTPUT,
    SUBENTRY_ZONE,
    ZONE_FUNCTIONS,
    effective_account_filter,
    model_output_addresses,
    model_zone_addresses,
    receiver_enabled,
)
from .data import galaxy_data
from .notifications import mobile_devices
from .sia_server import parse_account_filter

_LOGGER = logging.getLogger(__name__)

_PASSWORD = selector.TextSelector({"type": "password"})
_PORT = vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))
_MODEL = selector.SelectSelector(
    {
        "options": [MODEL_NONE, *PANEL_MODELS],
        "translation_key": "model",
        "mode": "dropdown",
    }
)


def schema(values=None):
    """The setup form: panel, SIA Level 4 control and the SIA3 receiver."""
    v = values or {}
    return vol.Schema(
        {
            vol.Required(CONF_MODEL, default=v.get(CONF_MODEL, MODEL_NONE)): _MODEL,
            vol.Required(CONF_PANEL_IP, default=v.get(CONF_PANEL_IP, "")): str,
            vol.Optional(CONF_SIA4_ENABLED, default=v.get(CONF_SIA4_ENABLED, True)): bool,
            vol.Optional(CONF_SIA4_PIN, default=""): _PASSWORD,
            vol.Optional(CONF_SIA4_PORT, default=v.get(CONF_SIA4_PORT, DEFAULT_SIA4_PORT)): _PORT,
            vol.Optional(CONF_SIA_ENABLED, default=v.get(CONF_SIA_ENABLED, False)): bool,
            vol.Optional(CONF_ACCOUNT_FILTER, default=effective_account_filter(v)): str,
            # The receiver listens on all interfaces (0.0.0.0) unless changed
            # under SIA notifications in advanced mode; setup doesn't ask.
            vol.Optional(
                CONF_EVENT_PORT, default=v.get(CONF_EVENT_PORT, DEFAULT_EVENT_PORT)
            ): _PORT,
            vol.Optional(
                CONF_HEARTBEAT_PORT,
                default=v.get(CONF_HEARTBEAT_PORT, DEFAULT_HEARTBEAT_PORT),
            ): _PORT,
        }
    )


def connection_schema(values):
    """The panel model and address, from the options menu."""
    return vol.Schema(
        {
            vol.Required(CONF_MODEL, default=values.get(CONF_MODEL, MODEL_NONE)): _MODEL,
            vol.Required(CONF_PANEL_IP, default=values.get(CONF_PANEL_IP, "")): str,
        }
    )


def sia4_pin_errors(pin) -> dict:
    """The SIA4 PIN is digits only."""
    if not pin.isascii() or not pin.isdigit():
        return {CONF_SIA4_PIN: "invalid_sia4_pin"}
    return {}


def connection_errors(values) -> dict:
    """At least one connection must be on, and SIA4 needs a PIN."""
    if values.get(CONF_SIA4_ENABLED) and not values.get(CONF_SIA4_PIN):
        return {CONF_SIA4_PIN: "sia4_pin_required"}
    if not values.get(CONF_SIA4_ENABLED) and not values.get(CONF_SIA_ENABLED):
        return {"base": "no_connection"}
    return {}


def _device_options(values, services):
    """Mobile app devices: the registered ones plus any already selected."""
    devices = {
        *values.get(CONF_NOTIFY_DEVICES, []),
        *(service for service in services if service.startswith("notify.mobile_app_")),
    }
    return [
        {
            "value": service,
            "label": f"{service.removeprefix('notify.mobile_app_').replace('_', ' ')} ({service})",
        }
        for service in sorted(devices)
    ]


def notification_schema(values, services=(), *, advanced=False):
    v = values
    levels = [
        {"value": str(level), "label": f"{level} — {label}"}
        for level, label in PRIORITY_LABELS.items()
    ]
    # The listen address is an advanced setting: 0.0.0.0 suits nearly every
    # host. Keep showing it when a non-default address is already stored.
    show_listen_ip = advanced or v.get(CONF_LISTEN_IP, DEFAULT_LISTEN_IP) != DEFAULT_LISTEN_IP
    fields = {
        vol.Optional(CONF_SIA_ENABLED, default=v.get(CONF_SIA_ENABLED, False)): bool,
        vol.Optional(
            CONF_NOTIFICATIONS_ENABLED,
            default=v.get(CONF_NOTIFICATIONS_ENABLED, False),
        ): bool,
        vol.Optional(CONF_SITE_NAME, default=v.get(CONF_SITE_NAME, "")): vol.All(
            str, vol.Length(max=64)
        ),
        # Optional allow-list; empty accepts reports from any account.
        vol.Optional(CONF_ACCOUNT_FILTER, default=effective_account_filter(v)): str,
        vol.Required(CONF_LISTEN_IP, default=v.get(CONF_LISTEN_IP, DEFAULT_LISTEN_IP)): str,
        vol.Required(CONF_EVENT_PORT, default=v.get(CONF_EVENT_PORT, DEFAULT_EVENT_PORT)): _PORT,
        vol.Optional(CONF_IP_CHECK_ENABLED, default=v.get(CONF_IP_CHECK_ENABLED, True)): bool,
        vol.Required(
            CONF_HEARTBEAT_PORT,
            default=v.get(CONF_HEARTBEAT_PORT, DEFAULT_HEARTBEAT_PORT),
        ): _PORT,
        vol.Optional(CONF_WATCHDOG_ENABLED, default=v.get(CONF_WATCHDOG_ENABLED, True)): bool,
        vol.Optional(CONF_WATCHDOG_THRESHOLD, default=v.get(CONF_WATCHDOG_THRESHOLD, 2.0)): vol.All(
            vol.Coerce(float), vol.Range(min=1.1, max=10.0)
        ),
        vol.Optional(CONF_WATCHDOG_NOTIFY, default=v.get(CONF_WATCHDOG_NOTIFY, True)): bool,
        vol.Optional(
            CONF_EVENT_HEARTBEAT_ENABLED, default=v.get(CONF_EVENT_HEARTBEAT_ENABLED, False)
        ): bool,
        vol.Optional(CONF_NOTIFY_RETRIES, default=v.get(CONF_NOTIFY_RETRIES, 3)): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=10)
        ),
        vol.Optional(
            CONF_NOTIFY_DEVICE_MODE,
            default=v.get(CONF_NOTIFY_DEVICE_MODE, "actions"),
        ): selector.SelectSelector(
            {
                "options": [
                    {
                        "value": "actions",
                        "label": "Notification actions (existing settings)",
                    },
                    {"value": "all", "label": "All mobile devices"},
                    {"value": "selected", "label": "Selected mobile devices"},
                ]
            }
        ),
        vol.Optional(
            CONF_NOTIFY_DEVICES, default=v.get(CONF_NOTIFY_DEVICES, [])
        ): selector.SelectSelector({"options": _device_options(v, services), "multiple": True}),
        vol.Optional(
            CONF_NOTIFY_SERVICES,
            default=v.get(CONF_NOTIFY_SERVICES, ["persistent_notification.create"]),
        ): selector.SelectSelector(
            {
                "options": sorted(
                    {
                        "persistent_notification.create",
                        *v.get(CONF_NOTIFY_SERVICES, []),
                        *services,
                    }
                ),
                "multiple": True,
                "custom_value": True,
            }
        ),
        vol.Optional(CONF_NOTIFY_TITLE, default=v.get(CONF_NOTIFY_TITLE, "Galaxy alarm")): str,
        vol.Optional(
            CONF_NOTIFY_PRIORITY, default=str(v.get(CONF_NOTIFY_PRIORITY, "event"))
        ): selector.SelectSelector(
            {
                "options": [
                    {"value": "event", "label": "By event code (SIA-Server)"},
                    *levels,
                ]
            }
        ),
        vol.Optional(
            CONF_NOTIFY_DEFAULT_PRIORITY,
            default=str(v.get(CONF_NOTIFY_DEFAULT_PRIORITY, 5)),
        ): selector.SelectSelector({"options": levels}),
        vol.Optional(CONF_NOTIFY_CRITICAL, default=v.get(CONF_NOTIFY_CRITICAL, False)): bool,
        vol.Optional(
            CONF_NOTIFY_CATEGORIES,
            default=v.get(CONF_NOTIFY_CATEGORIES, ["alarm", "trouble"]),
        ): selector.SelectSelector({"options": list(NOTIFY_CATEGORIES), "multiple": True}),
        vol.Optional(CONF_NOTIFY_CODES, default=v.get(CONF_NOTIFY_CODES, "")): str,
    }
    if not show_listen_ip:
        fields = {k: f for k, f in fields.items() if k.schema != CONF_LISTEN_IP}
    return vol.Schema(fields)


def sia4_schema(values):
    v = values
    return vol.Schema(
        {
            vol.Optional(CONF_SIA4_ENABLED, default=v.get(CONF_SIA4_ENABLED, False)): bool,
            # Blank keeps the stored PIN; a value replaces it.
            vol.Optional(CONF_SIA4_PIN, default=""): _PASSWORD,
            vol.Optional(CONF_SIA4_PORT, default=v.get(CONF_SIA4_PORT, DEFAULT_SIA4_PORT)): _PORT,
            vol.Optional(
                CONF_SIA4_INTERVAL, default=v.get(CONF_SIA4_INTERVAL, DEFAULT_SIA4_INTERVAL)
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=60)),
            vol.Optional(CONF_SIA4_ZONE_ALARM, default=v.get(CONF_SIA4_ZONE_ALARM, True)): bool,
            vol.Optional(CONF_SIA4_ZONE_OMIT, default=v.get(CONF_SIA4_ZONE_OMIT, True)): bool,
            vol.Optional(CONF_SIA4_ZONE_OPEN, default=v.get(CONF_SIA4_ZONE_OPEN, True)): bool,
            vol.Optional(CONF_SIA4_ZONE_TAMPER, default=v.get(CONF_SIA4_ZONE_TAMPER, True)): bool,
            vol.Optional(CONF_SIA4_ZONE_FAULT, default=v.get(CONF_SIA4_ZONE_FAULT, True)): bool,
            vol.Optional(
                CONF_SIA4_EXTRA_COMMANDS, default=v.get(CONF_SIA4_EXTRA_COMMANDS, False)
            ): bool,
            vol.Optional(CONF_SIA4_TIME_SYNC, default=v.get(CONF_SIA4_TIME_SYNC, False)): bool,
            vol.Optional(
                CONF_SIA4_TIME_SYNC_INTERVAL,
                default=v.get(CONF_SIA4_TIME_SYNC_INTERVAL, DEFAULT_SIA4_TIME_SYNC_INTERVAL),
            ): vol.All(vol.Coerce(int), vol.Range(min=60, max=86400)),
            vol.Optional(
                CONF_SIA4_TIME_TOLERANCE,
                default=v.get(CONF_SIA4_TIME_TOLERANCE, DEFAULT_SIA4_TIME_TOLERANCE),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=600)),
        }
    )


def _code_options(extra=()):
    """Every known SIA code as "BA — Burglary Alarm", plus any stored custom code."""
    from .sia_event_codes import SIA_EVENT_CODES

    known = dict(SIA_EVENT_CODES)
    for code in extra:
        known.setdefault(code, "Custom code")
    return [{"value": code, "label": f"{code} — {label}"} for code, label in sorted(known.items())]


def priorities_schema(values):
    """One searchable multi-select of event codes per priority level."""
    selected = {
        level: split_codes(values.get(f"notify_priority_{level}", codes))
        for level, codes in DEFAULT_PRIORITY_CODES.items()
    }
    options = _code_options(code for codes in selected.values() for code in codes)
    return vol.Schema(
        {
            vol.Optional(
                f"notify_priority_{level}", default=selected[level]
            ): selector.SelectSelector(
                {
                    "options": options,
                    "multiple": True,
                    "custom_value": True,
                    "mode": "dropdown",
                }
            )
            for level in DEFAULT_PRIORITY_CODES
        }
    )


def split_codes(value):
    return str(value).upper().replace(",", " ").split()


async def validate(hass, data):
    """Field errors for the setup and options forms, or {} when valid."""
    if not data.get(CONF_PANEL_IP, "").strip():
        return {CONF_PANEL_IP: "required"}
    return (
        _receiver_errors(data)
        or _delivery_errors(data)
        or _priority_errors(data)
        or _notification_errors(hass, data)
    )


def _receiver_errors(data):
    """Account filter, receiver ports and listen address."""
    try:
        parse_account_filter(effective_account_filter(data))
    except ValueError:
        return {CONF_ACCOUNT_FILTER: "invalid_account_filter"}
    receiver = receiver_enabled(data)
    if (
        receiver
        and data.get(CONF_IP_CHECK_ENABLED, True)
        and data.get(CONF_EVENT_PORT, DEFAULT_EVENT_PORT)
        == data.get(CONF_HEARTBEAT_PORT, DEFAULT_HEARTBEAT_PORT)
    ):
        return {CONF_HEARTBEAT_PORT: "ports_conflict"}
    for key in (CONF_EVENT_PORT, CONF_HEARTBEAT_PORT):
        try:
            if key in data and not 1 <= int(data[key]) <= 65535:
                return {key: "invalid_port"}
        except (ValueError, TypeError):
            return {key: "invalid_port"}
    if receiver:
        try:
            ipaddress.ip_address(data.get(CONF_LISTEN_IP, DEFAULT_LISTEN_IP))
        except ValueError:
            return {CONF_LISTEN_IP: "invalid_listen_ip"}
    return {}


def _delivery_errors(data):
    """Watchdog threshold and notification retries."""
    try:
        threshold = float(data.get(CONF_WATCHDOG_THRESHOLD, 2.0))
        if not 1.1 <= threshold <= 10.0:
            return {CONF_WATCHDOG_THRESHOLD: "invalid_watchdog_threshold"}
        retries = data.get(CONF_NOTIFY_RETRIES, 3)
        if (
            isinstance(retries, bool)
            or int(retries) != float(retries)
            or not 0 <= int(retries) <= 10
        ):
            return {CONF_NOTIFY_RETRIES: "invalid_notify_retries"}
    except (ValueError, TypeError, OverflowError):
        return {"base": "invalid_delivery_settings"}
    return {}


_PRIORITY_LEVELS = ("1", "2", "3", "4", "5")


def _priority_errors(data):
    """Event codes per priority level (each code at most once) and priority modes."""
    assigned = set()
    for level in DEFAULT_PRIORITY_CODES:
        key = f"notify_priority_{level}"
        codes = split_codes(data.get(key, DEFAULT_PRIORITY_CODES[level]))
        if any(not re.fullmatch(r"[A-Z]{2}", code) for code in codes):
            return {key: "invalid_notify_codes"}
        if assigned.intersection(codes):
            return {key: "duplicate_priority_code"}
        assigned.update(codes)
    mode = str(data.get(CONF_NOTIFY_PRIORITY, "event"))
    default = str(data.get(CONF_NOTIFY_DEFAULT_PRIORITY, 5))
    if mode not in ("event", *_PRIORITY_LEVELS) or default not in _PRIORITY_LEVELS:
        return {CONF_NOTIFY_PRIORITY: "invalid_priority"}
    return {}


def _valid_notify_service(service):
    return service == "persistent_notification.create" or (
        service != "notify.send_message"
        and service.startswith("notify.")
        and service.count(".") == 1
        and service[7:].replace("_", "").isalnum()
    )


def _notification_errors(hass, data):
    """Destinations and code filter, when notifications are on."""
    if not data.get(CONF_NOTIFICATIONS_ENABLED):
        return {}
    if not receiver_enabled(data):
        return {CONF_NOTIFICATIONS_ENABLED: "sia_required"}
    mode = data.get(CONF_NOTIFY_DEVICE_MODE, "actions")
    if mode not in ("actions", "all", "selected"):
        return {CONF_NOTIFY_DEVICE_MODE: "invalid_device_mode"}
    available = set(mobile_devices(hass))
    if mode == "all" and not available:
        return {CONF_NOTIFY_DEVICE_MODE: "no_mobile_devices"}
    if mode == "selected":
        devices = data.get(CONF_NOTIFY_DEVICES, [])
        if not devices or any(device not in available for device in devices):
            return {CONF_NOTIFY_DEVICES: "select_mobile_devices"}
    services = data.get(CONF_NOTIFY_SERVICES, [])
    if mode == "actions" and (
        not services or not all(_valid_notify_service(service) for service in services)
    ):
        return {CONF_NOTIFY_SERVICES: "invalid_notify_service"}
    if any(
        not re.fullmatch(r"[A-Z]{2}", code) for code in split_codes(data.get(CONF_NOTIFY_CODES, ""))
    ):
        return {CONF_NOTIFY_CODES: "invalid_notify_codes"}
    return {}


def _choice(options):
    """A dropdown of the panel's standard values that also accepts free text."""
    return selector.SelectSelector(
        {"options": list(options), "custom_value": True, "mode": "dropdown"}
    )


class _PanelPointFlow(config_entries.ConfigSubentryFlow):
    """Add or edit one configured zone or output (a config subentry).

    The address identifies the point, so it is set when adding and kept fixed
    when editing; label, function, module (and polarity) can be changed.
    """

    kind: str
    functions: tuple[str, ...]
    default_function: str

    def _parse_address(self, raw):
        raise NotImplementedError

    def _schema(self, values, *, with_address):
        fields = {}
        if with_address:
            fields[vol.Required(CONF_ADDRESS, default=str(values.get(CONF_ADDRESS, "")))] = str
        fields[vol.Required(CONF_LABEL, default=values.get(CONF_LABEL, ""))] = str
        fields[
            vol.Required(CONF_FUNCTION, default=values.get(CONF_FUNCTION, self.default_function))
        ] = _choice(self.functions)
        fields[vol.Optional(CONF_MODULE, default=values.get(CONF_MODULE, "Panel"))] = _choice(
            MODULES
        )
        return fields

    def _data(self, user_input, address):
        return {
            CONF_ADDRESS: address,
            CONF_LABEL: str(user_input.get(CONF_LABEL, "")).strip(),
            CONF_FUNCTION: str(user_input.get(CONF_FUNCTION, "")).strip(),
            CONF_MODULE: str(user_input.get(CONF_MODULE, "")).strip(),
        }

    @staticmethod
    def _title(data):
        return f"{data[CONF_ADDRESS]} {data[CONF_LABEL]}"

    def _existing(self):
        return {
            str(sub.data[CONF_ADDRESS])
            for sub in self._get_entry().subentries.values()
            if sub.subentry_type == self.kind
        }

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                address = self._parse_address(user_input.get(CONF_ADDRESS, ""))
            except ValueError:
                _LOGGER.debug("Add %s: invalid address %r", self.kind, user_input.get(CONF_ADDRESS))
                errors[CONF_ADDRESS] = "invalid_address"
            else:
                if str(address) in self._existing():
                    _LOGGER.debug("Add %s: %s is already configured", self.kind, address)
                    errors[CONF_ADDRESS] = "already_configured"
                elif not str(user_input.get(CONF_LABEL, "")).strip():
                    errors[CONF_LABEL] = "label_required"
                else:
                    data = self._data(user_input, address)
                    _LOGGER.debug("Adding %s %s: %s", self.kind, address, data)
                    return self.async_create_entry(
                        title=self._title(data),
                        data=data,
                        unique_id=f"{self.kind}_{address}",
                    )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(self._schema(user_input or {}, with_address=True)),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None):
        subentry = self._get_reconfigure_subentry()
        errors = {}
        if user_input is not None:
            if not str(user_input.get(CONF_LABEL, "")).strip():
                errors[CONF_LABEL] = "label_required"
            else:
                data = self._data(user_input, subentry.data[CONF_ADDRESS])
                _LOGGER.debug("Updating %s %s: %s", self.kind, data[CONF_ADDRESS], data)
                return self.async_update_and_abort(
                    self._get_entry(), subentry, data=data, title=self._title(data)
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                self._schema({**subentry.data, **(user_input or {})}, with_address=False)
            ),
            errors=errors,
            description_placeholders={"address": str(subentry.data[CONF_ADDRESS])},
        )


class ZoneSubentryFlow(_PanelPointFlow):
    kind = SUBENTRY_ZONE
    functions = ZONE_FUNCTIONS
    default_function = "Intruder"

    def _parse_address(self, raw):
        # Line 1–4, RIO 00–15, input 1–8, e.g. 1001 or 1018.
        text = str(raw).strip()
        if not re.fullmatch(r"[1-4](0\d|1[0-5])[1-8]", text):
            raise ValueError(text)
        return int(text)


class OutputSubentryFlow(_PanelPointFlow):
    kind = SUBENTRY_OUTPUT
    functions = OUTPUT_FUNCTIONS
    default_function = "Bells"

    def _parse_address(self, raw):
        # RIO outputs (1001, 0601, …) or keypad outputs written as *nn. A leading
        # "_" from scanned printouts is dropped.
        text = str(raw).strip().lstrip("_")
        if not re.fullmatch(r"\*?\d{2,4}", text):
            raise ValueError(text)
        return text

    def _schema(self, values, *, with_address):
        fields = super()._schema(values, with_address=with_address)
        fields[vol.Required(CONF_POLARITY, default=values.get(CONF_POLARITY, "POS"))] = (
            selector.SelectSelector({"options": list(POLARITIES), "mode": "list"})
        )
        return fields

    def _data(self, user_input, address):
        polarity = str(user_input.get(CONF_POLARITY, "POS")).upper()
        return {
            **super()._data(user_input, address),
            CONF_POLARITY: polarity if polarity in POLARITIES else "POS",
        }


class GalaxySIAConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 2

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {SUBENTRY_ZONE: ZoneSubentryFlow, SUBENTRY_OUTPUT: OutputSubentryFlow}

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            user_input = dict(user_input)
            pin = str(user_input.pop(CONF_SIA4_PIN, "") or "").strip()
            if pin:
                errors = sia4_pin_errors(pin)
                user_input[CONF_SIA4_PIN] = pin
            errors = (
                errors or await validate(self.hass, user_input) or connection_errors(user_input)
            )
            if not errors:
                if not user_input.get(CONF_SIA4_ENABLED):
                    user_input.pop(CONF_SIA4_PIN, None)
                key = f"sia:{user_input[CONF_PANEL_IP].strip().lower()}"
                await self.async_set_unique_id(key)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Galaxy ({user_input[CONF_PANEL_IP]})", data=user_input
                )
            user_input.pop(CONF_SIA4_PIN, None)
        return self.async_show_form(step_id="user", data_schema=schema(user_input), errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return GalaxySIAOptionsFlow(config_entry)


class GalaxySIAOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, config_entry):
        self._entry = config_entry

    def _values(self):
        return {
            key: value
            for key, value in {**self._entry.data, **self._entry.options}.items()
            if not key.startswith("time_sync")
        }

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return await self.async_step_connection(user_input)
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "connection",
                "zone_names",
                "output_names",
                "sia4",
                "notifications",
                "priorities",
                "troubleshooting",
            ],
        )

    async def async_step_troubleshooting(self, user_input=None):
        values = self._values()
        if user_input is not None:
            values[CONF_LOG_TRAFFIC] = bool(user_input.get(CONF_LOG_TRAFFIC, False))
            _LOGGER.debug("Panel traffic log %s", "on" if values[CONF_LOG_TRAFFIC] else "off")
            return self.async_create_entry(title="", data=values)
        return self.async_show_form(
            step_id="troubleshooting",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_LOG_TRAFFIC, default=bool(values.get(CONF_LOG_TRAFFIC, False))
                    ): bool
                }
            ),
        )

    async def async_step_sia4(self, user_input=None):
        values = self._values()
        errors = {}
        pin_set = bool(values.get(CONF_SIA4_PIN))
        if user_input is not None:
            pin = str(user_input.get(CONF_SIA4_PIN, "")).strip()
            if pin:
                errors = sia4_pin_errors(pin)
                if not errors:
                    values[CONF_SIA4_PIN] = pin
            for key in (
                CONF_SIA4_ENABLED,
                CONF_SIA4_PORT,
                CONF_SIA4_INTERVAL,
                CONF_SIA4_ZONE_ALARM,
                CONF_SIA4_ZONE_OMIT,
                CONF_SIA4_ZONE_OPEN,
                CONF_SIA4_ZONE_TAMPER,
                CONF_SIA4_ZONE_FAULT,
                CONF_SIA4_EXTRA_COMMANDS,
                CONF_SIA4_TIME_SYNC,
                CONF_SIA4_TIME_SYNC_INTERVAL,
                CONF_SIA4_TIME_TOLERANCE,
            ):
                if key in user_input:
                    values[key] = user_input[key]
            errors = errors or connection_errors(values)
            if not errors:
                _LOGGER.debug(
                    "SIA4 options saved: enabled=%s port=%s interval=%s zone_alarm=%s "
                    "zone_omit=%s zone_open=%s zone_tamper=%s zone_fault=%s extra_commands=%s "
                    "time_sync=%s pin=%s",
                    values.get(CONF_SIA4_ENABLED),
                    values.get(CONF_SIA4_PORT),
                    values.get(CONF_SIA4_INTERVAL),
                    values.get(CONF_SIA4_ZONE_ALARM),
                    values.get(CONF_SIA4_ZONE_OMIT),
                    values.get(CONF_SIA4_ZONE_OPEN),
                    values.get(CONF_SIA4_ZONE_TAMPER),
                    values.get(CONF_SIA4_ZONE_FAULT),
                    values.get(CONF_SIA4_EXTRA_COMMANDS),
                    values.get(CONF_SIA4_TIME_SYNC),
                    "changed" if pin else ("stored" if pin_set else "missing"),
                )
                return self.async_create_entry(title="", data=values)
            _LOGGER.debug("SIA4 options rejected: %s", sorted(errors))
        return self.async_show_form(step_id="sia4", data_schema=sia4_schema(values), errors=errors)

    async def _section(self, step_id, form, user_input):
        values = self._values()
        errors = {}
        if user_input is not None:
            values.update({k: v for k, v in user_input.items() if k != CONF_SIA4_PIN})
            errors = await validate(self.hass, values) or connection_errors(values)
            if not errors:
                return self.async_create_entry(title="", data=values)
            # Validation can flag another section; keep the form error visible.
            fields = {key.schema for key in form(values).schema}
            errors = {key if key in fields else "base": value for key, value in errors.items()}
        return self.async_show_form(step_id=step_id, data_schema=form(values), errors=errors)

    async def async_step_connection(self, user_input=None):
        return await self._section("connection", connection_schema, user_input)

    async def async_step_notifications(self, user_input=None):
        services = [
            f"notify.{name}"
            for name in self.hass.services.async_services().get("notify", {})
            if name != "send_message"
        ]
        result = await self._section(
            "notifications",
            lambda values: notification_schema(
                values,
                services,
                advanced=bool((getattr(self, "context", None) or {}).get("show_advanced_options")),
            ),
            user_input,
        )
        if result.get("step_id") == "notifications":
            count = len(mobile_devices(self.hass))
            result["description_placeholders"] = {
                "mobile_device_status": (
                    f"{count} mobile notification device(s) available. Choose Selected mobile devices, then pick your iPhone below."
                    if count
                    else "No mobile notification devices are registered with this Home Assistant instance. Open the Home Assistant Companion app on your iPhone, sign into this same server and allow notifications, then reopen this form. An iPhone appearing as a network tracker is not a notification destination."
                )
            }
        return result

    async def async_step_priorities(self, user_input=None):
        if user_input is not None:
            # Stored as space-separated codes, the format older entries use.
            user_input = {
                key: " ".join(split_codes(" ".join(value)))
                if isinstance(value, (list, tuple))
                else value
                for key, value in user_input.items()
            }
        return await self._section("priorities", priorities_schema, user_input)

    async def async_step_zone_names(self, user_input=None):
        return await self._names("zone_names", SUBENTRY_ZONE, CONF_ZONE_NAMES, user_input)

    async def async_step_output_names(self, user_input=None):
        return await self._names("output_names", SUBENTRY_OUTPUT, CONF_OUTPUT_NAMES, user_input)

    def _addresses(self, kind, values):
        """The model's points, configured points and any the panel reported."""
        data = galaxy_data(self._entry)
        state = data.state if data else None
        if kind == SUBENTRY_ZONE:
            found = {str(a) for a in model_zone_addresses(values.get(CONF_MODEL))}
            if state is not None:
                found |= {str(a) for a in state.zone_addresses()}
        else:
            found = set(model_output_addresses(values.get(CONF_MODEL)))
            if state is not None:
                found |= state.output_addresses()
        found |= {
            str(sub.data[CONF_ADDRESS])
            for sub in self._entry.subentries.values()
            if sub.subentry_type == kind
        }
        found |= set(
            values.get(CONF_ZONE_NAMES if kind == SUBENTRY_ZONE else CONF_OUTPUT_NAMES) or {}
        )
        return sorted(found, key=lambda a: (len(a.lstrip("*")), a))

    async def _names(self, step_id, kind, key, user_input):
        """One text field per address. A configured point's subentry label is
        updated in place; other names are stored in the options."""
        values = self._values()
        subentries = {
            str(sub.data[CONF_ADDRESS]): sub
            for sub in self._entry.subentries.values()
            if sub.subentry_type == kind
        }
        names = dict(values.get(key) or {})
        addresses = self._addresses(kind, values)
        prefix = "Zone" if kind == SUBENTRY_ZONE else "Output"
        if user_input is not None:
            names = {}
            for address in addresses:
                text = str(user_input.get(f"{prefix} {address}", "")).strip()
                sub = subentries.get(address)
                if sub is None:
                    if text:
                        names[address] = text
                elif text and text != sub.data.get(CONF_LABEL):
                    # A subentry needs a label, so a blank field keeps it.
                    data = {**sub.data, CONF_LABEL: text}
                    self.hass.config_entries.async_update_subentry(
                        self._entry, sub, data=data, title=f"{address} {text}"
                    )
            _LOGGER.debug("%s saved: %d named", step_id, len(names))
            values[key] = names
            return self.async_create_entry(title="", data=values)
        fields = {}
        for address in addresses:
            sub = subentries.get(address)
            current = sub.data.get(CONF_LABEL) if sub else names.get(address, "")
            fields[
                vol.Optional(f"{prefix} {address}", description={"suggested_value": current})
            ] = str
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(fields),
            description_placeholders={"count": str(len(addresses))},
        )
