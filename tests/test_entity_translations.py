"""Every translated entity name and icon exists, in strings.json and en.json."""

import json
import re
from pathlib import Path

COMPONENT = Path(__file__).parent.parent / "custom_components" / "honeywell_galaxy"
PLATFORMS = ("alarm_control_panel", "binary_sensor", "device_tracker", "sensor", "switch")
KEY = re.compile(r'translation_key(?:\s*=\s*|=)"([a-z0-9_]+)"')


def _used(platform):
    return set(KEY.findall((COMPONENT / f"{platform}.py").read_text()))


def test_every_translation_key_has_a_name():
    strings = json.loads((COMPONENT / "strings.json").read_text())["entity"]
    for platform in PLATFORMS:
        used = _used(platform)
        assert used <= set(strings.get(platform, {})), platform
        assert all(strings[platform][key]["name"] for key in used)


def test_english_translation_matches_strings():
    strings = json.loads((COMPONENT / "strings.json").read_text())
    english = json.loads((COMPONENT / "translations" / "en.json").read_text())
    assert english["entity"] == strings["entity"]


def test_icons_only_reference_known_keys():
    strings = json.loads((COMPONENT / "strings.json").read_text())["entity"]
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]
    for platform, keys in icons.items():
        assert set(keys) <= set(strings[platform]), platform
        assert all(value["default"].startswith("mdi:") for value in keys.values())
