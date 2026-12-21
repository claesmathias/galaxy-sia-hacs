"""Home Assistant lifecycle for the SIA Level 4 control session.

Maintains a persistent, authenticated polling connection to the panel's SIA4
port (TCP 10005) and mirrors group, zone and output state into GalaxyState.
Runs independently of, and in parallel with, the SIA3 receiver. It is the
control path for full set, part set, unset and reset, and, when the extra
commands option is on, forced set, zone omit and output functions. Night
setting stays unavailable (use the keypad).

Before a group command is sent it is checked against the panel's group
command table (:data:`.sia4.VALID_GROUP_COMMANDS`), so a command the panel
would refuse gets a clear message instead.

SIA4 connects automatically and reconnects with backoff (5 s doubling to 30 s,
back to 5 s once a session has polled), because its PIN is stored in the
config entry. When the connection has not stayed up for about two minutes a
"connection lost" Repairs issue appears; a session that stays up for 30
seconds clears it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime

from .const import group_id, group_index
from .issues import SIA4_SECONDS_BEFORE_ISSUE, ConnectionIssue, reset_required_issue
from .sia4 import (
    GROUP_ALARM_ACTIVE,
    GROUP_ALARM_RESET_REQUIRED,
    GROUP_FORCE_SET,
    GROUP_FULL_SET,
    GROUP_PART_SET,
    GROUP_RESET,
    GROUP_STATE_NOT_READY,
    GROUP_STATE_READY,
    GROUP_STATE_TIME_LOCKED,
    GROUP_UNSET,
    SIA4Client,
    SIA4ConnectionError,
    SIA4Error,
    SIA4RejectError,
    bitmap_addresses,
    group_command_allowed,
    interpret_group_state,
)
from .sia_server import GalaxyState, GroupState, ZoneState

_LOGGER = logging.getLogger(__name__)

# Group commands by mode. Unset, full and part set and reset are confirmed on a
# Flex; forced set comes from openGalaxy and is not yet confirmed on a Flex.
# Night setting has no SIA4 command.
SUPPORTED_MODES = {
    "away": GROUP_FULL_SET,
    "home": GROUP_PART_SET,
    "disarm": GROUP_UNSET,
    "reset": GROUP_RESET,
    "force": GROUP_FORCE_SET,
}
# Commands sent only with the "extra commands" option on.
EXTRA_MODES = frozenset({"force"})


class SIA4UnsupportedMode(SIA4Error):
    """The requested arming mode has no SIA4 command."""


class SIA4CommandNotAllowed(SIA4Error):
    """Not sent: the panel would refuse it now, or the option is off.

    ``key`` is the translation key of the message for the user.
    """

    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


class SIA4CommandRefused(SIA4RejectError):
    """Sent, and the panel refused it; ``key`` says what to check."""

    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


def refusal_key(mode: str, alarm: int | None, state: int | None) -> str:
    """Why the group command table refuses ``mode`` in this state."""
    if state == GROUP_STATE_TIME_LOCKED and not (mode == "disarm" and alarm == GROUP_ALARM_ACTIVE):
        return "group_time_locked" if mode != "reset" else "no_reset_required"
    if mode == "reset":
        return "no_reset_required"
    armed = state not in (GROUP_STATE_NOT_READY, GROUP_STATE_READY)
    if mode == "disarm":
        return "unset_alarm_use_keypad" if alarm == GROUP_ALARM_ACTIVE else "group_already_unset"
    if armed:
        return "group_already_set"
    if mode == "force":
        return "group_ready_use_set"
    return "group_not_ready"


# Reconnect backoff in seconds, doubled after each failed session and back to
# the minimum once a session has polled the panel.
_RECONNECT_MIN = 5
_RECONNECT_MAX = 30
# A session must stay up this long before it ends an outage for the Repairs
# issue, so a connection that keeps dropping still raises it.
_STABLE_SECONDS = 30


class SIA4Runtime:
    """Background poller and control surface for the SIA4 interface."""

    def __init__(
        self,
        hass,
        entry,
        state: GalaxyState,
        client: SIA4Client,
        opts,
        *,
        connection_issue: ConnectionIssue | None = None,
    ):
        self.hass, self.entry, self.state, self.client = hass, entry, state, client
        self.connection_issue = connection_issue or ConnectionIssue()
        # Loop time of the first failed attempt since the connection was last
        # stable, and of the current session's login.
        self._down_since: float | None = None
        self._session_start: float | None = None
        # The wait before the next reconnect. Back to the minimum once a session
        # polls; a panel that accepts the login but never answers keeps backing off.
        self._backoff = _RECONNECT_MIN
        # Optional reads answered in the previous poll, to notice one turning off.
        self._polled_tamper = False
        self._polled_fault = False
        self.interval = max(1, int(opts.get("sia4_interval", 2)))
        self.zone_alarm = bool(opts.get("sia4_zone_alarm", True))
        self.zone_omit = bool(opts.get("sia4_zone_omit", True))
        self.zone_true_open = bool(opts.get("sia4_zone_open", True))
        self.zone_tamper = bool(opts.get("sia4_zone_tamper", True))
        self.zone_fault = bool(opts.get("sia4_zone_fault", True))
        self.extra_commands = bool(opts.get("sia4_extra_commands", False))
        self.time_sync = bool(opts.get("sia4_time_sync", False))
        self.time_sync_interval = max(60, int(opts.get("sia4_time_sync_interval", 3600)))
        self.time_tolerance = max(1, int(opts.get("sia4_time_tolerance", 30)))
        self.available = False
        self.version = ""
        self.output_addresses: list[int] = []
        self._task = None
        self._lock = asyncio.Lock()
        self._stopping = False
        self._last_time_sync: float | None = None
        # Groups with a "reset required" Repairs issue raised.
        self._reset_issues: set[str] = set()

    # ── lifecycle ──────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stopping = False
        self._task = self.hass.async_create_background_task(self._run(), "Galaxy SIA4 polling")

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        self._task = None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self.client.close()
        self._set_offline()
        self._down_since = None
        self.connection_issue.set(False)
        self._session_start = None
        for gid in list(self._reset_issues):
            self._set_reset_issue(gid, False)

    def _set_offline(self) -> None:
        if self.available:
            self.available = False
            self.state.panel.sia4_online = False
            self.state.notify()

    async def _run(self) -> None:
        self._backoff = _RECONNECT_MIN
        while not self._stopping:
            try:
                _LOGGER.debug("SIA4 runtime connecting")
                await self.client.connect()
                self._session_start = asyncio.get_running_loop().time()
                try:
                    version = await self.client.read_version()
                except SIA4ConnectionError:
                    # The connection is gone: the session failed.
                    raise
                except SIA4Error as exc:
                    # Keep the last known version: one failed read after a
                    # reconnect does not mean the panel changed.
                    _LOGGER.debug(
                        "SIA4 version read failed (%s); keeping %r",
                        type(exc).__name__,
                        self.version,
                    )
                else:
                    if version != self.version:
                        _LOGGER.debug("SIA4 panel version %r -> %r", self.version, version)
                    self.version = version
                self.state.notify()
                _LOGGER.info(
                    "SIA4 connected to panel%s",
                    f" ({self.version})" if self.version else "",
                )
                await self._poll_loop()
                if not self._stopping:
                    # A failed clock read or command closed the connection.
                    raise SIA4ConnectionError("SIA4 connection lost")
            except asyncio.CancelledError:
                raise
            except SIA4Error as exc:
                # The messages are this module's own and carry no PIN or
                # transport text, e.g. "SIA4 connect failed (TimeoutError)".
                _LOGGER.warning(
                    "SIA4 session dropped (%s: %s); reconnecting in %ss",
                    type(exc).__name__,
                    exc,
                    self._backoff,
                )
            except Exception:  # pragma: no cover - defensive
                _LOGGER.exception("SIA4 session error; reconnecting in %ss", self._backoff)
            finally:
                await self.client.close()
                self._set_offline()
            if self._stopping:
                break
            self._session_failed()
            await asyncio.sleep(self._backoff)
            self._backoff = min(_RECONNECT_MAX, self._backoff * 2)

    def _session_failed(self) -> None:
        now = asyncio.get_running_loop().time()
        if self._down_since is None:
            self._down_since = now
        elif now - self._down_since >= SIA4_SECONDS_BEFORE_ISSUE:
            self.connection_issue.set(True)

    async def _poll_loop(self) -> None:
        while not self._stopping and self.client.connected:
            async with self._lock:
                snapshot = await self.client.poll(
                    zone_alarm=self.zone_alarm,
                    zone_omit=self.zone_omit,
                    zone_true_open=self.zone_true_open,
                    zone_tamper=self.zone_tamper,
                    zone_fault=self.zone_fault,
                )
            self._apply(snapshot)
            if self.time_sync:
                await self._maybe_sync_time()
            await asyncio.sleep(self.interval)

    async def _maybe_sync_time(self) -> None:
        """At most once per interval, write HA's local time if the panel drifts.

        The panel clock is read first and written only when it is more than
        ``time_tolerance`` seconds off, so a correct clock is never touched
        (each write adds an R.TIMESET entry to the panel's event log).
        """
        now = asyncio.get_running_loop().time()
        if (
            self._last_time_sync is not None
            and now - self._last_time_sync < self.time_sync_interval
        ):
            return
        self._last_time_sync = now
        tz = _zoneinfo(self.hass)
        local = datetime.now(tz).replace(tzinfo=None, microsecond=0)
        # Read the panel clock first so we only write when it actually drifts.
        # A failed read writes nothing: after a dropped connection the write
        # cannot work, and an unread clock may well be right.
        try:
            async with self._lock:
                panel = await self.client.read_time()
        except SIA4Error as exc:
            _LOGGER.debug("SIA4 clock read failed (%s); not writing it", type(exc).__name__)
            return
        year, month, day, hour, minute, second = panel
        try:
            panel_dt = datetime(year, month, day, hour, minute, second)
        except ValueError:
            panel_dt = None  # an invalid panel date: write the clock
        if panel_dt is not None:
            drift = int((panel_dt - local).total_seconds())
            self.state.panel.time_drift_s = drift
            if abs(drift) <= self.time_tolerance:
                return
        try:
            async with self._lock:
                await self.client.set_time(local)
            self.state.panel.time_drift_s = 0
            _LOGGER.info("SIA4 wrote panel clock to %s", local.isoformat())
        except SIA4Error as exc:
            _LOGGER.warning("SIA4 time sync failed (%s)", type(exc).__name__)

    # ── state mapping ──────────────────────────────────────────────────────
    def _apply(self, snapshot) -> None:
        self.available = True
        self._backoff = _RECONNECT_MIN
        if (
            self._session_start is None
            or asyncio.get_running_loop().time() - self._session_start >= _STABLE_SECONDS
        ):
            # Up long enough: the outage, and its Repairs issue, are over.
            self._down_since = None
            self.connection_issue.set(False)
        self.version = snapshot.version or self.version
        # SIA4 has its own status; panel.online and sia_online follow the
        # SIA3 receiver's heartbeats.
        self.state.panel.sia4_online = True

        for index, value in enumerate(snapshot.group_state):
            gid = group_id(index)
            group = self.state.groups.get(gid)
            if group is None:
                group = GroupState(id=gid)
                self.state.groups[gid] = group
            armed, part_set = interpret_group_state(value)
            if group.sia4_state != value:
                _LOGGER.debug(
                    "SIA4 group %s state %s -> %s (armed=%s part=%s)",
                    gid,
                    group.sia4_state,
                    value,
                    armed,
                    part_set,
                )
            group.armed, group.part_set = armed, part_set
            group.sia4_state = value
            group.state_known = True
            if index < len(snapshot.group_alarm):
                if group.sia4_alarm != snapshot.group_alarm[index] and group.sia4_alarm is not None:
                    _LOGGER.debug(
                        "SIA4 group %s alarm %s -> %s",
                        gid,
                        group.sia4_alarm,
                        snapshot.group_alarm[index],
                    )
                group.sia4_alarm = snapshot.group_alarm[index]
            self._set_reset_issue(gid, group.sia4_alarm == GROUP_ALARM_RESET_REQUIRED)

        # ZS1 flags a zone that is open, tampered, masked or faulty; ZS201, where
        # the panel supports it, is the true open/closed state.
        open_zones = (
            snapshot.zones_open if snapshot.zones_true_open is None else snapshot.zones_true_open
        )
        # The model's and configured zones plus any zone the panel reports. A zone
        # gets a default label ("Zone 1011") until the user names it.
        reported = (
            open_zones
            | snapshot.zone_alarm
            | snapshot.zone_omit
            | (snapshot.zone_tamper or set())
            | (snapshot.zone_fault or set())
        )
        # A tamper or fault read just turned off: clear what it set, rather than
        # keep it forever. SIA3 tamper reports set it again.
        clear_tamper = self._polled_tamper and snapshot.zone_tamper is None
        clear_fault = self._polled_fault and snapshot.zone_fault is None
        self._polled_tamper = snapshot.zone_tamper is not None
        self._polled_fault = snapshot.zone_fault is not None
        for zone_number in self.state.zone_addresses() | reported:
            zone = self.state.zones.get(zone_number)
            if zone is None:
                _LOGGER.debug(
                    "SIA4 zone %s %s",
                    zone_number,
                    "configured"
                    if zone_number in self.state.zone_config
                    else "reported by the panel",
                )
                zone = ZoneState(number=zone_number)
                self.state.zones[zone_number] = zone
            now_open = zone_number in open_zones
            if zone.open != now_open:
                _LOGGER.debug("SIA4 zone %s %s", zone_number, "open" if now_open else "closed")
            zone.open = now_open
            if snapshot.zone_tamper is not None:
                tampered = zone_number in snapshot.zone_tamper
                if zone.tamper != tampered:
                    _LOGGER.debug("SIA4 zone %s tamper %s", zone_number, tampered)
                zone.tamper = tampered
            elif clear_tamper:
                zone.tamper = False
            if snapshot.zone_fault is not None:
                faulty = zone_number in snapshot.zone_fault
                if zone.fault != faulty:
                    _LOGGER.debug("SIA4 zone %s fault %s", zone_number, faulty)
                zone.fault = faulty
            elif clear_fault:
                zone.fault = False
            if self.zone_alarm:
                zone.alarm = zone_number in snapshot.zone_alarm
            if self.zone_omit:
                zone.omitted = zone_number in snapshot.zone_omit

        # The full 24-position bitmap; outputs seen on become reported outputs
        # (default label "Output 1024") alongside the configured ones.
        for address in snapshot.outputs_on - self.state.reported_outputs:
            _LOGGER.debug("SIA4 output %s reported by the panel", address)
        self.state.reported_outputs |= snapshot.outputs_on
        self.output_addresses = bitmap_addresses(3)
        self.state.sia4_outputs = {
            address: address in snapshot.outputs_on for address in self.output_addresses
        }
        self.state.notify()

    def _set_reset_issue(self, gid: str, raised: bool) -> None:
        if raised == (gid in self._reset_issues):
            return
        if raised:
            _LOGGER.info("Group %s: panel reports reset required", gid)
            self._reset_issues.add(gid)
        else:
            self._reset_issues.discard(gid)
        if self.hass is not None and self.entry is not None:
            reset_required_issue(self.hass, self.entry, gid, raised)

    # ── control ────────────────────────────────────────────────────────────
    def _require_extra_commands(self) -> None:
        if not self.extra_commands:
            raise SIA4CommandNotAllowed("extra_commands_off")

    def _require_connection(self) -> None:
        """Nothing can be sent while the session is down: say so plainly."""
        if not self.client.connected:
            raise SIA4CommandNotAllowed("sia4_not_connected")

    async def set_alarm(self, group, mode: str) -> None:
        value = SUPPORTED_MODES.get(mode)
        if value is None:
            raise SIA4UnsupportedMode(f"SIA4 has no command for {mode}")
        if mode in EXTRA_MODES:
            self._require_extra_commands()
        self._require_connection()
        index = group_index(group)
        gs = self.state.groups.get(group_id(index))
        if gs is not None and not group_command_allowed(gs.sia4_alarm, gs.sia4_state, value):
            _LOGGER.debug(
                "Group %s: %s not sent (alarm=%s state=%s)",
                group_id(index),
                mode,
                gs.sia4_alarm,
                gs.sia4_state,
            )
            raise SIA4CommandNotAllowed(refusal_key(mode, gs.sia4_alarm, gs.sia4_state))
        try:
            async with self._lock:
                await self.client.group_command(index + 1, value)
        except SIA4RejectError as exc:
            raise SIA4CommandRefused(
                "reset_refused" if mode == "reset" else "sia4_command_refused"
            ) from exc

    async def set_zone_omit(self, zone: int, omit: bool) -> None:
        self._require_extra_commands()
        self._require_connection()
        try:
            async with self._lock:
                await self.client.zone_omit(int(zone), omit)
        except SIA4RejectError as exc:
            raise SIA4CommandRefused("omit_refused") from exc

    async def set_output_function(self, function: int, on: bool, group=None) -> None:
        self._require_extra_commands()
        self._require_connection()
        wire_group = 0 if group in (None, "", 0, "0", "all") else group_index(group) + 1
        try:
            async with self._lock:
                await self.client.output_function(int(function), on, wire_group)
        except SIA4RejectError as exc:
            raise SIA4CommandRefused("sia4_command_refused") from exc


def _zoneinfo(hass):
    from zoneinfo import ZoneInfo

    try:
        return ZoneInfo(hass.config.time_zone or "UTC")
    except Exception:
        return ZoneInfo("UTC")
