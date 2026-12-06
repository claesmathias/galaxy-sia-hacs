"""
tests/conftest.py
=================
Shared pytest configuration for the Honeywell Galaxy test suite.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "stubs"))


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "live: marks tests that require a real Galaxy panel "
        "(skipped unless GALAXY_PANEL_IP env var is set)",
    )
