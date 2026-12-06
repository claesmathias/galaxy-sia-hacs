"""SIA4 client behaviour against a scripted in-memory connection."""

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.honeywell_galaxy import sia4

FAKE_PIN = "907162"


class FakeConnection:
    """Answers each request block with a canned reply, like the panel."""

    def __init__(self, host, port, *, timeout=8.0):
        self.connected = False
        self.sent = []

    async def connect(self):
        self.connected = True

    async def close(self):
        self.connected = False

    async def exchange(self, block):
        function, data, _ = sia4.parse_block(block)
        self.sent.append((function, bytes(data)))
        if function == sia4.FN_LOGIN:
            return sia4.FN_LOGIN_REPLY, b"AL4B15"
        command, _ = sia4._split_result(data)
        replies = {
            b"VN": b"FLEX-020  V.3.52",
            b"ZS1": bytes.fromhex("04000000000000000000"),  # zone 1003 open
            b"ZS101": bytes.fromhex("00000000000000000000"),
            b"ZS501": bytes.fromhex("00000000000000000000"),
            b"SA92": b"133",  # A1 set, A2/A3 ready
            b"SA91": b"000",
            b"OR1000": bytes.fromhex("8c0008"),  # outputs 1003/1004/1008/1024
        }
        if command in replies:
            result = replies[command]
            _, data2, _ = sia4.parse_block(sia4.build_block(function, command))
            return function, command + b"*" + result
        if command == b"SA1":
            return sia4.FN_ACK, b""  # group write acknowledged
        if command == b"TD" and sia4.STAR in data:
            return sia4.FN_EXTENDED, data  # TD write echoed
        raise AssertionError(f"unexpected request {command!r}")


@pytest.mark.asyncio
async def test_connect_login_and_poll():
    client = sia4.SIA4Client("panel.test", 10005, connection_factory=FakeConnection)
    client.set_pin(FAKE_PIN)
    await client.connect()
    assert client.connected
    assert await client.read_version() == "FLEX-020  V.3.52"
    snap = await client.poll(zone_alarm=True, zone_omit=True)
    assert snap.zones_open == {1003}
    assert snap.group_state == [1, 3, 3]
    assert snap.outputs_on == {1003, 1004, 1008, 1024}
    await client.close()
    assert not client.connected


@pytest.mark.asyncio
async def test_group_command_acknowledged():
    client = sia4.SIA4Client("panel.test", 10005, connection_factory=FakeConnection)
    client.set_pin(FAKE_PIN)
    await client.connect()
    await client.group_command(1, sia4.GROUP_FULL_SET)
    # The last request sent must be the confirmed C "SA1*1".
    function, data = client._conn.sent[-1]
    assert function == sia4.FN_CONTROL and data == b"SA1*1"


@pytest.mark.asyncio
async def test_login_rejected_raises():
    class Reject(FakeConnection):
        async def exchange(self, block):
            function, data, _ = sia4.parse_block(block)
            return sia4.FN_CONTROL, b"nope"  # not a login reply

    client = sia4.SIA4Client("panel.test", 10005, connection_factory=Reject)
    client.set_pin(FAKE_PIN)
    with pytest.raises(sia4.SIA4RejectError):
        await client.connect()


@pytest.mark.asyncio
async def test_connection_logging_never_leaks_pin(caplog):
    """The real exchange() layer logs the login block without its PIN bytes."""
    caplog.set_level(logging.DEBUG)
    login = sia4.build_login(FAKE_PIN)
    reply = sia4.build_block(sia4.FN_LOGIN_REPLY, b"AL4B15")
    conn = sia4.SIA4Connection("panel.test", 10005)
    conn._writer = MagicMock(write=MagicMock(), drain=AsyncMock(), is_closing=lambda: False)
    conn._reader = AsyncMock(read=AsyncMock(side_effect=[reply, b""]))
    function, data = await conn.exchange(login)
    assert function == sia4.FN_LOGIN_REPLY and data == b"AL4B15"
    # The PIN is on the wire but must not appear in any log output.
    assert FAKE_PIN.encode() in conn._writer.write.call_args.args[0]
    assert FAKE_PIN not in caplog.text
    assert FAKE_PIN.encode().hex() not in caplog.text
    assert " ".join(f"{b:02x}" for b in FAKE_PIN.encode()) not in caplog.text


@pytest.mark.asyncio
async def test_client_connect_logging_redacts_pin(caplog):
    caplog.set_level(logging.DEBUG)
    client = sia4.SIA4Client("panel.test", 10005, connection_factory=FakeConnection)
    client.set_pin(FAKE_PIN)
    await client.connect()
    await client.poll(zone_alarm=True, zone_omit=True)
    await client.group_command(1, sia4.GROUP_FULL_SET)
    assert "PIN redacted" in caplog.text
    assert FAKE_PIN not in caplog.text
