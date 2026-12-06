"""Panel model point tables and option-entered names."""

import pytest

from custom_components.honeywell_galaxy.const import (
    PANEL_MODELS,
    model_output_addresses,
    model_zone_addresses,
)
from custom_components.honeywell_galaxy.sia_server import GalaxyState


@pytest.mark.parametrize(
    "model,zones,outputs,last_zone",
    [
        ("flex_20", 20, 15, 1028),
        ("flex_50", 52, 31, 1068),
        ("flex_100", 100, 55, 1128),
    ],
)
def test_model_maximums_match_datasheet(model, zones, outputs, last_zone):
    assert model in PANEL_MODELS
    assert len(model_zone_addresses(model)) == zones
    assert max(model_zone_addresses(model)) == last_zone
    assert len(model_output_addresses(model)) == outputs


def test_flex_20_points_include_onboard_addresses():
    zones = model_zone_addresses("flex_20")
    assert {1001, 1004, 1011, 1018, 1021, 1028} <= zones
    assert not {1005, 1010, 1019} & zones
    outputs = model_output_addresses("flex_20")
    assert {"1001", "1002", "1003", "1021", "1024", "0001", "0008"} <= outputs
    assert "1011" not in outputs


def test_no_model_adds_no_points():
    assert model_zone_addresses("none") == set()
    assert model_output_addresses(None) == set()


def test_model_points_and_names_feed_entities():
    state = GalaxyState()
    state.model_zones = {1001}
    state.model_outputs = {"1001"}
    state.zone_names = {1001: "Voordeur"}
    state.output_names = {"1001": "Sirene"}
    assert state.zone_addresses() == {1001}
    assert state.output_addresses() == {"1001"}
    assert state.name_for_zone(1001) == "Voordeur"
    assert state.name_for_output("1001") == "Sirene"
    # A configured subentry label takes precedence.
    state.zone_config = {1001: {"label": "MC POORT"}}
    state.output_config = {"1001": {"label": "Bells"}}
    assert state.name_for_zone(1001) == "MC POORT"
    assert state.name_for_output("1001") == "Bells"
