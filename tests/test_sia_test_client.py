"""Exercise the standalone sender against a loopback Galaxy receiver."""

import asyncio

import pytest

from custom_components.honeywell_galaxy.sia_server import GalaxySIAServer, GalaxyState
from tools.sia_test_client import (
    build_event_sequence,
    main,
    parse_response,
    receive_frame,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments, code",
    [
        (["--send-sample"], "RX"),
        (["--send-info"], "RX"),
        (["--new-event", "ti12:34/ri01/BA1001", "--ascii", "TEST door"], "BA"),
        (["--old-event", "ti12:35/ri01/id007/OP"], "OP"),
    ],
)
async def test_client_receives_acks_and_commits_events(arguments, code):
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account="012345", heartbeat_enabled=False)
    await server.start()
    port = server._event_srv.sockets[0].getsockname()[1]
    try:
        result = await asyncio.to_thread(
            main,
            [
                "--port",
                str(port),
                "--account-id",
                "012345",
                "--delay",
                "0",
                "--quiet",
                *arguments,
            ],
        )
        assert result == 0
        assert len(state.event_log) == 1
        assert state.event_log[0]["code"] == code
        assert state.event_log[0]["account"] == "012345"
        if code == "RX":
            assert state.event_log[0]["ascii"] == "INFO - Manual test notification"
            assert state.event_log[0]["is_alarm"] is False
            assert state.event_log[0]["panel_ti"] is not None
            assert len(state.event_log[0]["panel_ti"]) == 8
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_client_reports_rejected_account_without_updating_state():
    state = GalaxyState()
    server = GalaxySIAServer(state, "127.0.0.1", 0, 0, account="012345", heartbeat_enabled=False)
    await server.start()
    port = server._event_srv.sockets[0].getsockname()[1]
    try:
        assert (
            await asyncio.to_thread(
                main,
                [
                    "--port",
                    str(port),
                    "--account-id",
                    "999999",
                    "--send-sample",
                    "--delay",
                    "0",
                ],
            )
            == 1
        )
        assert not state.event_log
    finally:
        await server.stop()


def test_response_reader_handles_split_tcp_frame():
    class FragmentedSocket:
        chunks = iter([b"\x40", b"\x38", b"\x87"])

        def recv(self, size):
            return next(self.chunks)

    assert parse_response(receive_frame(FragmentedSocket())) == "ACKNOWLEDGE"


@pytest.mark.parametrize("account", ["123", "123456789", "abcd", "１２３４"])
def test_account_validation(account):
    with pytest.raises(ValueError):
        build_event_sequence(account, "RP", "OLD_EVENT", None)


def test_rejects_oversized_payload_and_conflicting_modes():
    with pytest.raises(ValueError):
        build_event_sequence("012345", "RP", "OLD_EVENT", "X" * 192)
    with pytest.raises(SystemExit):
        main(["--account-id", "012345", "--send-sample", "--new-event", "BA1001"])
