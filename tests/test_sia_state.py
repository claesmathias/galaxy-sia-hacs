"""SIA3 receiver state: heartbeat clock drift, power and trouble events."""

from custom_components.honeywell_galaxy.sia_server import GalaxyState


class TestDriftComputation:
    def test_drift_positive_when_panel_ahead(self):
        import time as _t

        s = GalaxyState()
        s.update_heartbeat("aa", "t", 300, panel_epoch=int(_t.time()) + 120)
        assert 110 <= s.panel.time_drift_s <= 130

    def test_drift_negative_when_panel_behind(self):
        import time as _t

        s = GalaxyState()
        s.update_heartbeat("aa", "t", 300, panel_epoch=int(_t.time()) - 90)
        assert -100 <= s.panel.time_drift_s <= -80

    def test_no_drift_without_epoch(self):
        s = GalaxyState()
        s.update_heartbeat("aa", "t", 300, panel_epoch=0)
        assert s.panel.time_drift_s is None


class TestPowerAndTrouble:
    def _event(self, code, zone=None, group=None):
        from custom_components.honeywell_galaxy.const import SIA_EVENT_CODES

        return {
            "event_code": code,
            "event_desc": SIA_EVENT_CODES.get(code, ""),
            "zone": zone,
            "group": group,
            "user_id": None,
            "time": None,
            "partition": None,
            "raw": "",
        }

    def test_ac_trouble_and_restore(self):
        s = GalaxyState()
        s.update_from_event(self._event("AT"))
        assert s.panel.ac_ok is False
        s.update_from_event(self._event("AR"))
        assert s.panel.ac_ok is True

    def test_battery_trouble_and_restore(self):
        s = GalaxyState()
        s.update_from_event(self._event("YT"))
        assert s.panel.battery_ok is False
        s.update_from_event(self._event("YR"))
        assert s.panel.battery_ok is True

    def test_fault_and_psu_fault_zones_report_trouble(self):
        """A Fault zone (function 44) reports IA, a PSU Fault zone YP."""
        s = GalaxyState()
        for fault, restore in (("IA", "IR"), ("YP", "YQ")):
            s.update_from_event(self._event(fault, zone=1021))
            assert s.zones[1021].trouble is True
            s.update_from_event(self._event(restore, zone=1021))
            assert s.zones[1021].trouble is False

    def test_automatic_set_arms_and_system_reset_does_not_unset(self):
        s = GalaxyState()
        s.update_from_event(self._event("CA", group="A"))
        assert s.groups["A"].armed and not s.groups["A"].part_set
        s.update_from_event(self._event("OR", group="A"))  # system reset
        assert s.groups["A"].armed

    def test_trouble_codes_of_every_zone_type(self):
        s = GalaxyState()
        for trouble, restore in (("FT", "FJ"), ("ZT", "ZJ"), ("PT", "PJ")):
            s.update_from_event(self._event(trouble, zone=1012))
            assert s.zones[1012].trouble is True
            s.update_from_event(self._event(restore, zone=1012))
            assert s.zones[1012].trouble is False
        s.update_from_event(self._event("BT", zone=1012))
        s.update_from_event(self._event("ER", zone=1012))  # module removed: no restore
        assert s.zones[1012].trouble is True

    def test_part_set_flag(self):
        s = GalaxyState()
        s.update_from_event(self._event("CG", group="A"))
        assert s.groups["A"].armed and s.groups["A"].part_set
        s.update_from_event(self._event("OP", group="A"))
        assert not s.groups["A"].armed and not s.groups["A"].part_set


def test_event_total_keeps_counting_past_the_log_limit():
    s = GalaxyState()
    for _ in range(250):
        s.update_from_event({"event_code": "RP", "event_desc": "Automatic test"})
    assert len(s.event_log) == 200
    assert s.event_total == 250


def test_panel_is_reachable_through_either_connection():
    s = GalaxyState()
    assert not s.panel.reachable
    s.panel.sia4_online = True
    assert s.panel.reachable  # SIA4 alone
    s.panel.sia4_online = False
    s.update_heartbeat("abc123", "2026-01-01 00:00:00", 60)
    assert s.panel.reachable  # SIA3 heartbeats alone
    s.set_offline()
    assert not s.panel.reachable
