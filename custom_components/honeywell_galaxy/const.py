"""Constants and small shared helpers for the Galaxy SIA integration."""

from .sia_event_codes import SIA_EVENT_CODES as SIA_EVENT_CODES  # re-exported

DOMAIN = "honeywell_galaxy"
MANUFACTURER = "Honeywell"
MODEL = "Galaxy Flex"

# Config entry keys
CONF_LISTEN_IP = "listen_ip"
CONF_EVENT_PORT = "event_port"
CONF_HEARTBEAT_PORT = "heartbeat_port"
CONF_PANEL_IP = "panel_ip"

# Defaults
DEFAULT_LISTEN_IP = "0.0.0.0"
DEFAULT_EVENT_PORT = 10000
DEFAULT_HEARTBEAT_PORT = 10001


# Service names
SERVICE_ARM_AWAY = "arm_away"
SERVICE_ARM_HOME = "arm_home"
SERVICE_DISARM = "disarm"

# SIA3 receiver block function codes (see sia_server)
CMD_ACCOUNT_ID = 0x23
CMD_NEW_EVENT = 0x4E
CMD_OLD_EVENT = 0x4F
CMD_ASCII = 0x41
CMD_END_OF_DATA = 0x30
CMD_ACK = 0x38
CMD_REJECT = 0x39

# SIA3 event codes that drive group, zone and panel state in GalaxyState.
# CG is a part set; the others are full sets.
# Event code meanings follow the Galaxy Flex installer manual, appendix B.
# CA is an automatic (timed) full set. OR is a system reset after an alarm,
# not an unset, so it does not change the set state.
ARM_CODES = {"CL", "CA", "CP", "CS", "CG"}
DISARM_CODES = {"OP", "OA", "OQ", "OS", "OG"}
ALARM_CODES = {"BA", "BV", "FA", "PA", "HA", "ZA", "TA", "WA", "GA", "BF", "BL"}
RESTORE_CODES = {"BR", "FR", "PR", "HR", "ZR", "TR", "WR", "GR", "BH"}
# Galaxy zone-type letters: B burglary, F fire, G gas, H hold-up, K heat,
# M medical, P panic, Q emergency, S sprinkler, W water, Z other.
_ZONE_TYPES = "BFGHKMPQSWZ"
# xT/xJ: low or high resistance on a zone and its restore. AT/AR mains, YT/YR
# battery and XT/XR RF battery zones. IA/IR: a Fault zone (function 44).
# YP: a PSU fault (function 43). CI is kept from the SIA code library.
TROUBLE_CODES = {f"{t}T" for t in _ZONE_TYPES} | {"AT", "YT", "XT", "IA", "YP", "CI"}
TROUBLE_RESTORE_CODES = {f"{t}J" for t in _ZONE_TYPES} | {"AR", "YR", "XR", "IR", "YQ"}
# xB: zone omitted; xU: un-omitted (after re-arm). ZO is kept for older panels.
OMIT_CODES = {f"{t}B" for t in _ZONE_TYPES} | {"ZO"}
UNOMIT_CODES = {f"{t}U" for t in _ZONE_TYPES}

# IBM CP437 overrides used by Galaxy panels (Nordic variants)
CP437_OVERRIDES: dict[int, str] = {
    0xE9: "Ø",
    0xED: "ø",
    0x99: "Ö",
    0x9A: "Ü",
    0x84: "ä",
    0x94: "ö",
    0x81: "ü",
    0x8E: "Ä",
}

# Passive SIA3 receiver (events and IP-check heartbeats).
CONF_SIA_ENABLED = "sia_enabled"

# SIA Level 4 control (TCP 10005) — confirmed plaintext DC-03 block protocol.
CONF_SIA4_ENABLED = "sia4_enabled"
CONF_SIA4_PIN = "sia4_pin"
CONF_SIA4_PORT = "sia4_port"
CONF_SIA4_INTERVAL = "sia4_interval"
CONF_SIA4_ZONE_ALARM = "sia4_zone_alarm"
CONF_SIA4_ZONE_OMIT = "sia4_zone_omit"
CONF_SIA4_ZONE_OPEN = "sia4_zone_open"
CONF_SIA4_ZONE_TAMPER = "sia4_zone_tamper"
CONF_SIA4_ZONE_FAULT = "sia4_zone_fault"
CONF_SIA4_EXTRA_COMMANDS = "sia4_extra_commands"
# Log every block to and from the panel (troubleshooting; off by default).
CONF_LOG_TRAFFIC = "log_traffic"
CONF_SIA4_TIME_SYNC = "sia4_time_sync"
CONF_SIA4_TIME_SYNC_INTERVAL = "sia4_time_sync_interval"
CONF_SIA4_TIME_TOLERANCE = "sia4_time_tolerance"
DEFAULT_SIA4_PORT = 10005
DEFAULT_SIA4_INTERVAL = 2
DEFAULT_SIA4_TIME_SYNC_INTERVAL = 3600
DEFAULT_SIA4_TIME_TOLERANCE = 30


def group_id(index: int) -> str:
    """Map a zero-based group index to its entity key: A–Z, then G27–G32."""
    return chr(65 + index) if index < 26 else f"G{index + 1}"


def group_index(gid) -> int:
    """Inverse of :func:`group_id`; raises ValueError for anything else."""
    gid = str(gid).upper()
    if len(gid) == 1 and "A" <= gid <= "Z":
        return ord(gid) - 65
    if gid.startswith("G") and gid[1:].isdigit() and 27 <= int(gid[1:]) <= 32:
        return int(gid[1:]) - 1
    raise ValueError("Group must be A–Z or G27–G32")


def receiver_enabled(values) -> bool:
    """Whether the passive SIA3 receiver runs."""
    return bool(values.get(CONF_SIA_ENABLED, False))


def sia4_enabled(values) -> bool:
    """Whether SIA4 control runs: switched on and with a PIN stored."""
    return bool(values.get(CONF_SIA4_ENABLED) and values.get(CONF_SIA4_PIN))


# ── Panel device identifier ─────────────────────────────────────────────────
CONF_TRANSPORT = "transport"
CONF_ACCOUNT = "account"


def device_identifier(entry):
    """The panel device's identifier.

    Entries that store an SIA ``account`` (and no non-SIA ``transport``) keep
    their device under that account; every other entry, including new ones,
    uses the entry id.
    """
    if entry.data.get(CONF_TRANSPORT, "sia") != "sia":
        return entry.entry_id
    return entry.data.get(CONF_ACCOUNT) or entry.entry_id


# ── Configured zones and outputs (config subentries) ─────────────────────────
# Zones and outputs the panel reports appear with default labels; a subentry
# adds a label, function, module and polarity to one of them.
SUBENTRY_ZONE = "zone"
SUBENTRY_OUTPUT = "output"
CONF_ADDRESS = "address"
CONF_LABEL = "label"
CONF_FUNCTION = "function"
CONF_MODULE = "module"
CONF_POLARITY = "polarity"

# Galaxy Flex zone types (installer manual). Users may also type their own.
ZONE_FUNCTIONS = (
    "Final",
    "Exit",
    "Intruder",
    "24 Hours",
    "Security",
    "Duress",
    "Entry",
    "Push Set",
    "Keyswitch",
    "Secure Final",
    "Part Final",
    "Part Entry",
    "PA",
    "PA Silent",
    "PA Delay",
    "PA Delay Silent",
    "Link",
    "Spare",
    "Fire",
    "Tamper",
    "Bell Tamper",
    "Beam Pair",
    "Battery Low",
    "Mains Fail",
    "Line Fail",
    "Log",
    "Remote Access",
    "Exit Terminator",
    "Vibration",
    "Lock Set",
    "Masking",
    "Custom A",
    "Custom B",
    "Custom C",
    "Custom D",
)
# Galaxy Flex output functions (installer manual). Users may also type their own.
OUTPUT_FUNCTIONS = (
    "Bells",
    "Strobe",
    "PA",
    "Intruder",
    "Fire",
    "Set",
    "Part Set",
    "Ready",
    "Zone Omit",
    "Confirm",
    "E/E Horn",
    "Fault",
    "Tamper",
    "Mains Fail",
    "Battery Low",
    "Line Fail",
    "Spare",
)
MODULES = ("Panel", "RIO 01", "RIO 02", "Keypad", "Power RIO", "RF Portal")
POLARITIES = ("POS", "NEG")


def zone_config(entry) -> dict[int, dict]:
    """Configured zones keyed by address, each with its subentry id."""
    return {
        int(sub.data[CONF_ADDRESS]): {**sub.data, "subentry_id": sub.subentry_id}
        for sub in getattr(entry, "subentries", {}).values()
        if sub.subentry_type == SUBENTRY_ZONE
    }


def output_config(entry) -> dict[str, dict]:
    """Configured outputs keyed by address text, each with its subentry id."""
    return {
        str(sub.data[CONF_ADDRESS]): {**sub.data, "subentry_id": sub.subentry_id}
        for sub in getattr(entry, "subentries", {}).values()
        if sub.subentry_type == SUBENTRY_OUTPUT
    }


# Panel model chosen at setup; it pre-creates every zone and output address
# the model can have. "none" keeps only configured and panel-reported points.
CONF_MODEL = "model"
MODEL_NONE = "none"
# Model → (name, expansion RIOs). Datasheet HSG-Flex-08-EN (Feb 2015): 12
# onboard zones and 3 onboard switched outputs, plus 8 zones and 4 outputs per
# expansion RIO and 8 outputs on the optional trigger module — FX020 20 zones /
# 15 outputs, FX050 52 / 31, FX100 100 / 55. Addressing (installer manual V3,
# printed pp. 15–16): onboard inputs 1–4 are RIO 00 (1001–1004), inputs 5–12
# RIO 01 (1011–1018); expansion RIOs follow from RIO 02 on line 1.
PANEL_MODELS = {
    "flex_20": ("Galaxy Flex 20", 1),
    "flex_50": ("Galaxy Flex 50", 5),
    "flex_100": ("Galaxy Flex 100", 11),
}
# Names typed in the options, by address, for points without a subentry.
CONF_ZONE_NAMES = "zone_names"
CONF_OUTPUT_NAMES = "output_names"


def _expansion_rios(model):
    return range(2, 2 + PANEL_MODELS[model][1])


def model_zone_addresses(model) -> set[int]:
    if model not in PANEL_MODELS:
        return set()
    onboard = {1001, 1002, 1003, 1004, *range(1011, 1019)}
    return onboard | {
        1000 + rio * 10 + position for rio in _expansion_rios(model) for position in range(1, 9)
    }


def model_output_addresses(model) -> set[str]:
    """Onboard 1001–1003, four per expansion RIO, and trigger module 0001–0008.

    The trigger-module addresses follow the panel printout's 000n notation.
    Keypad outputs (*nn) depend on the installed keypads and are not included.
    """
    if model not in PANEL_MODELS:
        return set()
    rio_outputs = {
        str(1000 + rio * 10 + position)
        for rio in _expansion_rios(model)
        for position in range(1, 5)
    }
    return {"1001", "1002", "1003"} | rio_outputs | {f"000{n}" for n in range(1, 9)}


def output_bitmap_address(address: str) -> int | None:
    """The SIA4 OR1000 position for an output, or None if it isn't polled.

    OR1000 covers line 1, RIOs 00–02 (addresses 1001–1028). Keypad (`*nn`) and
    other addresses have no polled state.
    """
    text = str(address).strip()
    if len(text) == 4 and text.isdigit():
        line, rio, position = int(text[0]), int(text[1:3]), int(text[3])
        if line == 1 and rio <= 2 and 1 <= position <= 8:
            return int(text)
    return None


# Optional SIA3 account allow-list ("012345, 678901"); empty accepts all reports.
CONF_ACCOUNT_FILTER = "account_filter"


def effective_account_filter(values) -> str:
    """The account filter text in effect for an entry's merged data/options."""
    return str(values.get(CONF_ACCOUNT_FILTER) or "").strip()


# SIA level 3 notification preferences (local HA delivery).
CONF_NOTIFICATIONS_ENABLED = "notifications_enabled"
CONF_NOTIFY_SERVICES = "notify_services"
CONF_NOTIFY_CATEGORIES = "notify_categories"
CONF_NOTIFY_CODES = "notify_codes"
CONF_NOTIFY_TITLE = "notify_title"
EVENT_SIA = "honeywell_galaxy_sia_event"
NOTIFY_CATEGORIES = ("alarm", "restore", "trouble", "arming", "system")

CONF_SITE_NAME = "site_name"
CONF_IP_CHECK_ENABLED = "ip_check_enabled"
CONF_NOTIFY_PRIORITY = "notify_priority"
CONF_NOTIFY_DEFAULT_PRIORITY = "notify_default_priority"
CONF_NOTIFY_CRITICAL = "notify_critical"
PRIORITY_LABELS = {1: "Very low", 2: "Low", 3: "Normal", 4: "High", 5: "Urgent"}
DEFAULT_PRIORITY_CODES = {
    1: "",
    2: "RX RP TS TE",
    3: "CL OP CA OA BC OR OG CG",
    4: "AR XR",
    5: "BA BV TA FA PA AT XT",
}

CONF_NOTIFY_DEVICE_MODE = "notify_device_mode"
CONF_NOTIFY_DEVICES = "notify_devices"
CONF_NOTIFY_RETRIES = "notify_retries"
CONF_WATCHDOG_ENABLED = "watchdog_enabled"
CONF_WATCHDOG_THRESHOLD = "watchdog_threshold"
CONF_WATCHDOG_NOTIFY = "watchdog_notify"
CONF_EVENT_HEARTBEAT_ENABLED = "event_heartbeat_enabled"

# User-facing error messages by translation key. The same English text is in
# strings.json and translations/en.json under "exceptions"; Home Assistant
# shows the translation for the user's language. See errors.galaxy_error.
EXCEPTION_MESSAGES = {
    "setup_failed": "Could not initialize the Galaxy SIA connections; check the settings",
    "unknown_entry": "Select a configured Galaxy SIA entry_id",
    "entry_not_loaded": "The Galaxy panel entry is not loaded; check it on the integration page",
    "night_set_sia4": "Night setting has no SIA4 command; use the panel keypad",
    "sia4_mode_unsupported": "Night setting has no SIA4 command; use the panel keypad",
    "sia4_command_unconfirmed": (
        "Panel did not confirm the SIA4 command; check the panel and connection"
    ),
    "sia4_not_connected": (
        "Not connected to the panel over SIA4; the command was not sent. The "
        "integration keeps reconnecting"
    ),
    "control_needs_sia4": "Enable SIA Level 4 control in the integration options to arm or unset",
    "omit_use_keypad": (
        "Omitting zones over SIA4 is off; turn on the extra SIA4 commands in the "
        "integration options, or use the panel keypad"
    ),
    "sia4_command_refused": "The panel refused the command; check the keypad display",
    "reset_refused": (
        "The panel refused the reset. Restore any tamper first, and check that Engineer "
        "Access 48.2 is set to Full SIA access"
    ),
    "omit_refused": "The panel refused to omit or restore the zone; check the zone's Omit setting",
    "extra_commands_off": (
        "Forced set, zone omit and output functions are off; turn on the extra SIA4 "
        "commands in the integration options"
    ),
    "no_reset_required": "The group does not need a reset",
    "group_already_unset": "The group is already unset",
    "unset_alarm_use_keypad": (
        "The group is already unset; silence the alarm with a user code at the panel keypad"
    ),
    "group_already_set": "The group is already set",
    "group_not_ready": (
        "The group is not ready to set: close or omit the open zones, or use forced set"
    ),
    "group_ready_use_set": "The group is ready; use full or part set instead of forced set",
    "group_time_locked": "The group is time locked; the panel accepts no command now",
    "invalid_group": "Group must be a letter A–Z, or G27–G32",
}

SERVICE_RESET = "reset"
SERVICE_FORCE_ARM = "force_arm"
SERVICE_SET_OUTPUT_FUNCTION = "set_output_function"
