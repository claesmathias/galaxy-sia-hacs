"""User-facing errors are translatable and their English text stays in sync."""

import json
import re
from pathlib import Path

import pytest

from custom_components.honeywell_galaxy.const import DOMAIN, EXCEPTION_MESSAGES
from custom_components.honeywell_galaxy.errors import galaxy_error

COMPONENT = Path(__file__).parent.parent / "custom_components" / "honeywell_galaxy"


@pytest.mark.parametrize("file", ["strings.json", "translations/en.json"])
def test_every_message_is_in_the_translations(file):
    exceptions = json.loads((COMPONENT / file).read_text())["exceptions"]
    assert {key: value["message"] for key, value in exceptions.items()} == EXCEPTION_MESSAGES


def test_every_key_in_the_code_exists():
    used = set()
    for module in COMPONENT.glob("*.py"):
        used |= set(re.findall(r'galaxy_error\(\s*"([a-z0-9_]+)"', module.read_text()))
    assert used and used <= set(EXCEPTION_MESSAGES)


def test_error_carries_message_and_translation_key():
    error = galaxy_error("control_needs_sia4")
    assert str(error) == EXCEPTION_MESSAGES["control_needs_sia4"]
    assert (error.translation_domain, error.translation_key) == (DOMAIN, "control_needs_sia4")
