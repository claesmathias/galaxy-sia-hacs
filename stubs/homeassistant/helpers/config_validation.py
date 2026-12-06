"""Minimal stand-in for homeassistant.helpers.config_validation, just enough
to import the integration's __init__.py outside of a real Home Assistant
runtime."""

from __future__ import annotations


def string(value):
    return str(value)


def config_entry_only_config_schema(domain):
    return lambda config: config
