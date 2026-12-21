"""Offline Home Assistant tests for the SIA Level 4 control path.

A scripted in-memory connection stands in for the panel; nothing contacts a
real alarm. Loopback-only sockets are enforced by the shared conftest.
"""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import HomeAssistant
from test_integration import device_fields

from custom_components.honeywell_galaxy import async_setup_entry, async_unload_entry, sia4
from custom_components.honeywell_galaxy.config_flow import GalaxySIAOptionsFlow
from custom_components.honeywell_galaxy.const import (
    CONF_ACCOUNT_FILTER,
    CONF_PANEL_IP,
    CONF_SIA_ENABLED,
    DOMAIN,
)

FAKE_PIN = "907162"


class FakeSIA4Connection:
    """Answers each request like the panel, for offline setup tests."""

    instances = []

    def __init__(self, host, port, *, timeout=8.0):
        self.connected = False
        self.writes = []
        FakeSIA4Connection.instances.append(self)

    async def connect(self):
        self.connected = True

    async def close(self):
        self.connected = False

    async def exchange(self, block):
        function, data, _ = sia4.parse_block(block)
        if function == sia4.FN_LOGIN:
            return sia4.FN_LOGIN_REPLY, b"AL4B15"
        command, _ = sia4._split_result(data)
        replies = {
            b"VN": b"FLEX-020  V.3.52",
            b"ZS1": bytes.fromhex("04000000000000000000"),
            b"ZS101": bytes.fromhex("00000000000000000000"),
            b"ZS501": bytes.fromhex("00000000000000000000"),
            b"ZS201": bytes.fromhex("04000000000000000000"),  # zone 1003 open
            b"ZS301": bytes.fromhex("00000000000000000000"),
            b"ZS701": bytes.fromhex("00000000000000000000"),
            b"SA92": b"133",
            b"SA91": b"000",
            b"OR1000": bytes.fromhex("8c0008"),
        }
        if command in replies:
            return function, command + b"*" + replies[command]
        if command[:2] in (b"SA", b"SB", b"OR") and sia4.STAR in data:
            self.writes.append(bytes(data))
            return sia4.FN_ACK, b""
        raise AssertionError(f"unexpected {command!r}")


def sia4_entry():
    return ConfigEntry(
        domain=DOMAIN,
        title="Galaxy",
        data={
            CONF_PANEL_IP: "panel.test",
            CONF_SIA_ENABLED: True,
            CONF_ACCOUNT_FILTER: "123456",
        },
        options={
            "sia4_enabled": True,
            "sia4_pin": FAKE_PIN,
            "sia4_interval": 1,
        },
        source="user",
        version=1,
        minor_version=1,
        unique_id="panel.test",
        discovery_keys={},
        subentries_data=[
            {
                "subentry_type": "zone",
                "title": "1003 SALON",
                "unique_id": "zone_1003",
                "data": {
                    "address": 1003,
                    "label": "SALON",
                    "function": "Intruder",
                    "module": "Panel",
                },
            },
            {
                "subentry_type": "output",
                "title": "1002 Strobe",
                "unique_id": "output_1002",
                "data": {
                    "address": "1002",
                    "label": "Strobe",
                    "function": "Strobe",
                    "module": "Panel",
                    "polarity": "POS",
                },
            },
        ],
    )


@pytest.mark.asyncio
async def test_sia4_setup_polls_and_populates_state(tmp_path):
    FakeSIA4Connection.instances.clear()
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    entry = sia4_entry()
    hass.config_entries._entries[entry.entry_id] = entry
    with (
        patch(
            "custom_components.honeywell_galaxy.sia4.SIA4Connection",
            FakeSIA4Connection,
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
        patch.object(
            hass.config_entries,
            "async_unload_platforms",
            new=AsyncMock(return_value=True),
        ),
    ):
        assert await async_setup_entry(hass, entry)
        runtime = entry.runtime_data.sia4
        state = entry.runtime_data.state
        # Let the background poller run at least one cycle.
        for _ in range(50):
            await asyncio.sleep(0.02)
            if state.groups and runtime.available:
                break
        assert runtime.available
        assert state.groups["A"].armed and not state.groups["A"].part_set
        assert state.groups["B"].armed is False  # digit 3 = ready
        assert 1003 in state.zones and state.zones[1003].open  # configured and reported
        assert state.zone_addresses() == {1003}
        # Configured output 1002 plus outputs the poll reported on (8c 00 08).
        assert state.output_addresses() == {"1002", "1003", "1004", "1008", "1024"}
        assert state.sia4_outputs.get(1024) is True
        assert runtime.version == "FLEX-020  V.3.52"
        # Arming goes over SIA4, checked against the group command table first:
        # A is set, so only unset is sent; B is ready to set.
        from custom_components.honeywell_galaxy.sia4_runtime import SIA4CommandNotAllowed

        with pytest.raises(SIA4CommandNotAllowed) as refused:
            await runtime.set_alarm("A", "home")
        assert refused.value.key == "group_already_set"
        await runtime.set_alarm("B", "home")
        await runtime.set_alarm("A", "disarm")
        assert FakeSIA4Connection.instances[-1].writes == [b"SA2*2", b"SA1*0"]
        assert await async_unload_entry(hass, entry)
    await hass.async_stop()


@pytest.mark.asyncio
async def test_sia4_options_step_stores_pin(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    entry = ConfigEntry(
        domain=DOMAIN,
        title="Galaxy",
        data={CONF_PANEL_IP: "panel.test", CONF_SIA_ENABLED: True, CONF_ACCOUNT_FILTER: "123456"},
        options={},
        source="user",
        version=1,
        minor_version=1,
        unique_id="panel.test",
        discovery_keys={},
        subentries_data=[],
    )
    flow = GalaxySIAOptionsFlow(entry)
    flow.hass = hass
    # Invalid PIN is rejected.
    form = await flow.async_step_sia4({"sia4_enabled": True, "sia4_pin": "abc", "sia4_port": 10005})
    assert form["type"] == "form" and "sia4_pin" in form["errors"]
    # Valid PIN is stored in options.
    result = await flow.async_step_sia4(
        {"sia4_enabled": True, "sia4_pin": FAKE_PIN, "sia4_port": 10005}
    )
    assert result["type"] == "create_entry"
    assert result["data"]["sia4_pin"] == FAKE_PIN
    assert result["data"]["sia4_enabled"] is True
    await hass.async_stop()


@pytest.mark.asyncio
async def test_busy_receiver_port_keeps_integration_running(tmp_path):
    """Another container on the SIA port only delays the receiver."""
    import socket

    from homeassistant.helpers import issue_registry as ir

    from custom_components.honeywell_galaxy import sia_server

    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    port = busy.getsockname()[1]
    FakeSIA4Connection.instances.clear()
    retry_min = sia_server.RECEIVER_RETRY_MIN
    sia_server.RECEIVER_RETRY_MIN = 0.01
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    await ir.async_load(hass)
    entry = sia4_entry()
    entry = ConfigEntry(
        domain=DOMAIN,
        title="Galaxy",
        data={
            **entry.data,
            "listen_ip": "127.0.0.1",
            "event_port": port,
            "ip_check_enabled": False,
        },
        options=entry.options,
        source="user",
        version=1,
        minor_version=1,
        unique_id="panel.test",
        discovery_keys={},
        subentries_data=[],
    )
    hass.config_entries._entries[entry.entry_id] = entry
    try:
        with (
            patch("custom_components.honeywell_galaxy.sia4.SIA4Connection", FakeSIA4Connection),
            patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
            patch.object(
                hass.config_entries, "async_unload_platforms", new=AsyncMock(return_value=True)
            ),
        ):
            assert await async_setup_entry(hass, entry)
            server = entry.runtime_data.server
            assert not server.listening  # receiver not listening, retrying
            assert entry.runtime_data.sia4 is not None  # SIA4 still running
            issue = ir.async_get(hass).async_get_issue(DOMAIN, f"receiver_port_{entry.entry_id}")
            assert issue is not None and issue.translation_key == "receiver_port_in_use"
            assert issue.translation_placeholders["address"] == f"127.0.0.1:{port}"
            # Once the other service frees the port, the receiver binds by itself.
            busy.close()
            for _ in range(200):
                if server.listening:
                    break
                await asyncio.sleep(0.01)
            assert server.listening
            assert (
                ir.async_get(hass).async_get_issue(DOMAIN, f"receiver_port_{entry.entry_id}")
                is None
            )
            assert await async_unload_entry(hass, entry)
            assert not server.listening
            assert (
                ir.async_get(hass).async_get_issue(DOMAIN, f"receiver_port_{entry.entry_id}")
                is None
            )
    finally:
        sia_server.RECEIVER_RETRY_MIN = retry_min
        busy.close()
        await hass.async_stop()


@pytest.mark.asyncio
async def test_sia4_refuses_unconfirmed_modes(tmp_path):
    from custom_components.honeywell_galaxy.sia4_runtime import (
        SIA4CommandNotAllowed,
        SIA4Runtime,
        SIA4UnsupportedMode,
    )
    from custom_components.honeywell_galaxy.sia_server import GalaxyState

    client = sia4.SIA4Client("panel.test", 10005, connection_factory=FakeSIA4Connection)
    runtime = SIA4Runtime(None, None, GalaxyState(), client, {})
    with pytest.raises(SIA4UnsupportedMode):
        await runtime.set_alarm("A", "night")
    # Forced set, zone omit and output functions need the extra commands option.
    for command in (
        runtime.set_alarm("A", "force"),
        runtime.set_zone_omit(1003, True),
        runtime.set_output_function(1, True),
    ):
        with pytest.raises(SIA4CommandNotAllowed) as info:
            await command
        assert info.value.key == "extra_commands_off"


def test_listen_address_is_not_asked_by_default():
    from custom_components.honeywell_galaxy.config_flow import notification_schema, schema

    def keys(s):
        return {k.schema for k in s.schema}

    assert "listen_ip" not in keys(schema())  # setup form
    assert "listen_ip" not in keys(notification_schema({}))  # options, normal mode
    assert "listen_ip" in keys(notification_schema({}, advanced=True))
    assert "listen_ip" in keys(notification_schema({"listen_ip": "192.168.1.5"}))


@pytest.mark.asyncio
async def test_panel_version_sensor(tmp_path):
    """Unknown without SIA4 or before the read; the read string once known."""
    from types import SimpleNamespace

    from custom_components.honeywell_galaxy.sensor import GalaxyPanelVersionSensor
    from custom_components.honeywell_galaxy.sia_server import GalaxyState

    entry = sia4_entry()
    state = GalaxyState()
    assert GalaxyPanelVersionSensor(entry, state, None).native_value is None
    runtime = SimpleNamespace(version="")
    sensor = GalaxyPanelVersionSensor(entry, state, runtime)
    assert sensor.native_value is None
    runtime.version = "FLEX-020  V.3.52"
    assert sensor.native_value == "FLEX-020  V.3.52"
    assert sensor.unique_id.endswith("_panel_version")


@pytest.mark.asyncio
async def test_version_kept_when_reconnect_read_fails(tmp_path):
    from custom_components.honeywell_galaxy.sia4_runtime import SIA4Runtime
    from custom_components.honeywell_galaxy.sia_server import GalaxyState

    class FailingVersion(FakeSIA4Connection):
        async def exchange(self, block):
            function, data, _ = sia4.parse_block(block)
            if data == b"VN":
                raise sia4.SIA4Error("read timed out")
            return await super().exchange(block)

    hass = HomeAssistant(str(tmp_path))
    client = sia4.SIA4Client("panel.test", 10005, connection_factory=FailingVersion)
    client.set_pin(FAKE_PIN)
    runtime = SIA4Runtime(hass, sia4_entry(), GalaxyState(), client, {"sia4_interval": 1})
    runtime.version = "FLEX-020  V.3.52"
    runtime.start()
    for _ in range(50):
        await asyncio.sleep(0.02)
        if runtime.available:
            break
    assert runtime.available and runtime.version == "FLEX-020  V.3.52"
    await runtime.stop()
    await hass.async_stop()


@pytest.mark.asyncio
async def test_lost_connection_shows_in_repairs_until_sia4_polls_again(tmp_path):
    """A lost link is listed under Repairs and clears itself on reconnect."""
    from homeassistant.helpers import issue_registry as ir

    from custom_components.honeywell_galaxy import sia4_runtime
    from custom_components.honeywell_galaxy.issues import connection_issue
    from custom_components.honeywell_galaxy.sia4_runtime import SIA4Runtime
    from custom_components.honeywell_galaxy.sia_server import GalaxyState

    hass = HomeAssistant(str(tmp_path))
    await ir.async_load(hass)
    entry = sia4_entry()
    registry = ir.async_get(hass)

    sia3 = connection_issue(hass, entry, "sia3")
    sia3.set(True)
    issue = registry.async_get_issue(DOMAIN, f"connection_lost_sia3_{entry.entry_id}")
    assert issue.translation_key == "connection_lost_sia3"
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.translation_placeholders["name"] == "Galaxy"
    sia3.set(False)
    assert registry.async_get_issue(DOMAIN, f"connection_lost_sia3_{entry.entry_id}") is None

    issue_id = f"connection_lost_sia4_{entry.entry_id}"
    client = sia4.SIA4Client("panel.test", 10005, connection_factory=FakeSIA4Connection)
    client.set_pin(FAKE_PIN)
    runtime = SIA4Runtime(
        hass,
        entry,
        GalaxyState(),
        client,
        {"sia4_interval": 1},
        connection_issue=connection_issue(hass, entry, "sia4"),
    )
    runtime.connection_issue.set(True)  # as after two minutes without a poll
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_key == "connection_lost_sia4"
    assert issue.translation_placeholders["address"] == "panel.test:10005"
    stable = sia4_runtime._STABLE_SECONDS
    sia4_runtime._STABLE_SECONDS = 0.3
    try:
        runtime.start()
        for _ in range(50):
            await asyncio.sleep(0.02)
            if runtime.available:
                break
        assert runtime.available
        # The first poll alone does not end the outage: a link that keeps
        # dropping must still show in Repairs.
        assert registry.async_get_issue(DOMAIN, issue_id) is not None
        runtime.interval = 0.05
        for _ in range(100):
            await asyncio.sleep(0.02)
            if registry.async_get_issue(DOMAIN, issue_id) is None:
                break
        assert registry.async_get_issue(DOMAIN, issue_id) is None
    finally:
        sia4_runtime._STABLE_SECONDS = stable
    await runtime.stop()
    await hass.async_stop()


def _point_flow(cls, hass, entry, source="user", subentry=None):
    flow = cls()
    flow.hass = hass
    flow.flow_id = "test-flow"
    flow.handler = (entry.entry_id, cls.kind)
    flow.context = {"source": source, **({"subentry_id": subentry.subentry_id} if subentry else {})}
    flow._get_entry = lambda: entry
    if subentry is not None:
        flow._get_reconfigure_subentry = lambda: subentry
    return flow


@pytest.mark.asyncio
async def test_zone_subentry_flow_adds_validates_and_edits(tmp_path):
    from unittest.mock import MagicMock

    from custom_components.honeywell_galaxy.config_flow import ZoneSubentryFlow

    hass = HomeAssistant(str(tmp_path))
    entry = sia4_entry()  # already has zone 1003
    flow = _point_flow(ZoneSubentryFlow, hass, entry)
    form = await flow.async_step_user()
    assert {k.schema for k in form["data_schema"].schema} == {
        "address",
        "label",
        "function",
        "module",
    }
    bad = await flow.async_step_user(
        {"address": "999", "label": "X", "function": "Entry", "module": "Panel"}
    )
    assert bad["errors"] == {"address": "invalid_address"}
    dup = await flow.async_step_user(
        {"address": "1003", "label": "X", "function": "Entry", "module": "Panel"}
    )
    assert dup["errors"] == {"address": "already_configured"}
    nolabel = await flow.async_step_user(
        {"address": "1011", "label": "  ", "function": "Entry", "module": "Panel"}
    )
    assert nolabel["errors"] == {"label": "label_required"}
    done = await flow.async_step_user(
        {"address": "1011", "label": " INKOM ", "function": "Entry", "module": "Panel"}
    )
    assert done["type"] == "create_entry" and done["title"] == "1011 INKOM"
    assert done["data"] == {
        "address": 1011,
        "label": "INKOM",
        "function": "Entry",
        "module": "Panel",
    }
    assert done["unique_id"] == "zone_1011"

    subentry = next(iter(entry.subentries.values()))  # zone 1003
    hass.config_entries = MagicMock()
    edit = _point_flow(ZoneSubentryFlow, hass, entry, "reconfigure", subentry)
    form = await edit.async_step_reconfigure()
    assert "address" not in {k.schema for k in form["data_schema"].schema}
    assert form["description_placeholders"] == {"address": "1003"}
    await edit.async_step_reconfigure(
        {"label": "LIVING", "function": "Intruder", "module": "Panel"}
    )
    kwargs = hass.config_entries.async_update_subentry.call_args.kwargs
    assert kwargs["data"]["address"] == 1003 and kwargs["data"]["label"] == "LIVING"
    assert kwargs["title"] == "1003 LIVING"


@pytest.mark.asyncio
async def test_output_subentry_flow_polarity_and_keypad_address(tmp_path):
    from custom_components.honeywell_galaxy.config_flow import OutputSubentryFlow
    from custom_components.honeywell_galaxy.const import output_bitmap_address

    hass = HomeAssistant(str(tmp_path))
    flow = _point_flow(OutputSubentryFlow, hass, sia4_entry())
    form = await flow.async_step_user()
    assert "polarity" in {k.schema for k in form["data_schema"].schema}
    done = await flow.async_step_user(
        {
            "address": "_*99",
            "label": "E/E Horn",
            "function": "E/E Horn",
            "module": "Panel",
            "polarity": "NEG",
        }
    )
    assert done["data"]["address"] == "*99" and done["data"]["polarity"] == "NEG"
    # Only RIO 00–02 outputs are in the OR1000 poll.
    assert output_bitmap_address("1001") == 1001 and output_bitmap_address("1028") == 1028
    assert output_bitmap_address("*99") is None and output_bitmap_address("0601") is None
    assert output_bitmap_address("1031") is None


@pytest.mark.asyncio
async def test_subentry_change_applies_live_without_reload(tmp_path):
    from unittest.mock import AsyncMock, MagicMock

    from custom_components.honeywell_galaxy import _async_update_listener
    from custom_components.honeywell_galaxy.data import GalaxyData
    from custom_components.honeywell_galaxy.sia_server import GalaxyState

    hass = HomeAssistant(str(tmp_path))
    entry = sia4_entry()
    state = GalaxyState()
    notified = []
    state.register_listener(lambda: notified.append(True))
    entry.runtime_data = GalaxyData(state=state, options=dict(entry.options))
    hass.config_entries = MagicMock(async_reload=AsyncMock())
    await _async_update_listener(hass, entry)
    hass.config_entries.async_reload.assert_not_called()  # SIA4 session kept
    assert set(state.zone_config) == {1003} and set(state.output_config) == {"1002"}
    assert notified
    # An options change still reloads.
    entry.runtime_data.options = {"something": "else"}
    await _async_update_listener(hass, entry)
    hass.config_entries.async_reload.assert_awaited_once()


def test_default_labels_without_configuration(tmp_path):
    from custom_components.honeywell_galaxy.binary_sensor import (
        GalaxyOutputBinary,
        GalaxyZoneSensor,
    )
    from custom_components.honeywell_galaxy.sia_server import GalaxyState, ZoneState

    entry = sia4_entry()
    state = GalaxyState()
    state.zones[1011] = ZoneState(1011)  # reported, not configured
    state.reported_outputs = {1024}
    assert state.zone_addresses() == {1011} and state.output_addresses() == {"1024"}
    assert (
        device_fields(GalaxyZoneSensor(entry, state, 1011, "state").device_info)["name"]
        == "Zone 1011"
    )
    # Zone entities live on the zone's device: the state sensor takes the
    # device name, the others are named within it.
    assert GalaxyZoneSensor(entry, state, 1011, "state").name is None
    assert GalaxyZoneSensor(entry, state, 1011, "alarm").translation_key == "zone_alarm"
    assert GalaxyOutputBinary(entry, state, "1024", None).name == "Output 1024"
    # Configuration overrides the default label and adds details.
    state.zone_config = {
        1011: {
            "address": 1011,
            "label": "INKOM",
            "function": "Entry",
            "module": "Panel",
            "subentry_id": "s1",
        }
    }
    sensor = GalaxyZoneSensor(entry, state, 1011, "state")
    assert device_fields(sensor.device_info)["name"] == "INKOM" and sensor.device_class == "door"
    assert sensor.extra_state_attributes["function"] == "Entry"


@pytest.mark.asyncio
async def test_sia4_options_logging_never_contains_pin(tmp_path, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    hass = HomeAssistant(str(tmp_path))
    flow = GalaxySIAOptionsFlow(sia4_entry())
    flow.hass = hass
    await flow.async_step_sia4({"sia4_enabled": True, "sia4_pin": "123456", "sia4_port": 10005})
    await flow.async_step_sia4({"sia4_enabled": True, "sia4_pin": "", "sia4_port": 10005})
    assert "SIA4 options saved" in caplog.text
    assert "123456" not in caplog.text and FAKE_PIN not in caplog.text
    await hass.async_stop()


def _model_entry(options):
    return ConfigEntry(
        domain=DOMAIN,
        title="Galaxy",
        data={CONF_PANEL_IP: "panel.test", CONF_SIA_ENABLED: True},
        options=options,
        source="user",
        version=1,
        minor_version=1,
        unique_id="panel.test",
        discovery_keys={},
        subentries_data=[
            {
                "subentry_type": "zone",
                "title": "1003 SALON",
                "unique_id": "zone_1003",
                "data": {
                    "address": 1003,
                    "label": "SALON",
                    "function": "Intruder",
                    "module": "Panel",
                },
            },
        ],
    )


def test_setup_form_offers_panel_model():
    from custom_components.honeywell_galaxy.config_flow import connection_schema, schema

    fields = {key.schema: key for key in schema().schema}
    assert fields["model"].default() == "none"
    assert "model" in {key.schema for key in connection_schema({}).schema}


def test_model_creates_every_point_with_names(tmp_path):
    from custom_components.honeywell_galaxy import _load_configuration
    from custom_components.honeywell_galaxy.binary_sensor import (
        GalaxyOutputBinary,
        GalaxyZoneSensor,
    )
    from custom_components.honeywell_galaxy.sia_server import GalaxyState

    entry = _model_entry(
        {
            "model": "flex_20",
            "zone_names": {"1011": "INKOM"},
            "output_names": {"1001": "Bells"},
        }
    )
    state = GalaxyState()
    _load_configuration(state, entry)
    assert len(state.zone_addresses()) == 20 and len(state.output_addresses()) == 15
    assert (
        device_fields(GalaxyZoneSensor(entry, state, 1011, "state").device_info)["name"] == "INKOM"
    )
    assert (
        device_fields(GalaxyZoneSensor(entry, state, 1003, "state").device_info)["name"] == "SALON"
    )
    assert (
        device_fields(GalaxyZoneSensor(entry, state, 1028, "state").device_info)["name"]
        == "Zone 1028"
    )
    assert GalaxyOutputBinary(entry, state, "1001", None).name == "Bells"
    assert GalaxyOutputBinary(entry, state, "0008", None).name == "Output 0008"


@pytest.mark.asyncio
async def test_zone_names_step_stores_names_and_updates_subentry_labels(tmp_path):
    from unittest.mock import MagicMock

    hass = HomeAssistant(str(tmp_path))
    entry = _model_entry({"model": "flex_20", "zone_names": {"1011": "OLD"}})
    flow = GalaxySIAOptionsFlow(entry)
    flow.hass = hass
    form = await flow.async_step_zone_names()
    keys = [key.schema for key in form["data_schema"].schema]
    assert len(keys) == 20 and keys[0] == "Zone 1001" and "Zone 1028" in keys
    suggested = {
        key.schema: key.description["suggested_value"] for key in form["data_schema"].schema
    }
    assert suggested["Zone 1011"] == "OLD" and suggested["Zone 1003"] == "SALON"
    assert form["description_placeholders"] == {"count": "20"}

    hass.config_entries = MagicMock()
    result = await flow.async_step_zone_names(
        {"Zone 1011": " INKOM ", "Zone 1001": "MC POORT", "Zone 1003": "LIVING", "Zone 1012": ""}
    )
    assert result["type"] == "create_entry"
    assert result["data"]["zone_names"] == {"1011": "INKOM", "1001": "MC POORT"}
    assert result["data"]["model"] == "flex_20"
    kwargs = hass.config_entries.async_update_subentry.call_args.kwargs
    assert kwargs["data"]["label"] == "LIVING" and kwargs["title"] == "1003 LIVING"
    await hass.async_stop()


@pytest.mark.asyncio
async def test_output_names_step_lists_model_outputs(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    flow = GalaxySIAOptionsFlow(_model_entry({"model": "flex_50"}))
    flow.hass = hass
    form = await flow.async_step_output_names()
    keys = [key.schema for key in form["data_schema"].schema]
    assert len(keys) == 31 and keys[0] == "Output 0001"
    result = await flow.async_step_output_names({"Output 1061": "Garage door"})
    assert result["data"]["output_names"] == {"1061": "Garage door"}
    await hass.async_stop()


def test_zone_state_defaults_to_motion_icon():
    from custom_components.honeywell_galaxy.binary_sensor import GalaxyZoneSensor
    from custom_components.honeywell_galaxy.sia_server import GalaxyState

    entry = sia4_entry()
    state = GalaxyState()
    state.model_zones = {1022}
    sensor = GalaxyZoneSensor(entry, state, 1022, "state")
    assert sensor.device_class == "motion" and sensor.icon == "mdi:motion-sensor"
    state.zone_config = {1022: {"address": 1022, "label": "GARAGE", "function": "Fire"}}
    assert sensor.device_class == "smoke" and sensor.icon is None
    # Only the state sensor gets the fixed icon.
    assert GalaxyZoneSensor(entry, state, 1022, "tamper").icon is None


@pytest.mark.asyncio
async def test_priorities_form_uses_readable_code_selectors(tmp_path):
    from unittest.mock import AsyncMock as _AsyncMock

    hass = HomeAssistant(str(tmp_path))
    entry = _model_entry({"notify_priority_2": "RP ZZ"})
    flow = GalaxySIAOptionsFlow(entry)
    flow.hass = hass
    form = await flow.async_step_priorities()
    fields = {key.schema: key for key in form["data_schema"].schema}
    config = form["data_schema"].schema[fields["notify_priority_5"]].config
    assert config["multiple"] and config["custom_value"]
    labels = {option["value"]: option["label"] for option in config["options"]}
    assert labels["BA"] == "BA — Burglary Alarm" and labels["ZZ"] == "ZZ — Custom code"
    assert fields["notify_priority_2"].default() == ["RP", "ZZ"]
    assert fields["notify_priority_5"].default() == ["BA", "BV", "TA", "FA", "PA", "AT", "XT"]

    with patch(
        "custom_components.honeywell_galaxy.config_flow.validate", new=_AsyncMock(return_value={})
    ):
        result = await flow.async_step_priorities(
            {
                "notify_priority_1": [],
                "notify_priority_2": ["RP", "rx"],
                "notify_priority_3": ["CL"],
                "notify_priority_4": ["AR"],
                "notify_priority_5": ["BA", "FA"],
            }
        )
    assert result["type"] == "create_entry"
    assert result["data"]["notify_priority_2"] == "RP RX"
    assert result["data"]["notify_priority_1"] == ""
    assert result["data"]["notify_priority_5"] == "BA FA"

    # The real validation still refuses a code at two levels.
    duplicate = await flow.async_step_priorities(
        {
            "notify_priority_1": [],
            "notify_priority_2": ["BA"],
            "notify_priority_3": [],
            "notify_priority_4": [],
            "notify_priority_5": ["BA"],
        }
    )
    assert duplicate["type"] == "form"
    assert "duplicate_priority_code" in duplicate["errors"].values()
    await hass.async_stop()


class AlarmPanelFake(FakeSIA4Connection):
    """FakeSIA4Connection with replies the test can change between polls."""

    overrides: dict = {}
    reject: set = set()

    async def exchange(self, block):
        function, data, _ = sia4.parse_block(block)
        command, _ = sia4._split_result(data)
        if function != sia4.FN_LOGIN and sia4.STAR in data and command in self.reject:
            return sia4.FN_REJECT, b""
        if command in self.overrides:
            return function, command + b"*" + self.overrides[command]
        return await super().exchange(block)


async def _wait(predicate):
    for _ in range(100):
        await asyncio.sleep(0.02)
        if predicate():
            return
    raise AssertionError("condition not reached")


@pytest.mark.asyncio
async def test_reset_required_tamper_and_reset_button(tmp_path):
    """Alarm 2 means reset required: not Triggered, a Repairs issue, a button."""
    from types import SimpleNamespace

    from homeassistant.components.alarm_control_panel import (
        AlarmControlPanelEntityFeature,
        AlarmControlPanelState,
    )
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers import issue_registry as ir

    from custom_components.honeywell_galaxy.alarm_control_panel import GalaxyAlarmPanel
    from custom_components.honeywell_galaxy.binary_sensor import GalaxyGroupResetRequired
    from custom_components.honeywell_galaxy.button import GalaxyGroupResetButton
    from custom_components.honeywell_galaxy.sia4_runtime import SIA4Runtime
    from custom_components.honeywell_galaxy.sia_server import GalaxyState
    from custom_components.honeywell_galaxy.switch import GalaxyZoneOmitSwitch

    hass = HomeAssistant(str(tmp_path))
    await ir.async_load(hass)
    registry = ir.async_get(hass)
    entry = sia4_entry()
    AlarmPanelFake.overrides = {
        b"SA91": b"200",  # group A reset required
        b"ZS1": bytes.fromhex("04010000000000000000"),  # 1003 and 1011 flagged
        b"ZS301": bytes.fromhex("00010000000000000000"),  # 1011 tampered
        b"ZS701": bytes.fromhex("00020000000000000000"),  # 1012 faulty
    }
    AlarmPanelFake.reject = set()
    state = GalaxyState()
    client = sia4.SIA4Client("panel.test", 10005, connection_factory=AlarmPanelFake)
    client.set_pin(FAKE_PIN)
    runtime = SIA4Runtime(
        hass, entry, state, client, {"sia4_interval": 1, "sia4_extra_commands": True}
    )
    entry.runtime_data = SimpleNamespace(sia4=runtime, state=state)
    runtime.start()
    await _wait(lambda: runtime.available and "A" in state.groups)

    # ZS201 (true open) wins over ZS1: 1011 is flagged by ZS1 for its tamper only.
    assert state.zones[1003].open and not state.zones[1011].open
    assert state.zones[1011].tamper and not state.zones[1003].tamper
    assert state.zones[1012].fault and not state.zones[1012].trouble
    from custom_components.honeywell_galaxy.binary_sensor import ZONE_DESCRIPTIONS

    trouble = ZONE_DESCRIPTIONS["trouble"]
    assert trouble.value_fn(state.zones[1012]) and not trouble.value_fn(state.zones[1011])
    issue_id = f"reset_required_{entry.entry_id}_A"
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_key == "reset_required"
    assert issue.translation_placeholders == {"name": "Galaxy", "group": "A"}
    assert registry.async_get_issue(DOMAIN, f"reset_required_{entry.entry_id}_B") is None

    panel = GalaxyAlarmPanel(entry, state, "A", runtime)
    assert panel.alarm_state == AlarmControlPanelState.ARMED_AWAY  # not Triggered
    assert panel.extra_state_attributes["reset_required"] is True
    assert panel.supported_features & AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS
    state.groups["A"].sia4_alarm = 1
    assert panel.alarm_state == AlarmControlPanelState.TRIGGERED
    state.groups["A"].sia4_alarm = 2

    assert GalaxyGroupResetRequired(entry, state, "A", runtime).is_on
    assert not GalaxyGroupResetRequired(entry, state, "B", runtime).is_on
    button = GalaxyGroupResetButton(entry, state, "A", runtime)
    assert button.available
    assert not GalaxyGroupResetButton(entry, state, "B", runtime).available

    # Home Assistant 2026.12 gave entities a `group` attribute of its own: the
    # entities must not overwrite that or any other Entity attribute.
    from homeassistant.helpers.entity import Entity

    for entity in (GalaxyGroupResetRequired(entry, state, "A", runtime), button):
        clashes = {name for name in vars(entity) if not name.startswith("_")}
        assert not {name for name in clashes if hasattr(Entity, name)}

    # The panel refuses (tamper not restored, or Limited SIA access).
    AlarmPanelFake.reject = {b"SA1"}
    with pytest.raises(HomeAssistantError, match="48.2"):
        await button.async_press()
    AlarmPanelFake.reject = set()
    await button.async_press()
    assert AlarmPanelFake.instances[-1].writes[-1] == b"SA1*3"

    # With the extra commands option the Omit switch sends SB.
    omit = GalaxyZoneOmitSwitch(entry, state, 1003)
    await omit.async_turn_on()
    await omit.async_turn_off()
    assert AlarmPanelFake.instances[-1].writes[-2:] == [b"SB1003*1", b"SB1003*0"]

    # Once the panel reports normal again the issue and the button go away.
    AlarmPanelFake.overrides = {}
    await _wait(lambda: state.groups["A"].sia4_alarm == 0)
    assert registry.async_get_issue(DOMAIN, issue_id) is None
    assert not button.available and not state.zones[1011].tamper
    assert not state.zones[1012].fault
    await runtime.stop()
    await hass.async_stop()
