"""Minimal stand-in for homeassistant.exceptions, just enough to import the
integration's __init__.py outside of a real Home Assistant runtime."""

from __future__ import annotations


class HomeAssistantError(Exception):
    def __init__(
        self, *args, translation_domain=None, translation_key=None, translation_placeholders=None
    ):
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders


class ServiceValidationError(HomeAssistantError):
    pass


class ConfigEntryNotReady(HomeAssistantError):
    pass


class ConfigEntryAuthFailed(HomeAssistantError):
    pass
