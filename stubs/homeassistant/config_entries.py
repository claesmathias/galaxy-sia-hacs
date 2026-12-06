"""Minimal stand-in for homeassistant.config_entries, just enough to import
the integration's __init__.py outside of a real Home Assistant runtime."""

from __future__ import annotations

from enum import Enum


class ConfigEntryState(Enum):
    LOADED = "loaded"
    NOT_LOADED = "not_loaded"


class ConfigEntry:
    def __init__(self, data=None, options=None, entry_id="test"):
        self.data = data or {}
        self.options = options or {}
        self.entry_id = entry_id

    def async_on_unload(self, func):
        pass

    def add_update_listener(self, func):
        return func
