"""Shared fixtures for the Home Assistant suites."""

import pytest


@pytest.fixture(autouse=True)
def stub_hub_device(request, monkeypatch):
    """Skip registering the panel device during full-setup tests.

    Those tests run ``async_setup_entry`` without a device registry; the
    registration itself is covered by a test marked ``real_hub_device``.
    """
    if request.node.get_closest_marker("real_hub_device"):
        return
    monkeypatch.setattr(
        "custom_components.honeywell_galaxy._async_register_hub_device",
        lambda hass, entry: "hub-device",
    )


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_hub_device: register the panel device in a real registry"
    )
