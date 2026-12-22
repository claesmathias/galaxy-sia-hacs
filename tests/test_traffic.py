"""The optional panel traffic log (TX/RX): what it writes, and that it never
writes the SIA4 PIN or anything while it is off."""

import asyncio
import logging

import pytest

from custom_components.honeywell_galaxy import sia4, traffic
from custom_components.honeywell_galaxy.sia_server import GalaxySIAServer, GalaxyState
from tests.test_sia4_client import FAKE_PIN
from tests.test_sia_server import _build_block, _find_free_port

TRAFFIC = traffic.LOGGER.name


@pytest.fixture(autouse=True)
def _reset_traffic():
    yield
    traffic._entries.clear()
    traffic.LOGGER.setLevel(logging.NOTSET)


def test_show_prints_commands_as_text_and_binary_results_as_hex():
    assert traffic.show(b"SA92*133") == "SA92*133"
    assert traffic.show(b"ZS301*\x00\x04") == "ZS301*00 04"
    assert traffic.show(b"SA1*3") == "SA1*3"
    assert traffic.show(b"ZS1") == "ZS1"
    assert traffic.show(b"TD*") == "TD*"
    assert traffic.show(b"") == ""


def test_the_option_sets_only_the_traffic_logger_and_resets_it():
    parent = logging.getLogger("custom_components.honeywell_galaxy")
    before = parent.level
    traffic.set_enabled("one", True)
    traffic.set_enabled("two", True)
    assert traffic.LOGGER.level == logging.DEBUG
    traffic.set_enabled("one", False)
    assert traffic.LOGGER.level == logging.DEBUG  # the other entry still logs
    traffic.set_enabled("two", False)
    assert traffic.LOGGER.level == logging.NOTSET
    assert parent.level == before  # Home Assistant's debug setting is untouched


async def _panel(handler):
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def _answer_login_and_reads(reader, writer):
    """A loopback stand-in for the panel: login, then one zone read."""
    buffer = b""
    try:
        while chunk := await reader.read(256):
            buffer += chunk
            while (parsed := sia4.parse_block(buffer)) is not None:
                function, data, buffer = parsed
                if function == sia4.FN_LOGIN:
                    writer.write(sia4.build_block(sia4.FN_LOGIN_REPLY, b"AL4B15"))
                else:
                    writer.write(sia4.build_block(function, data + b"*\x04\x00"))
                await writer.drain()
    finally:
        # Close this side too: since Python 3.12 the server's wait_closed()
        # waits for every connection.
        writer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_sia4_traffic_is_logged_without_the_pin(caplog, enabled):
    server, port = await _panel(_answer_login_and_reads)
    caplog.set_level(logging.DEBUG)
    client = sia4.SIA4Client("127.0.0.1", port, timeout=2)
    client.set_pin(FAKE_PIN)
    client.log_traffic = enabled
    try:
        await client.connect()
        assert await client._read(b"ZS1", extended=True) == b"\x04\x00"
    finally:
        await client.close()
        server.close()
        await server.wait_closed()
    lines = [r.getMessage() for r in caplog.records if r.name == TRAFFIC]
    assert FAKE_PIN not in caplog.text
    if not enabled:
        assert lines == []
        return
    assert lines == [
        "SIA4 TX ? login (PIN hidden)",
        "SIA4 RX @ AL4B15",
        "SIA4 TX X ZS1",
        "SIA4 RX X ZS1*04 00",
    ]


@pytest.mark.asyncio
async def test_sia4_traffic_can_be_switched_on_mid_session(caplog):
    server, port = await _panel(_answer_login_and_reads)
    caplog.set_level(logging.DEBUG)
    client = sia4.SIA4Client("127.0.0.1", port, timeout=2)
    client.set_pin(FAKE_PIN)
    try:
        await client.connect()
        client.log_traffic = True
        await client._read(b"ZS1", extended=True)
    finally:
        await client.close()
        server.close()
        await server.wait_closed()
    lines = [r.getMessage() for r in caplog.records if r.name == TRAFFIC]
    assert lines == ["SIA4 TX X ZS1", "SIA4 RX X ZS1*04 00"]


@pytest.mark.asyncio
async def test_sia4_failed_exchange_is_logged(caplog):
    async def silent(reader, writer):
        await reader.read(256)
        await asyncio.sleep(1)
        writer.close()

    server, port = await _panel(silent)
    caplog.set_level(logging.DEBUG)
    conn = sia4.SIA4Connection("127.0.0.1", port, timeout=0.1)
    conn.log_traffic = True
    try:
        await conn.connect()
        with pytest.raises(sia4.SIA4TimeoutError):
            await conn.exchange(sia4.build_read(b"ZS1", extended=True))
    finally:
        server.close()
        await server.wait_closed()
    lines = [r.getMessage() for r in caplog.records if r.name == TRAFFIC]
    assert lines == ["SIA4 TX X ZS1", "SIA4 RX nothing (SIA4TimeoutError)"]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_sia3_blocks_and_replies_are_logged(caplog, enabled):
    caplog.set_level(logging.DEBUG)
    port = _find_free_port()
    srv = GalaxySIAServer(GalaxyState(), "127.0.0.1", port, _find_free_port())
    srv.log_traffic = enabled
    await srv.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_build_block(0x23, b"543210"))
        writer.write(_build_block(0x4E, b"ti11:46/BA1011"))
        writer.write(_build_block(0x30, b""))
        await writer.drain()
        for _ in range(3):
            await asyncio.wait_for(reader.readexactly(3), timeout=3)
        writer.close()
    finally:
        await srv.stop()
    lines = [r.getMessage() for r in caplog.records if r.name == TRAFFIC]
    if not enabled:
        assert lines == []
        return
    received = [line for line in lines if line.startswith("SIA3 RX")]
    replies = [line for line in lines if line.startswith("SIA3 TX")]
    assert len(received) == 3 and len(replies) == 3
    assert "0x4e 'ti11:46/BA1011'" in received[1]
    assert all(line.endswith(" ack") for line in replies)
