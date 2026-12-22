"""SIA Level 3 receiver and the shared panel state model.

This module implements:
  * The two inbound TCP servers the panel reports to: SIA events (default
    port 10000) and the optional IP-check heartbeat (default 10001).
  * The in-memory ``GalaxyState`` that every entity reads, fed by this
    receiver and the SIA4 poller.

Event reports
-------------
The panel opens a connection per report and sends SIA DC-03 blocks::

    0x40 + N | function | data (N bytes) | 0xFF XOR every preceding byte

Each block is answered with an ACK (``40 38 87``) or a REJECT (function
``9``), which ends the connection. A report is:

  ``#`` account (4–8 digits), then one or more ``N`` (new, alarm) or ``O``
  (old, non-alarm) event blocks, each optionally followed by ``A`` ASCII text
  blocks (the zone/user label), then ``0`` end of data.

Event data is ``/``-separated: ``ti`` time, ``ri`` group, ``id`` user, ``pi``
peripheral and so on, then the two-letter SIA code with a zone number or
group suffix, e.g. ``ti10:28/ri1/BA1011``. Events are applied only after the
end-of-data block is acknowledged, so an aborted report changes nothing.

IP-check heartbeat
------------------
A fixed 26-byte frame: ``00``, account (8 ASCII, NUL padded), hardware id (6),
panel time (u32le Unix seconds at offset 15), interval in seconds (u32le at
offset 20). The receiver echoes the frame back as its acknowledgement.

Logging
-------
Connections, blocks, checksum results and state transitions are logged at
``DEBUG``; errors and rejects at ``WARNING``; lifecycle at ``INFO``.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import re
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

from .const import (
    ALARM_CODES,
    ARM_CODES,
    CMD_ACCOUNT_ID,
    CMD_ACK,
    CMD_ASCII,
    CMD_END_OF_DATA,
    CMD_NEW_EVENT,
    CMD_OLD_EVENT,
    CMD_REJECT,
    CP437_OVERRIDES,
    DISARM_CODES,
    OMIT_CODES,
    RESTORE_CODES,
    SIA_EVENT_CODES,
    TROUBLE_CODES,
    TROUBLE_RESTORE_CODES,
    UNOMIT_CODES,
)
from .traffic import LOGGER as TRAFFIC
from .watchdog import SIAWatchdog

_LOGGER = logging.getLogger(__name__)


# ── Helpers ────────────────────────────────────────────────────────────────


def _hexdump(data: bytes, max_len: int = 64) -> str:
    """Return a compact hex representation of bytes for debug logging."""
    truncated = data[:max_len]
    hex_str = " ".join(f"{b:02x}" for b in truncated)
    suffix = f" ...(+{len(data) - max_len}B)" if len(data) > max_len else ""
    return hex_str + suffix


def decode_galaxy_text(raw: bytes) -> str:
    """Decode the panel's CP437 text, with its Nordic character overrides.

    CP437 maps every byte value, so decoding never fails.
    """
    return "".join(
        CP437_OVERRIDES.get(byte) or bytes((byte,)).decode("cp437") for byte in raw
    ).strip()


def _checksum(length_byte: int, cmd: int, payload: bytes) -> int:
    """Block checksum: 0xFF XOR the length byte, function and every data byte."""
    checksum = 0xFF ^ length_byte ^ cmd
    for byte in payload:
        checksum ^= byte
    return checksum & 0xFF


def _empty_block(cmd: int) -> bytes:
    return bytes((0x40, cmd, _checksum(0x40, cmd, b"")))


def _make_ack() -> bytes:
    return _empty_block(CMD_ACK)


def _make_reject() -> bytes:
    return _empty_block(CMD_REJECT)


def _parse_block(data: bytes) -> Optional[tuple[int, bytes]]:
    """Parse one framed SIA block. Returns (cmd, payload) or None if invalid."""
    if len(data) < 3:
        return None
    length_byte, cmd = data[0], data[1]
    payload_len = length_byte - 0x40
    if payload_len < 0 or len(data) < payload_len + 3:
        return None
    payload = data[2 : 2 + payload_len]
    if _checksum(length_byte, cmd, payload) != data[2 + payload_len]:
        return None
    return cmd, payload


# Two-letter SIA field prefixes inside an event block, and their result keys.
_EVENT_FIELDS = {
    "da": "date",
    "ti": "time",
    "id": "user_id",
    "ri": "group",
    "pi": "peripheral",
    "ai": "automated_id",
    "ph": "phone_id",
    "lv": "sia_level",
    "va": "value",
    "ss": "subscriber_id",
    "rg": "route_group",
    "pt": "path",
}


def _parse_new_event(payload: bytes) -> dict:
    """Parse an event block (``N`` or ``O``) into structured fields."""
    raw = payload.decode("ascii", errors="replace").strip()
    result: dict = {
        "raw": raw,
        "event_code": "",
        "event_desc": "",
        "zone": None,
        "group": None,
        "user_id": None,
        "time": None,
        "partition": None,
    }
    for part in raw.split("/"):
        if part[:2] in _EVENT_FIELDS:
            result[_EVENT_FIELDS[part[:2]]] = part[2:]
        elif re.fullmatch(r"[A-Z]{2}[A-Za-z0-9]*", part):
            code, remainder = part[:2], part[2:]
            result["event_code"] = code
            result["event_desc"] = SIA_EVENT_CODES.get(code, f"Unknown [{code}]")
            if remainder.isdigit():
                result["zone"] = int(remainder)
            elif remainder:
                result["group"] = remainder
    _LOGGER.debug(
        "Parsed event: code=%s desc=%s zone=%s group=%s user=%s ti=%s (raw=%r)",
        result["event_code"],
        result["event_desc"],
        result["zone"],
        result["group"],
        result["user_id"],
        result["time"],
        raw,
    )
    return result


# ── State model ────────────────────────────────────────────────────────────


@dataclass
class ZoneState:
    number: int
    name: str = ""
    alarm: bool = False
    tamper: bool = False
    omitted: bool = False
    trouble: bool = False
    # Live fault from the SIA4 fault read (ZS701); trouble comes from SIA3.
    fault: bool = False
    open: bool = False
    last_event: str = ""
    last_event_desc: str = ""
    last_seen: str = ""


@dataclass
class GroupState:
    id: str
    armed: bool = False
    part_set: bool = False
    last_event: str = ""
    last_event_desc: str = ""
    last_seen: str = ""
    last_user: str = ""
    sia4_state: int | None = None
    sia4_alarm: int | None = None
    # Whether a set or unset (SIA3) or a group state (SIA4) was ever reported;
    # until then the armed state is unknown, not "unset".
    state_known: bool = False


@dataclass
class PanelInfo:
    account: str = ""
    hardware_id: str = ""
    panel_time: str = ""  # human string, UTC
    panel_time_epoch: int = 0  # raw unix epoch from last heartbeat
    time_drift_s: Optional[int] = None  # panel_time - HA_time, seconds
    heartbeat_interval_s: int = 0
    last_heartbeat: str = ""
    online: bool = False
    sia_online: Optional[bool] = None
    sia4_online: Optional[bool] = None
    ac_ok: Optional[bool] = None
    battery_ok: Optional[bool] = None

    @property
    def reachable(self) -> bool:
        """Whether either connection currently reaches the panel.

        ``online`` follows SIA3 heartbeats; ``sia4_online`` the SIA4 session.
        """
        return bool(self.online or self.sia4_online)


class GalaxyState:
    """Live state of one Galaxy panel instance."""

    def __init__(self) -> None:
        self.panel = PanelInfo()
        self.groups: dict[str, GroupState] = {}
        self.zones: dict[int, ZoneState] = {}
        self.sia4_outputs: dict[int, bool] = {}
        # User-configured zones (by address) and outputs (by address text).
        # Configuration is optional: zones and outputs the panel reports appear
        # with default labels, and configuration overrides their details.
        self.zone_config: dict[int, dict] = {}
        self.output_config: dict[str, dict] = {}
        # Every address the selected panel model can have, and names typed in
        # the options for points without a subentry.
        self.model_zones: set[int] = set()
        self.model_outputs: set[str] = set()
        self.zone_names: dict[int, str] = {}
        self.output_names: dict[str, str] = {}
        # Output positions the SIA4 poll has reported on at least once.
        self.reported_outputs: set[int] = set()
        self.users: dict[str, str] = {}
        # The last 200 events, and how many arrived since setup.
        self.event_log: list[dict] = []
        self.event_total = 0
        # Registry id of the panel device, which zone and output devices name
        # as their via device. Set during setup, before the platforms load.
        self.hub_device_id: str | None = None
        self._listeners: list[Callable] = []
        self._event_listeners: list[Callable] = []

    def zone_addresses(self) -> set[int]:
        """The model's zones, configured zones and every zone the panel reported."""
        return self.model_zones | set(self.zone_config) | set(self.zones)

    def output_addresses(self) -> set[str]:
        """The model's outputs, configured outputs and every output reported on."""
        return (
            self.model_outputs | set(self.output_config) | {str(a) for a in self.reported_outputs}
        )

    def name_for_zone(self, number: int) -> str:
        """The configured label, else the typed name, else the panel's name, else ""."""
        configured = self.zone_config.get(number, {}).get("label")
        if configured:
            return configured
        if self.zone_names.get(number):
            return self.zone_names[number]
        zone = self.zones.get(number)
        return zone.name if zone is not None else ""

    def name_for_output(self, address: str) -> str:
        """The configured label, else the typed name, else ""."""
        return self.output_config.get(address, {}).get("label") or self.output_names.get(
            address, ""
        )

    def register_event_listener(self, cb: Callable) -> Callable:
        """Subscribe to every received event; returns the unsubscribe function."""
        self._event_listeners.append(cb)

        def unsubscribe():
            if cb in self._event_listeners:
                self._event_listeners.remove(cb)

        return unsubscribe

    def register_listener(self, cb: Callable) -> Callable:
        """Subscribe to state changes; returns the unsubscribe function."""
        self._listeners.append(cb)
        _LOGGER.debug("Listener registered (total=%d)", len(self._listeners))

        def unsubscribe():
            if cb in self._listeners:
                self._listeners.remove(cb)

        return unsubscribe

    def notify(self) -> None:
        """Tell every state listener (the entities) that something changed."""
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                _LOGGER.exception("State listener error")

    def update_from_event(self, event: dict, ascii_text: str = "", account: str = "") -> None:
        """Apply one received SIA event to zones, groups and the panel, then log it."""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if account:
            self.panel.account = account
        code = event.get("event_code", "")
        desc = event.get("event_desc", "")
        zone, group, uid = event.get("zone"), event.get("group"), event.get("user_id")
        if zone is not None:
            self._apply_zone_event(zone, code, desc, ascii_text, now)
        if group:
            self._apply_group_event(group, code, desc, uid, now)
        if code == "AT":
            self.panel.ac_ok = False
        elif code == "AR":
            self.panel.ac_ok = True
        if code == "YT":
            self.panel.battery_ok = False
        elif code == "YR":
            self.panel.battery_ok = True
        if uid:
            self.users[uid] = f"{code} @ {now}"

        entry = {
            "time": now,
            "account": account,
            "code": code,
            "desc": desc,
            "zone": zone,
            "group": group,
            "user": uid,
            "ascii": ascii_text,
            "panel_ti": event.get("time"),
            "panel_date": event.get("date"),
            "peripheral": event.get("peripheral"),
            "is_alarm": event.get("is_alarm", True),
            # The event block as received, e.g. ``ti10:28/id007/ri1/CL``.
            "raw": event.get("raw", ""),
        }
        if event.get("value") is not None:
            entry["value"] = event["value"]
        self.emit_event(entry)
        self.event_total += 1
        self.event_log.append(entry)
        if len(self.event_log) > 200:
            self.event_log.pop(0)
        _LOGGER.info(
            "EVENT account=%s code=%s (%s)%s%s%s",
            account or self.panel.account,
            code,
            desc,
            f" zone={zone}" if zone is not None else "",
            f" group={group}" if group else "",
            f" user={uid}" if uid else "",
        )
        self.notify()

    def _apply_zone_event(self, number, code, desc, ascii_text, now) -> None:
        zone = self.zones.get(number)
        if zone is None:
            zone = self.zones[number] = ZoneState(number=number)
        zone.last_event, zone.last_event_desc, zone.last_seen = code, desc, now
        if ascii_text and not zone.name:
            # The ASCII block of a zone event carries the zone's panel name.
            zone.name = ascii_text
        if code in ALARM_CODES:
            zone.alarm = True
        elif code in RESTORE_CODES:
            zone.alarm = False
        if code == "TA":
            zone.tamper = True
        elif code == "TR":
            zone.tamper = False
        if code in OMIT_CODES:
            zone.omitted = True
        elif code in UNOMIT_CODES:
            zone.omitted = False
        if code in TROUBLE_CODES:
            zone.trouble = True
        elif code in TROUBLE_RESTORE_CODES:
            zone.trouble = False
        _LOGGER.debug(
            "Zone %s state: alarm=%s tamper=%s omitted=%s trouble=%s",
            number,
            zone.alarm,
            zone.tamper,
            zone.omitted,
            zone.trouble,
        )

    def _apply_group_event(self, group, code, desc, uid, now) -> None:
        # Numeric groups 1–32 map to the A, B, ... keys used by the entities.
        key = group
        if group.isdigit() and 1 <= int(group) <= 32:
            number = int(group)
            key = chr(64 + number) if number <= 26 else f"G{number}"
        state = self.groups.get(key)
        if state is None:
            state = self.groups[key] = GroupState(id=key)
        state.last_event, state.last_event_desc, state.last_seen = code, desc, now
        if uid:
            state.last_user = uid
        if code in ARM_CODES:
            state.armed, state.part_set = True, code == "CG"
            state.state_known = True
        elif code in DISARM_CODES:
            state.armed, state.part_set = False, False
            state.state_known = True
        if code in DISARM_CODES or code == "OR":
            # An unset or a system reset ends the alarm: SIA3 reports no restore
            # for a zone whose alarm was cancelled at the keypad.
            for zone in self.zones.values():
                zone.alarm = False

    def emit_event(self, event):
        """Publish a panel or receiver-health event without exposing config."""
        for listener in list(self._event_listeners):
            try:
                listener(dict(event))
            except Exception:
                _LOGGER.exception("SIA event listener failed")

    def update_heartbeat(
        self,
        hardware_id: str,
        panel_time: str,
        interval_s: int,
        account: str = "",
        panel_epoch: int = 0,
    ) -> None:
        """Record an IP-check heartbeat and the panel clock's drift from HA's."""
        panel = self.panel
        panel.hardware_id, panel.panel_time = hardware_id, panel_time
        panel.panel_time_epoch, panel.heartbeat_interval_s = panel_epoch, interval_s
        panel.last_heartbeat = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        panel.online = panel.sia_online = True
        if account:
            panel.account = account
        if panel_epoch:
            drift = panel_epoch - int(datetime.now(tz=timezone.utc).timestamp())
            panel.time_drift_s = drift
            _LOGGER.debug("Heartbeat: hw=%s interval=%ss drift=%ss", hardware_id, interval_s, drift)
            if abs(drift) > 5:
                _LOGGER.info("Panel clock drift is %ss vs HA", drift)
        self.notify()

    def set_offline(self) -> None:
        if self.panel.online:
            self.panel.online = False
            _LOGGER.warning("Panel OFFLINE")
            self.notify()


HEARTBEAT_LEN = 26
# Seconds to wait for the next block of a report; a panel may pause first.
REPORT_BLOCK_TIMEOUT = 20
# Seconds between attempts to bind a receiver port that was busy, doubled after
# each failed attempt.
RECEIVER_RETRY_MIN = 30
RECEIVER_RETRY_MAX = 300

# How long to wait for the panel to close an IP-check connection after the echo.
HEARTBEAT_CLOSE_TIMEOUT = 30


def parse_account_filter(text) -> set[int]:
    """Parse "012345, 678901" into account numbers; empty means no filter.

    Accounts compare numerically, so "012345" and "12345" are the same account.
    Raises ValueError for anything that is not a 4–8 digit number.
    """
    accounts = set()
    for item in str(text or "").replace(",", " ").split():
        if not re.fullmatch(r"[0-9]{4,8}", item):
            raise ValueError(f"Invalid account number: {item!r}")
        accounts.add(int(item))
    return accounts


class ReceiverPortError(OSError):
    """A receiver port could not be bound (usually already in use)."""

    def __init__(self, listen_ip, port, cause):
        self.listen_ip, self.port = listen_ip, port
        self.in_use = getattr(cause, "errno", None) == errno.EADDRINUSE
        super().__init__(
            getattr(cause, "errno", None),
            f"cannot listen on {listen_ip}:{port} ({'address in use' if self.in_use else type(cause).__name__})",
        )


class GalaxySIAServer:
    """The two inbound TCP servers: SIA event reports and IP-check heartbeats."""

    def __init__(
        self,
        state,
        listen_ip,
        event_port,
        heartbeat_port,
        account=None,
        heartbeat_enabled=True,
        watchdog_enabled=True,
        watchdog_threshold=2.0,
        event_heartbeat_enabled=False,
        accounts=None,
        create_task=None,
        connection_issue=None,
    ):
        watchdog_options = {"create_task": create_task} if create_task else {}
        self.watchdog = SIAWatchdog(
            state,
            enabled=watchdog_enabled,
            threshold=watchdog_threshold,
            connection_issue=connection_issue,
            **watchdog_options,
        )
        self._event_heartbeat_enabled = event_heartbeat_enabled
        self._heartbeat_enabled = heartbeat_enabled
        # Optional allow-list of account numbers; None/empty accepts every account.
        # `account` is the older single-account form of the same filter.
        allowed = set(accounts or ())
        if account:
            allowed.add(int(account))
        self._accounts = allowed or None
        self._state = state
        self._listen_ip = listen_ip
        self._event_port = event_port
        self._hb_port = heartbeat_port
        self._event_srv = None
        self._hb_srv = None
        self._stopping = False
        self._create_task = create_task or (lambda coro, name: asyncio.create_task(coro, name=name))
        self._retry_task = None
        # Open panel connections, closed on stop so unloading never waits on them.
        self._writers: set = set()
        # Log every block received and every reply (the Log panel traffic option).
        self.log_traffic = False

    def _allowed(self, account: str) -> bool:
        return self._accounts is None or int(account) in self._accounts

    async def start(self):
        self._stopping = False
        try:
            self._event_srv = await asyncio.start_server(
                self._handle_event, self._listen_ip, self._event_port
            )
        except OSError as exc:
            raise ReceiverPortError(self._listen_ip, self._event_port, exc) from None
        if self._heartbeat_enabled:
            try:
                self._hb_srv = await asyncio.start_server(
                    self._handle_heartbeat, self._listen_ip, self._hb_port
                )
            except OSError as exc:
                # Don't leave the event listener bound when setup fails half-way.
                self._event_srv.close()
                await self._event_srv.wait_closed()
                self._event_srv = None
                raise ReceiverPortError(self._listen_ip, self._hb_port, exc) from None
        _LOGGER.info(
            "Galaxy SIA up on %s - events:%s hb:%s",
            self._listen_ip,
            self._event_port,
            self._hb_port,
        )

    @property
    def listening(self) -> bool:
        """Whether the event port is bound and accepting panel reports."""
        return self._event_srv is not None

    def retry_start(self, on_result: Callable) -> None:
        """Keep trying to bind the ports in the background until it works.

        ``on_result`` is called with the ``ReceiverPortError`` after each failed
        attempt and with ``None`` once the receiver is listening. ``stop()``
        ends the retries.
        """
        if self._retry_task is not None and not self._retry_task.done():
            return
        self._retry_task = self._create_task(
            self._retry_loop(on_result), "Galaxy SIA receiver bind retry"
        )

    async def _retry_loop(self, on_result: Callable) -> None:
        delay = RECEIVER_RETRY_MIN
        while not self._stopping:
            await asyncio.sleep(delay)
            if self._stopping:
                return
            try:
                await self.start()
            except ReceiverPortError as exc:
                _LOGGER.debug("SIA receiver still cannot bind: %s", exc.strerror)
                result = exc
                delay = min(RECEIVER_RETRY_MAX, delay * 2)
            else:
                result = None
            try:
                on_result(result)
            except Exception:
                # A failed report must not end the retries.
                _LOGGER.exception("SIA receiver bind report failed")
            if result is None:
                return

    async def stop(self):
        self._stopping = True
        # End a pending bind retry first, so it cannot bind after the close.
        retry, self._retry_task = self._retry_task, None
        if retry is not None and retry is not asyncio.current_task():
            retry.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await retry
        await self.watchdog.stop()
        for server in (self._event_srv, self._hb_srv):
            if server:
                server.close()
        # Since Python 3.12 wait_closed() waits for open connections: close them.
        for writer in list(self._writers):
            writer.close()
        servers = (self._event_srv, self._hb_srv)
        self._event_srv = self._hb_srv = None
        for server in servers:
            if server:
                await server.wait_closed()
        _LOGGER.info("Galaxy SIA receiver stopped")

    async def _handle_event(self, reader, writer):
        """Receive one report: account, events with their text, end of data.

        Every valid block is acknowledged. Any invalid or unexpected block is
        rejected, which ends the connection without applying any event. The
        report ends with an end-of-data block, or (as on a Galaxy Dimension)
        with the panel closing the connection after its last acknowledged block;
        both apply the events received.
        """
        addr = writer.get_extra_info("peername")
        self._writers.add(writer)

        async def reply(block):
            if self.log_traffic:
                TRAFFIC.debug("SIA3 TX %s %s", addr, "ack" if block == _make_ack() else "reject")
            writer.write(block)
            await writer.drain()

        account = ""
        event = None  # the event block being collected
        text = ""  # ASCII text that belongs to `event`
        pending = []  # completed (event, text) pairs
        try:
            # readexactly handles fragmented and coalesced TCP frames.
            for _ in range(512):
                try:
                    # A panel may pause for several seconds before ending the report.
                    header = await asyncio.wait_for(
                        reader.readexactly(2), timeout=REPORT_BLOCK_TIMEOUT
                    )
                except (asyncio.IncompleteReadError, asyncio.TimeoutError) as exc:
                    if getattr(exc, "partial", b"") or not account:
                        raise
                    # Closed or silent between blocks: every block sent was
                    # acknowledged, so the panel will not send these again.
                    if event:
                        pending.append((event, text))
                    _LOGGER.debug(
                        "Report from %s ended by %s (%d events)",
                        addr,
                        "a timeout"
                        if isinstance(exc, asyncio.TimeoutError)
                        else "closing the connection",
                        len(pending),
                    )
                    self._apply(pending, account)
                    return
                if self._stopping:
                    return
                payload_len = header[0] - 0x40
                if payload_len < 0:
                    return await reply(_make_reject())
                rest = await asyncio.wait_for(reader.readexactly(payload_len + 1), timeout=10)
                parsed = _parse_block(header + rest)
                if self.log_traffic:
                    TRAFFIC.debug(
                        "SIA3 RX %s %s [%s]",
                        addr,
                        "invalid block"
                        if parsed is None
                        else f"0x{parsed[0]:02x} {parsed[1].decode('cp437')!r}",
                        _hexdump(header + rest),
                    )
                if parsed is None:
                    return await reply(_make_reject())
                cmd, payload = parsed
                if cmd == CMD_ACCOUNT_ID:
                    received = payload.decode("ascii", errors="replace").strip()
                    reason = self._account_rejection(received, account)
                    if reason:
                        _LOGGER.debug("Rejecting report from %s: %s", addr, reason)
                        return await reply(_make_reject())
                    _LOGGER.debug("Accepted account %s from %s", received, addr)
                    if event:
                        pending.append((event, text))
                        event, text = None, ""
                    account = received
                elif not account:
                    return await reply(_make_reject())
                elif cmd in (CMD_NEW_EVENT, CMD_OLD_EVENT):
                    if event:
                        pending.append((event, text))
                    event = _parse_new_event(payload)
                    if not event["event_code"]:
                        return await reply(_make_reject())
                    event["is_alarm"] = cmd == CMD_NEW_EVENT
                    text = ""
                elif cmd == CMD_ASCII:
                    if event:
                        text = (text + " " + decode_galaxy_text(payload)).strip()
                elif cmd == CMD_END_OF_DATA:
                    if event:
                        pending.append((event, text))
                    # Acknowledged, so the panel will not resend it: apply it even
                    # while stopping, or the events would be lost.
                    self._apply(pending, account)
                    await reply(_make_ack())
                    return
                else:
                    return await reply(_make_reject())
                await reply(_make_ack())
        except (
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            ConnectionResetError,
            BrokenPipeError,
        ):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    def _account_rejection(self, received, current):
        """Why an account block must be rejected, or None to accept it."""
        if not received.isdigit() or not 4 <= len(received) <= 8:
            return "malformed account block"
        if not self._allowed(received):
            return f"account {received} is not in the allowed accounts"
        if current and received != current:
            return f"account changed from {current} to {received} mid-session"
        return None

    def _apply(self, pending, account):
        for event, label in pending:
            if not self._event_heartbeat(event, label, account):
                self._state.update_from_event(event, ascii_text=label, account=account)

    def _event_heartbeat(self, event, text, account):
        """Treat an ``O`` RX event with ``[HEARTBT.]`` text as a heartbeat.

        The interval comes from an ``hh:mm`` in the text, else from the ``va``
        field in minutes. Returns False to process the event normally.
        """
        if not (
            self._event_heartbeat_enabled
            and self.watchdog.enabled
            and not event.get("is_alarm", True)
            and event.get("event_code") == "RX"
            and text.startswith("[HEARTBT.]")
        ):
            return False
        match = re.search(r"(\d{1,2}):(\d{2})(?!\d)", text)
        interval = 0
        if match and int(match[2]) < 60:
            interval = int(match[1]) * 3600 + int(match[2]) * 60
        if interval <= 0:
            value = str(event.get("value", ""))
            if value.isdigit():
                interval = int(value) * 60
        if interval <= 0:
            return False
        self.watchdog.heartbeat("sia_event", interval, account)
        return True

    async def _handle_heartbeat(self, reader, writer):
        """Receive one IP-check frame and echo it back as the acknowledgement.

        The panel closes the connection itself (after about 15 s). Closing it
        from this side makes the panel report IPCHECK ERR when its IP-check
        acknowledgement is set to data, so wait for the panel to close.
        """
        addr = writer.get_extra_info("peername")
        self._writers.add(writer)
        try:
            data = await asyncio.wait_for(reader.readexactly(HEARTBEAT_LEN), timeout=5)
            if self._stopping or data[0] != 0:
                return
            _LOGGER.debug("RX heartbeat from %s: [%s]", addr, _hexdump(data))
            account = data[1:9].decode("ascii", errors="replace").strip("\x00 ")
            if not account.isdigit() or not self._allowed(account):
                _LOGGER.debug(
                    "Ignoring IP-check heartbeat from %s: account %r not allowed", addr, account
                )
                return
            hw_id = data[9:15].hex()
            ts_raw = struct.unpack_from("<I", data, 15)[0]
            interval = struct.unpack_from("<I", data, 20)[0]
            panel_time = datetime.fromtimestamp(ts_raw, tz=timezone.utc).strftime(
                "%Y-%m-%d %H:%M:%S UTC"
            )
            self._state.update_heartbeat(hw_id, panel_time, interval, account, panel_epoch=ts_raw)
            self.watchdog.heartbeat("ip_check", interval, account)
            if self.log_traffic:
                TRAFFIC.debug("SIA3 IP-check RX %s [%s]", addr, _hexdump(data))
            writer.write(data)
            await writer.drain()
            if self.log_traffic:
                TRAFFIC.debug("SIA3 IP-check TX %s echo", addr)
            _LOGGER.debug("Heartbeat pong sent to %s", addr)
            if not self._stopping:
                await asyncio.wait_for(reader.read(1024), timeout=HEARTBEAT_CLOSE_TIMEOUT)
        except (
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            ConnectionResetError,
            BrokenPipeError,
        ):
            pass
        finally:
            self._writers.discard(writer)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
