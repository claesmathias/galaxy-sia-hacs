"""SIA Level 4 protocol vectors from known-good byte frames.

The PIN used for login framing is synthetic.
"""

import logging
from datetime import datetime

import pytest

from custom_components.honeywell_galaxy import sia4

FAKE_PIN = "907162"


def test_build_block_matches_known_full_set():
    # Confirmed on the wire: C "SA1*1"
    assert sia4.build_group_command(1, sia4.GROUP_FULL_SET) == bytes.fromhex(
        "4543534131 2a31 c1".replace(" ", "")
    )
    assert sia4.build_group_command(1, sia4.GROUP_PART_SET) == bytes.fromhex(
        "4543534131 2a32 c2".replace(" ", "")
    )
    assert sia4.build_group_command(1, sia4.GROUP_UNSET) == bytes.fromhex(
        "4543534131 2a30 c0".replace(" ", "")
    )


def test_build_read_vectors():
    # X "ZS1"
    assert sia4.build_read(sia4.POLL_ZONE_STATE, extended=True) == bytes.fromhex(
        "43 58 5a5331 dc".replace(" ", "")
    )
    # C "OR1000"
    assert sia4.build_read(sia4.POLL_OUTPUTS, extended=False) == bytes.fromhex(
        "46 43 4f52313030 30 e6".replace(" ", "")
    )


def test_checksum_roundtrip_and_detection():
    block = sia4.build_block(sia4.FN_CONTROL, b"SA92")
    function, data, rest = sia4.parse_block(block)
    assert function == sia4.FN_CONTROL and data == b"SA92" and rest == b""
    corrupt = block[:-1] + bytes((block[-1] ^ 0xFF,))
    with pytest.raises(sia4.SIA4Error):
        sia4.parse_block(corrupt)


def test_parse_block_needs_more_bytes():
    block = sia4.build_block(sia4.FN_EXTENDED, b"ZS1")
    assert sia4.parse_block(block[:4]) is None
    assert sia4.parse_block(b"") is None


def test_parse_block_returns_remainder():
    a = sia4.build_block(sia4.FN_CONTROL, b"SA91")
    b = sia4.build_block(sia4.FN_EXTENDED, b"ZS1")
    function, data, rest = sia4.parse_block(a + b)
    assert data == b"SA91" and rest == b


def test_zone_bitmap_addressing():
    # ZS1 result with byte0=0x04 -> zone 1003; byte1=0x01 -> 1011.
    result = bytes.fromhex("04000000000000000000")
    assert sia4.decode_bitmap(result) == {1003}
    result = bytes.fromhex("00010000000000000000")
    assert sia4.decode_bitmap(result) == {1011}
    # OR1000 = 8c 00 08 -> outputs 1003,1004,1008 and 1024.
    assert sia4.decode_bitmap(bytes.fromhex("8c0008")) == {1003, 1004, 1008, 1024}


def test_group_digits_and_state():
    assert sia4.decode_group_digits(b"333") == [3, 3, 3]
    assert sia4.decode_group_digits(b"033") == [0, 3, 3]
    assert sia4.interpret_group_state(sia4.GROUP_STATE_SET) == (True, False)
    assert sia4.interpret_group_state(sia4.GROUP_STATE_PART_SET) == (True, True)
    assert sia4.interpret_group_state(sia4.GROUP_STATE_READY) == (False, False)


def test_time_encode_decode_vector():
    # TD payload: 0a 1c 1f 0a 07 ea 14 = 2026-10-31 10:28:20.
    payload = bytes.fromhex("0a1c1f0a07ea14")
    assert sia4.decode_td(payload) == (2026, 10, 31, 10, 28, 20)
    when = datetime(2026, 10, 31, 10, 28, 20)
    assert sia4.encode_td(when) == payload
    # Confirmed on the wire: X "TD*" + 7 bytes, checksum 0x2d.
    assert sia4.build_time_write(when) == bytes.fromhex("4a5854442a0a1c1f0a07ea142d")


def test_login_never_in_logs(caplog):
    caplog.set_level(logging.DEBUG)
    block = sia4.build_login(FAKE_PIN)
    assert FAKE_PIN.encode() in block  # the PIN must be on the wire
    assert FAKE_PIN not in caplog.text  # but never logged by building it


def test_login_rejects_non_numeric():
    with pytest.raises(ValueError):
        sia4.build_login("abc")
    with pytest.raises(ValueError):
        sia4.build_group_command(99, 1)
    with pytest.raises(ValueError):
        sia4.build_group_command(1, 9)


def test_new_command_vectors():
    # Reset and forced set for group A1: same block as unset, other value digit.
    assert sia4.build_group_command(1, sia4.GROUP_RESET) == bytes.fromhex("45435341312a33c3")
    assert sia4.build_group_command(1, sia4.GROUP_FORCE_SET)[2:-1] == b"SA1*5"
    assert sia4.build_group_command(27, sia4.GROUP_UNSET)[2:-1] == b"SA27*0"
    assert sia4.build_zone_omit(1003, True)[2:-1] == b"SB1003*1"
    assert sia4.build_zone_omit(1003, False)[2:-1] == b"SB1003*0"
    assert sia4.build_output_function(7, True)[2:-1] == b"OR7*1"
    assert sia4.build_output_function(7, False, 2)[2:-1] == b"OR7*0G2"
    for block in (sia4.build_zone_omit(1003, True), sia4.build_output_function(7, True)):
        assert block[1] == sia4.FN_CONTROL
        assert sia4.parse_block(block)[0] == sia4.FN_CONTROL  # checksum is valid


@pytest.mark.parametrize(
    ("builder", "args"),
    [
        (sia4.build_zone_omit, (999, True)),
        (sia4.build_zone_omit, (4159, True)),
        (sia4.build_output_function, (0, True)),
        (sia4.build_output_function, (101, True)),
        (sia4.build_output_function, (1, True, 33)),
    ],
)
def test_new_commands_reject_out_of_range(builder, args):
    with pytest.raises(ValueError):
        builder(*args)


def test_group_command_table_matches_the_manual():
    # Rows: alarm 0/1/2; columns: state 0 not ready, 1 set, 2 part, 3 ready, 4 locked.
    manual = {
        0: [{5}, {0}, {0}, {1, 2}, set()],
        1: [{5}, {0}, {0}, {1, 2}, {0}],
        2: [{3, 5}, {3, 0}, {3, 0}, {3, 1, 2}, {3}],
    }
    for alarm, row in manual.items():
        for state, allowed in enumerate(row):
            assert sia4.VALID_GROUP_COMMANDS[(alarm, state)] == allowed
            for value in range(6):
                assert sia4.group_command_allowed(alarm, state, value) is (value in allowed)
    # Unknown digits leave the decision to the panel.
    assert sia4.group_command_allowed(None, None, sia4.GROUP_RESET)
    assert sia4.group_command_allowed(0, 9, sia4.GROUP_FULL_SET)


@pytest.mark.parametrize(
    ("mode", "alarm", "state", "key"),
    [
        ("reset", 0, 3, "no_reset_required"),
        ("reset", 1, 1, "no_reset_required"),
        ("disarm", 0, 3, "group_already_unset"),
        ("disarm", 1, 0, "unset_alarm_use_keypad"),
        ("away", 0, 1, "group_already_set"),
        ("home", 0, 0, "group_not_ready"),
        ("force", 0, 3, "group_ready_use_set"),
        ("force", 0, 2, "group_already_set"),
        ("away", 0, 4, "group_time_locked"),
        ("disarm", 2, 4, "group_time_locked"),
    ],
)
def test_refusal_reasons(mode, alarm, state, key):
    from custom_components.honeywell_galaxy.const import EXCEPTION_MESSAGES
    from custom_components.honeywell_galaxy.sia4_runtime import SUPPORTED_MODES, refusal_key

    assert not sia4.group_command_allowed(alarm, state, SUPPORTED_MODES[mode])
    assert refusal_key(mode, alarm, state) == key
    assert key in EXCEPTION_MESSAGES
