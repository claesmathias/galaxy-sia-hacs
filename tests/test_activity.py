"""Activity entries parsed from SIA3 events."""

from custom_components.honeywell_galaxy.activity import (
    activity_entry,
    group_key,
    restored_entry,
)
from custom_components.honeywell_galaxy.sia_server import GalaxyState, _parse_new_event


def _logged(raw: bytes, ascii_text: str = "", account: str = "012345") -> dict:
    state = GalaxyState()
    state.update_from_event(_parse_new_event(raw), ascii_text, account)
    return state.event_log[-1]


def test_arming_event_is_parsed_into_code_group_user_and_time():
    entry = activity_entry(_logged(b"ti10:28/id007/ri1/CL", "Mathias"))
    assert entry["code"] == "CL"
    assert entry["description"] == "Closing (Arm)"
    assert entry["category"] == "arming"
    assert entry["group_id"] == "A"
    assert entry["user"] == "7"
    assert entry["text"] == "Mathias"
    assert entry["panel_time"] == "10:28"
    assert entry["account"] == "012345"
    assert entry["zone"] is None
    # An ISO timestamp with the local offset, for templates and dashboards.
    assert entry["timestamp"][10] == "T" and entry["timestamp"][-6] in "+-"
    assert entry["message"] == "Closing (Arm) · group A · user 7 · “Mathias”"


def test_zone_alarm_names_the_zone_once():
    entry = activity_entry(_logged(b"ti0851/ri2/BA1011", "Front door"), "Front door")
    assert entry["category"] == "alarm"
    assert entry["zone"] == 1011 and entry["zone_name"] == "Front door"
    assert entry["group_id"] == "B"
    assert entry["message"] == "Burglary Alarm · zone 1011 Front door · group B"


def test_group_keys_match_the_alarm_panel_entities():
    assert group_key("1") == "A"
    assert group_key("26") == "Z"
    assert group_key("27") == "G27"
    assert group_key("A") == "A"
    assert group_key("") is None and group_key(None) is None


def test_long_messages_fit_a_state():
    event = _logged(b"ti0851/BA1011", "x" * 400)
    assert len(activity_entry(event)["message"]) == 255


def test_restored_entry_reads_back_attributes():
    entry = activity_entry(_logged(b"ti10:28/id007/ri1/OP"))
    attributes = {key: value for key, value in entry.items() if key != "message"}
    restored = restored_entry(entry["message"], attributes)
    assert restored == entry
    assert restored_entry("unknown", {}) is None
    assert restored_entry("unknown", None) is None
