"""Readable activity entries for the SIA Level 3 events the panel reports.

The activity sensors keep a log of these entries. Each one is built when its
event arrives, so the zone name it shows is the name the zone had then.

Only SIA3 reports go into the log: the SIA4 connection polls state and
reports no events.
"""

from __future__ import annotations

from datetime import datetime

from .const import ALARM_CODES, ARM_CODES, DISARM_CODES
from .notifications import category

# Fields every entry has, in display order. Restored entries are read back
# with these keys.
ENTRY_FIELDS = (
    "timestamp",
    "code",
    "description",
    "category",
    "zone",
    "zone_name",
    "group_id",
    "user",
    "text",
    "panel_time",
    "panel_date",
    "account",
    "message",
)

ARMING_CODES = frozenset(ARM_CODES | DISARM_CODES)
ALARMS = frozenset(ALARM_CODES)
MAX_STATE_LENGTH = 255


def group_key(group) -> str | None:
    """Numeric groups 1–32 as the A–Z and G27–G32 keys the entities use."""
    if not group:
        return None
    text = str(group)
    if text.isdigit() and 1 <= int(text) <= 32:
        number = int(text)
        return chr(64 + number) if number <= 26 else f"G{number}"
    return text


def _timestamp(value) -> str | None:
    """The receiver's local time string as an ISO 8601 timestamp with offset."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").astimezone().isoformat()
    except ValueError:
        return str(value)


def _user(value) -> str | None:
    """The user number without the panel's leading zeros (``007`` is ``7``)."""
    if value in (None, ""):
        return None
    text = str(value)
    return str(int(text)) if text.isdigit() else text


def activity_message(entry: dict) -> str:
    """One line for the state: what happened, where and who did it."""
    parts = [entry.get("description") or entry.get("code") or "Event"]
    zone = entry.get("zone")
    if zone is not None:
        name = entry.get("zone_name")
        parts.append(f"zone {zone} {name}" if name else f"zone {zone}")
    if entry.get("group_id"):
        parts.append(f"group {entry['group_id']}")
    if entry.get("user"):
        parts.append(f"user {entry['user']}")
    text = entry.get("text")
    if text and text != entry.get("zone_name"):
        parts.append(f"“{text}”")
    return " · ".join(parts)[:MAX_STATE_LENGTH]


def activity_entry(event: dict, zone_name: str = "") -> dict:
    """Turn one ``GalaxyState.event_log`` item into an activity entry."""
    code = event.get("code") or ""
    entry = {
        "timestamp": _timestamp(event.get("time")),
        "code": code,
        "description": event.get("desc") or "",
        "category": category(code),
        "zone": event.get("zone"),
        "zone_name": zone_name or None,
        "group_id": group_key(event.get("group")),
        "user": _user(event.get("user")),
        # The panel's ASCII block: the zone or user label it sends.
        "text": event.get("ascii") or None,
        "panel_time": event.get("panel_ti"),
        "panel_date": event.get("panel_date"),
        "account": event.get("account") or None,
    }
    entry["message"] = activity_message(entry)
    return entry


def restored_entry(state: str | None, attributes) -> dict | None:
    """An entry read back from a sensor's last state, else None."""
    if not attributes or not attributes.get("code"):
        return None
    entry = {key: attributes.get(key) for key in ENTRY_FIELDS}
    entry["message"] = entry.get("message") or state or activity_message(entry)
    return entry
