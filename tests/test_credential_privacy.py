"""Synthetic credentials must never appear in logs or connection-error results."""

import logging
from unittest.mock import AsyncMock

import pytest

from custom_components.honeywell_galaxy import sia4

# Deliberately fake credentials, unrelated to any configured panel.
FAKE_PIN = "907162"
FAKE_PASSWORD = "synthetic-password"


def assert_no_credentials(text):
    for secret in (FAKE_PIN, FAKE_PASSWORD):
        raw = secret.encode()
        assert secret not in text
        assert raw.hex() not in text
        assert " ".join(f"{byte:02x}" for byte in raw) not in text


@pytest.mark.asyncio
async def test_sia4_connection_exception_does_not_echo_request(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    message = f"request failed: {FAKE_PIN} {FAKE_PIN.encode().hex()} {FAKE_PASSWORD}"
    monkeypatch.setattr(sia4.asyncio, "open_connection", AsyncMock(side_effect=OSError(message)))
    connection = sia4.SIA4Connection("panel.test", 10005)
    with pytest.raises(sia4.SIA4Error) as exc:
        await connection.connect()
    assert exc.value.__cause__ is None
    assert_no_credentials(str(exc.value) + caplog.text)
