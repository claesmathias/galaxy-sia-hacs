"""Translated errors for actions, entities and setup.

``galaxy_error`` builds an exception carrying both the English message (for
logs and tracebacks) and a translation key, so the Home Assistant frontend
shows the message in the user's language.
"""

from __future__ import annotations

from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, EXCEPTION_MESSAGES


def galaxy_error(key: str, error: type[HomeAssistantError] = HomeAssistantError):
    """An ``error`` for ``key`` in :data:`.const.EXCEPTION_MESSAGES`."""
    return error(EXCEPTION_MESSAGES[key], translation_domain=DOMAIN, translation_key=key)
