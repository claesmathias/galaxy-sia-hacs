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
            b"ZS201": bytes.fromhex("04000000000000000000"),  # zone 1003 open
            b"ZS301": bytes.fromhex("00000000000000000000"),
            b"ZS701": bytes.fromhex("00000000000000000000"),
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


class ScriptedConnection(FakeConnection):
    """FakeConnection with per-command overrides: (function, data) replies."""

    overrides: dict = {}

    async def exchange(self, block):
        function, data, _ = sia4.parse_block(block)
        command, _ = sia4._split_result(data)
        if command in self.overrides:
            self.sent.append((function, bytes(data)))
            return self.overrides[command]
        return await super().exchange(block)


async def _client(overrides):
    ScriptedConnection.overrides = overrides
    client = sia4.SIA4Client("panel.test", 10005, connection_factory=ScriptedConnection)
    client.set_pin(FAKE_PIN)
    await client.connect()
    return client


@pytest.mark.asyncio
async def test_alternate_acknowledge_and_reject_blocks():
    client = await _client({b"SA1": (sia4.FN_ALT_ACK, b""), b"SA2": (sia4.FN_ALT_REJECT, b"")})
    await client.group_command(1, sia4.GROUP_RESET)
    with pytest.raises(sia4.SIA4RejectError):
        await client.group_command(2, sia4.GROUP_RESET)


@pytest.mark.asyncio
async def test_poll_reads_true_open_and_tamper():
    client = await _client(
        {
            b"ZS301": (sia4.FN_EXTENDED, b"ZS301*" + bytes.fromhex("0001")),
            b"ZS701": (sia4.FN_EXTENDED, b"ZS701*" + bytes.fromhex("0002")),
        }
    )
    snap = await client.poll(
        zone_alarm=True, zone_omit=True, zone_true_open=True, zone_tamper=True, zone_fault=True
    )
    assert snap.zones_true_open == {1003}
    assert snap.zone_tamper == {1011}
    assert snap.zone_fault == {1012}


@pytest.mark.asyncio
async def test_refused_optional_read_is_skipped_from_then_on():
    client = await _client({b"ZS201": (sia4.FN_REJECT, b"")})
    snap = await client.poll(zone_alarm=True, zone_omit=True, zone_true_open=True, zone_tamper=True)
    assert snap.zones_true_open is None  # falls back to ZS1
    assert snap.zones_open == {1003} and snap.zone_tamper == set()
    assert client.unsupported_reads == {b"ZS201"}
    sent = len(client._conn.sent)
    await client.poll(zone_alarm=True, zone_omit=True, zone_true_open=True, zone_tamper=True)
    assert all(data != b"ZS201" for _, data in client._conn.sent[sent:])


@pytest.mark.asyncio
async def test_unanswered_optional_read_drops_the_session_once():
    class Timeout(ScriptedConnection):
        async def exchange(self, block):
            if sia4.parse_block(block)[1] == b"ZS301":
                raise sia4.SIA4TimeoutError("SIA4 read timed out")
            return await super().exchange(block)

    ScriptedConnection.overrides = {}
    client = sia4.SIA4Client("panel.test", 10005, connection_factory=Timeout)
    client.set_pin(FAKE_PIN)
    await client.connect()
    with pytest.raises(sia4.SIA4TimeoutError):
        await client.poll(zone_alarm=False, zone_omit=False, zone_tamper=True)
    snap = await client.poll(zone_alarm=False, zone_omit=False, zone_tamper=True)
    assert snap.zone_tamper is None


@pytest.mark.asyncio
async def test_zone_omit_and_output_function_writes():
    client = await _client(
        {
            b"SB1003": (sia4.FN_ACK, b""),
            b"OR7": (sia4.FN_ACK, b""),
            b"SB1004": (sia4.FN_REJECT, b""),
        }
    )
    await client.zone_omit(1003, True)
    await client.output_function(7, True, 2)
    assert [data for _, data in client._conn.sent[-2:]] == [b"SB1003*1", b"OR7*1G2"]
    with pytest.raises(sia4.SIA4RejectError):
        await client.zone_omit(1004, False)
