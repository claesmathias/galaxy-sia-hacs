"""Minimal stand-in for homeassistant.core, just enough to import the
integration's __init__.py outside of a real Home Assistant runtime."""

from __future__ import annotations


def callback(func):
    return func


class HomeAssistant:
    def __init__(self):
        self.data = {}


class ServiceCall:
    def __init__(self, data=None, service=""):
        self.data = data or {}
        self.service = service


class SupportsResponse:
    ONLY = "only"
