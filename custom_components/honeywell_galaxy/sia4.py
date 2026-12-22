r"""Galaxy SIA Level 4 control protocol (TCP 10005).

A plaintext SIA DC-03 block protocol. It is unrelated to the SIA DC-09
``"SIA-DCS"``/CRC-16 format.
The panel must have SIA4 control enabled for Ethernet, with encryption for SIA
control switched off.

Block layout::

    +--------+----------+----------------+----------+
    | header | function |  data (N)      | checksum |
    +--------+----------+----------------+----------+
     header:   bit7 = 0, bit6 = acknowledge-request (always set), bits5-0 = N
     function: one ASCII byte
     data:     0-63 bytes
     checksum: 0xFF XOR every preceding byte

An empty block is three bytes, e.g. ``40 38 87`` (function ``8``, N = 0).

Session: the client connects and speaks first; the panel never sends
unsolicited blocks. Exchanges are strictly one request, one reply. The login
is ``? <PIN>*1`` and is answered by ``@`` (e.g. ``AL4B15``); the PIN is the
panel's six-digit remote-access PIN, sent in cleartext.

Reads are answered with the same function code, the echoed request, ``*`` and
the (possibly binary) result. Writes are answered with an empty ``8`` block,
or ``9`` when the panel refuses; panels set to the alternate control blocks
answer ``0x08`` / ``0x09`` instead, which are accepted the same way.

=========  ====  ====================  ========================================
Command    Fn    Request               Result
=========  ====  ====================  ========================================
version    X     ``VN``                16 ASCII chars, e.g. ``FLEX-020  V.3.52``
clock      X     ``TD``                7 bytes: hh mm DD MM YYYY(u16be) ss
set clock  X     ``TD*<7 bytes>``      ``8`` or an echoed ``TD*`` (both accepted)
zones      X     ``ZS1``               10-byte bitmap, 1 = open/tamper/mask/fault
zone attr  X     ``ZS101``/``ZS501``   10-byte bitmaps: zone alarm / zone omit
zone open  X     ``ZS201``             bitmap, 1 = open (true open/closed)
zone tamp  X     ``ZS301``             bitmap, 1 = tamper
zone flt   X     ``ZS701``             bitmap, 1 = fault
groups     C     ``SA92``              one ASCII digit per group, see below
alarms     C     ``SA91``              per group: 0 normal, 1 alarm, 2 reset required
outputs    C     ``OR1000``            3-byte bitmap, 1 = on
set group  C     ``SA<g>*<v>``         ``8``; v = 0 unset, 1 full, 2 part set,
                                       3 reset, 4 abort, 5 forced set *
omit zone  C     ``SB<zone>*<v>``      ``8``; v = 1 omit, 0 restore *
outputs    C     ``OR<f>*<v>[G<g>]``   ``8``; all outputs of function f (in
                                       group g), v = 1 on, 0 off *
=========  ====  ====================  ========================================

\* Documented by the openGalaxy project (https://github.com/mkontsek/openGalaxy,
Galaxy.cpp/Galaxy.hpp), but not yet seen on the wire from a Flex. Optional
reads the panel refuses are skipped until the integration is reloaded.

A request that fails half-way (timeout, transport error, corrupt reply) closes
the connection: a late reply would otherwise be taken as the answer to the
next request. The caller then reconnects.

Bitmaps: byte *n* is RIO *n* on line 1 and bit *k* (LSB first) is point *k+1*,
so address ``1RRP`` is byte ``RR``, bit ``P-1`` (see :func:`decode_bitmap`).

``SA92`` digits: 0 not ready, 1 set, 2 part set, 3 ready, 4 time locked.

``SA91`` digits: 0 normal, 1 alarm, 2 reset required. Which group commands
the panel accepts depends on both digits (:data:`VALID_GROUP_COMMANDS`).

Night setting has no SIA4 command. Abort is not sent. Logins and reads leave
no entry in the panel's event log; a clock write logs R.TIMESET.

Resetting over SIA4 also needs the panel's Engineer Access option 48.2 set to
*Full SIA access*; with *Limited SIA access* the panel refuses resets after an
alarm. A tamper alarm cannot be reset until the tamper is restored.

Security: anyone who can reach port 10005 and knows the PIN can unset the
panel, so restrict SIA4 to Home Assistant's address on the panel. The login
block embeds the PIN, and transport exceptions can echo request bytes, so this
module never logs the login block or a transport error message. Other blocks
are logged only with the *Log panel traffic* option (see :mod:`.traffic`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from . import traffic

_LOGGER = logging.getLogger(__name__)

# Function codes (ASCII)
FN_LOGIN = 0x3F  # '?'  client -> panel
FN_LOGIN_REPLY = 0x40  # '@'  panel -> client
FN_CONTROL = 0x43  # 'C'  group/output commands
FN_EXTENDED = 0x58  # 'X'  zone status, version, time/date
FN_ACK = 0x38  # '8'  empty acknowledge (after a write)
FN_REJECT = 0x39  # '9'  reject
FN_ALT_ACK = 0x08  # acknowledge on panels set to the alternate control blocks
FN_ALT_REJECT = 0x09  # reject, alternate control block
ACKS = frozenset((FN_ACK, FN_ALT_ACK))
REJECTS = frozenset((FN_REJECT, FN_ALT_REJECT))

ACK_BIT = 0x40  # acknowledge-request flag, set on every block
STAR = 0x2A  # '*' separator between command and value/result

# Group command values for SA<g>*<v>. Abort (4) is never sent.
GROUP_UNSET = 0
GROUP_FULL_SET = 1
GROUP_PART_SET = 2
GROUP_RESET = 3
GROUP_ABORT = 4
GROUP_FORCE_SET = 5

# SA91 group alarm digits.
GROUP_ALARM_NORMAL = 0
GROUP_ALARM_ACTIVE = 1
GROUP_ALARM_RESET_REQUIRED = 2

# The group commands the panel accepts, by (SA91 alarm digit, SA92 state
# digit), from the documented SIA4 group command reference:
#
#   alarm \ state   0 not ready   1 set   2 part set   3 ready    4 time locked
#   0 normal        5             0       0            1, 2       none
#   1 alarm         5             0       0            1, 2       0
#   2 reset req.    3, 5          3, 0    3, 0         3, 1, 2    3
VALID_GROUP_COMMANDS: dict[tuple[int, int], frozenset[int]] = {
    (0, 0): frozenset({5}),
    (0, 1): frozenset({0}),
    (0, 2): frozenset({0}),
    (0, 3): frozenset({1, 2}),
    (0, 4): frozenset(),
    (1, 0): frozenset({5}),
    (1, 1): frozenset({0}),
    (1, 2): frozenset({0}),
    (1, 3): frozenset({1, 2}),
    (1, 4): frozenset({0}),
    (2, 0): frozenset({3, 5}),
    (2, 1): frozenset({3, 0}),
    (2, 2): frozenset({3, 0}),
    (2, 3): frozenset({3, 1, 2}),
    (2, 4): frozenset({3}),
}


def group_command_allowed(alarm: int | None, state: int | None, value: int) -> bool:
    """Whether the panel accepts group command ``value`` in this state.

    An unknown alarm or state digit (not polled yet, or outside the table)
    allows the command: the panel then decides.
    """
    allowed = VALID_GROUP_COMMANDS.get((alarm, state))
    return allowed is None or value in allowed


def _fn(function: int) -> str:
    """Printable function code for logs (e.g. 'C', 'X', '?')."""
    return chr(function) if 0x20 <= function < 0x7F else f"0x{function:02x}"


class SIA4Error(Exception):
    """A SIA4 protocol or transport failure (never carries credential bytes)."""


class SIA4RejectError(SIA4Error):
    """The panel rejected a command (reject block, or no acknowledge)."""


class SIA4ConnectionError(SIA4Error):
    """The connection failed or is closed; nothing was learned from the panel."""


class SIA4TimeoutError(SIA4ConnectionError):
    """The panel did not answer in time."""


def build_block(function: int, data: bytes) -> bytes:
    """Frame one SIA4 block. ``data`` must be at most 63 bytes."""
    if not 0 <= len(data) <= 0x3F:
        raise ValueError("SIA4 data length out of range")
    header = ACK_BIT | len(data)
    body = bytes((header, function)) + data
    checksum = 0xFF
    for byte in body:
        checksum ^= byte
    return body + bytes((checksum,))


def parse_block(buffer: bytes) -> Optional[tuple[int, bytes, bytes]]:
    """Parse the first block in ``buffer``.

    Returns ``(function, data, remainder)`` or ``None`` when more bytes are
    needed. Raises :class:`SIA4Error` on a checksum mismatch.
    """
    if len(buffer) < 3:
        return None
    length = buffer[0] & 0x3F
    total = length + 3
    if len(buffer) < total:
        return None
    frame = buffer[:total]
    checksum = 0xFF
    for byte in frame[:-1]:
        checksum ^= byte
    if checksum != frame[-1]:
        raise SIA4Error("SIA4 checksum mismatch")
    return frame[1], frame[2:-1], buffer[total:]


def _split_result(data: bytes) -> tuple[bytes, bytes]:
    """Split an echoed reply ``COMMAND * RESULT`` into (command, result)."""
    star = data.find(STAR)
    if star < 0:
        return data, b""
    return data[:star], data[star + 1 :]


def build_login(pin: str) -> bytes:
    """Build the login block ``? <PIN>*1``. Caller keeps the PIN short-lived."""
    if not pin or not pin.isascii() or not pin.isdigit():
        raise ValueError("SIA4 PIN must be ASCII digits")
    return build_block(FN_LOGIN, pin.encode("ascii") + b"*1")


def build_group_command(group: int, value: int) -> bytes:
    """Build ``C SA<group>*<value>``: unset, full/part set, reset or force.

    Groups are numbered 1-32 (A1 = 1 ... D8 = 32), as in openGalaxy.
    """
    if not 1 <= group <= 32:
        raise ValueError("SIA4 group out of range")
    if value not in range(6):
        raise ValueError("SIA4 group command value out of range")
    data = b"SA%d*%d" % (group, value)
    return build_block(FN_CONTROL, data)


def build_zone_omit(zone: int, omit: bool) -> bytes:
    """Build ``C SB<zone>*<1|0>`` to omit or restore one zone."""
    if not 1001 <= int(zone) <= 4158:
        raise ValueError("SIA4 zone out of range")
    return build_block(FN_CONTROL, b"SB%d*%d" % (int(zone), 1 if omit else 0))


def build_output_function(function: int, on: bool, group: int = 0) -> bytes:
    """Build ``C OR<function>*<1|0>[G<group>]``: every output of one function.

    Group 0 (or none) means the outputs of that function in all groups. The
    outputs follow their normal programming, as when the panel drives them.
    """
    if not 1 <= int(function) <= 100:
        raise ValueError("SIA4 output function out of range")
    if not 0 <= int(group) <= 32:
        raise ValueError("SIA4 group out of range")
    data = b"OR%d*%d" % (int(function), 1 if on else 0)
    if group:
        data += b"G%d" % int(group)
    return build_block(FN_CONTROL, data)


def build_read(command: bytes, *, extended: bool) -> bytes:
    """Build a read request for one of the poll commands."""
    return build_block(FN_EXTENDED if extended else FN_CONTROL, command)


def encode_td(when: datetime) -> bytes:
    """Encode a panel clock value as the 7-byte TD payload (local time)."""
    year = when.year
    return bytes(
        (
            when.hour,
            when.minute,
            when.day,
            when.month,
            (year >> 8) & 0xFF,
            year & 0xFF,
            when.second,
        )
    )


def build_time_write(when: datetime) -> bytes:
    """Build ``X TD*<7 bytes>`` to set the panel clock."""
    return build_block(FN_EXTENDED, b"TD*" + encode_td(when))


def decode_td(payload: bytes) -> Optional[tuple[int, int, int, int, int, int]]:
    """Decode a TD result into (year, month, day, hour, minute, second)."""
    if len(payload) < 7:
        return None
    hour, minute, day, month = payload[0], payload[1], payload[2], payload[3]
    year = (payload[4] << 8) | payload[5]
    second = payload[6]
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour < 24 and minute < 60):
        return None
    return year, month, day, hour, minute, second


def decode_bitmap(result: bytes, *, line: int = 1) -> set[int]:
    """Decode a zone/output bitmap into a set of ``1RRZ`` style addresses.

    Byte ``n`` is RIO ``n``; bit ``k`` (LSB first) is input/output ``k+1``.
    Address = ``line*1000 + rio*10 + position`` (confirmed for line 1).
    """
    active: set[int] = set()
    for rio, byte in enumerate(result):
        for bit in range(8):
            if byte & (1 << bit):
                active.add(line * 1000 + rio * 10 + (bit + 1))
    return active


def bitmap_addresses(count_rios: int = 10, *, line: int = 1) -> list[int]:
    """All addresses a 10-byte bitmap can represent, in order."""
    return [line * 1000 + rio * 10 + (bit + 1) for rio in range(count_rios) for bit in range(8)]


def decode_group_digits(result: bytes) -> list[int]:
    """Decode an ``SA9x`` reply (one ASCII digit per group, A1 first)."""
    return [byte - 0x30 for byte in result if 0x30 <= byte <= 0x39]


# Group readiness/state digits returned by SA92.
GROUP_STATE_NOT_READY = 0
GROUP_STATE_SET = 1
GROUP_STATE_PART_SET = 2
GROUP_STATE_READY = 3
GROUP_STATE_TIME_LOCKED = 4


@dataclass
class SIA4Poll:
    """A decoded snapshot from one poll cycle."""

    zones_open: set[int] = field(default_factory=set)
    zone_alarm: set[int] = field(default_factory=set)
    zone_omit: set[int] = field(default_factory=set)
    # None when not polled, or when the panel does not support the read.
    zones_true_open: Optional[set[int]] = None
    zone_tamper: Optional[set[int]] = None
    zone_fault: Optional[set[int]] = None
    outputs_on: set[int] = field(default_factory=set)
    group_state: list[int] = field(default_factory=list)
    group_alarm: list[int] = field(default_factory=list)
    version: str = ""


def interpret_group_state(value: int) -> tuple[bool, bool]:
    """Return (armed, part_set) for an SA92 digit."""
    if value == GROUP_STATE_SET:
        return True, False
    if value == GROUP_STATE_PART_SET:
        return True, True
    return False, False


# Poll commands sent each cycle. The zone-attribute polls (ZS101/ZS501) are
# only sent when their option is enabled.
POLL_ZONE_STATE = b"ZS1"
POLL_ZONE_ALARM = b"ZS101"
POLL_ZONE_OMIT = b"ZS501"
POLL_ZONE_TRUE_OPEN = b"ZS201"
POLL_ZONE_TAMPER = b"ZS301"
POLL_ZONE_FAULT = b"ZS701"
POLL_GROUP_STATE = b"SA92"
POLL_GROUP_ALARM = b"SA91"
POLL_OUTPUTS = b"OR1000"
CMD_VERSION = b"VN"
CMD_TIME = b"TD"


# An optional read is turned off after this many timeouts in a row.
OPTIONAL_READ_TIMEOUTS = 3


class SIA4Connection:
    """One framed, plaintext TCP connection to the panel's SIA4 port.

    Exchanges are strictly request/reply: the caller sends one block and awaits
    the matching reply. The panel acknowledges writes with an empty '8' block.
    """

    def __init__(self, host: str, port: int, *, timeout: float = 8.0):
        self._host, self._port = host.strip(), port
        self._timeout = timeout
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._buffer = b""
        self._lock = asyncio.Lock()
        # Log every block sent and received (the login without its PIN).
        self.log_traffic = False

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> None:
        _LOGGER.debug("SIA4 opening TCP connection to %s:%s", self._host, self._port)
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port), self._timeout
            )
        except (OSError, asyncio.TimeoutError) as exc:
            # Never echo the transport message; it can carry request bytes.
            _LOGGER.debug("SIA4 TCP connect failed (%s)", type(exc).__name__)
            raise SIA4ConnectionError(f"SIA4 connect failed ({type(exc).__name__})") from None
        self._buffer = b""

    async def close(self) -> None:
        writer, self._writer, self._reader = self._writer, None, None
        if writer is None:
            return
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), timeout=1)
        except (OSError, asyncio.TimeoutError, asyncio.CancelledError):
            pass

    def _abort(self) -> None:
        """Drop the connection at once, discarding any unread bytes."""
        writer, self._writer, self._reader = self._writer, None, None
        self._buffer = b""
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.close()

    async def _read_block(self) -> tuple[int, bytes]:
        while True:
            try:
                parsed = parse_block(self._buffer)
            except SIA4Error:
                # A corrupt stream: the next block boundary is unknown.
                raise SIA4ConnectionError("SIA4 checksum mismatch") from None
            if parsed is not None:
                function, data, self._buffer = parsed
                return function, data
            if self._reader is None:
                raise SIA4ConnectionError("SIA4 connection is closed")
            try:
                chunk = await asyncio.wait_for(self._reader.read(256), timeout=self._timeout)
            except asyncio.TimeoutError:
                raise SIA4TimeoutError("SIA4 read timed out") from None
            except OSError as exc:
                raise SIA4ConnectionError(f"SIA4 read failed ({type(exc).__name__})") from None
            if not chunk:
                raise SIA4ConnectionError("SIA4 connection closed by panel")
            self._buffer += chunk

    async def exchange(self, block: bytes) -> tuple[int, bytes]:
        """Send one block and return the next (function, data) reply.

        Any failure before the reply is read, cancellation included, closes the
        connection, so a late reply is never matched to a later request.
        """
        async with self._lock:
            if self._writer is None:
                raise SIA4ConnectionError("SIA4 connection is closed")
            if self.log_traffic:
                # The login block's payload is the PIN: never log it.
                traffic.LOGGER.debug(
                    "SIA4 TX %s %s",
                    _fn(block[1]),
                    "login (PIN hidden)" if block[1] == FN_LOGIN else traffic.show(block[2:-1]),
                )
            try:
                try:
                    self._writer.write(block)
                    await asyncio.wait_for(self._writer.drain(), timeout=self._timeout)
                except (OSError, asyncio.TimeoutError) as exc:
                    raise SIA4ConnectionError(f"SIA4 write failed ({type(exc).__name__})") from None
                function, data = await self._read_block()
            except BaseException as exc:
                self._abort()
                if self.log_traffic:
                    traffic.LOGGER.debug("SIA4 RX nothing (%s)", type(exc).__name__)
                raise
            if self.log_traffic:
                traffic.LOGGER.debug(
                    "SIA4 RX %s %s", _fn(function), traffic.show(data) or "(empty)"
                )
            return function, data


class SIA4Client:
    """High-level SIA4 operations over a persistent connection.

    The PIN is held only to re-authenticate on reconnect; it is never logged.
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        timeout: float = 8.0,
        connection_factory=None,
    ):
        self._host, self._port = host, port
        self._timeout = timeout
        # Resolve lazily so tests can patch SIA4Connection on the module.
        self._factory = connection_factory or SIA4Connection
        self._pin: Optional[str] = None
        self._conn: Optional[SIA4Connection] = None
        self._log_traffic = False
        self.version = ""
        # Optional reads the panel refused; skipped from then on.
        self.unsupported_reads: set[bytes] = set()
        # Consecutive timeouts per optional read, cleared when it answers.
        self._read_timeouts: dict[bytes, int] = {}

    def set_pin(self, pin: str) -> None:
        if not pin or not str(pin).isascii() or not str(pin).isdigit():
            raise ValueError("SIA4 PIN must be ASCII digits")
        self._pin = str(pin)

    @property
    def log_traffic(self) -> bool:
        return self._log_traffic

    @log_traffic.setter
    def log_traffic(self, enabled: bool) -> None:
        """Log the panel traffic from now on, on this and later connections."""
        self._log_traffic = bool(enabled)
        if self._conn is not None:
            self._conn.log_traffic = self._log_traffic

    @property
    def has_pin(self) -> bool:
        return self._pin is not None

    @property
    def connected(self) -> bool:
        return self._conn is not None and self._conn.connected

    async def connect(self) -> None:
        """Open the connection and log in."""
        if self._pin is None:
            raise SIA4Error("SIA4 PIN is not set")
        conn = self._factory(self._host, self._port, timeout=self._timeout)
        conn.log_traffic = self._log_traffic
        await conn.connect()
        _LOGGER.debug("SIA4 sending login (PIN redacted)")
        try:
            function, data = await conn.exchange(build_login(self._pin))
        except Exception:
            await conn.close()
            raise
        if function != FN_LOGIN_REPLY:
            await conn.close()
            _LOGGER.debug("SIA4 login rejected: reply fn=%s", _fn(function))
            raise SIA4RejectError("SIA4 login was not accepted")
        self._conn = conn
        # The reply (e.g. 'AL4B15') carries no credential and is safe to log.
        _LOGGER.debug("SIA4 login accepted (reply=%r)", data)

    async def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            await conn.close()

    async def _read(self, command: bytes, *, extended: bool) -> bytes:
        if self._conn is None:
            raise SIA4ConnectionError("SIA4 connection is closed")
        function, data = await self._conn.exchange(build_read(command, extended=extended))
        if function in REJECTS:
            raise SIA4RejectError("SIA4 read was rejected")
        echoed, result = _split_result(data)
        if echoed != command:
            raise SIA4Error("SIA4 reply did not echo the request")
        return result

    async def _write(self, block: bytes) -> None:
        if self._conn is None:
            raise SIA4ConnectionError("SIA4 connection is closed")
        function, data = await self._conn.exchange(block)
        if function in ACKS:
            return
        if function in REJECTS:
            raise SIA4RejectError("SIA4 command was rejected")
        # Some writes (e.g. TD) are echoed rather than bare-acknowledged.
        raise SIA4Error("SIA4 write was not acknowledged")

    async def read_version(self) -> str:
        self.version = (
            (await self._read(CMD_VERSION, extended=True)).decode("ascii", "replace").strip()
        )
        return self.version

    async def read_time(self):
        return decode_td(await self._read(CMD_TIME, extended=True))

    async def set_time(self, when: datetime) -> None:
        # The panel echoes TD writes instead of a bare ack; accept either.
        if self._conn is None:
            raise SIA4ConnectionError("SIA4 connection is closed")
        _LOGGER.debug("SIA4 writing panel clock %s", when.isoformat())
        function, data = await self._conn.exchange(build_time_write(when))
        if function not in (*ACKS, FN_EXTENDED):
            raise SIA4Error("SIA4 time write was not acknowledged")

    async def group_command(self, group: int, value: int) -> None:
        _LOGGER.debug("SIA4 group command: group=%d value=%d", group, value)
        await self._write(build_group_command(group, value))

    async def zone_omit(self, zone: int, omit: bool) -> None:
        _LOGGER.debug("SIA4 zone omit: zone=%d omit=%s", zone, omit)
        await self._write(build_zone_omit(zone, omit))

    async def output_function(self, function: int, on: bool, group: int = 0) -> None:
        _LOGGER.debug("SIA4 output function: function=%d on=%s group=%d", function, on, group)
        await self._write(build_output_function(function, on, group))

    async def _optional_read(self, command: bytes) -> Optional[set[int]]:
        """A bitmap read some panels may not support: None when refused.

        A read the panel refuses (a reject block, or a reply that is not its
        answer) is remembered and not sent again. A connection failure drops
        the session but never turns the read off: a network outage or a panel
        restart hits whichever read is in flight. Only a read that times out
        OPTIONAL_READ_TIMEOUTS times in a row, with no answer in between, is
        taken as one the panel ignores.
        """
        if command in self.unsupported_reads:
            return None
        try:
            result = decode_bitmap(await self._read(command, extended=True))
        except SIA4TimeoutError:
            count = self._read_timeouts.get(command, 0) + 1
            self._read_timeouts[command] = count
            if count >= OPTIONAL_READ_TIMEOUTS:
                self.unsupported_reads.add(command)
                _LOGGER.warning(
                    "SIA4 %s not answered %d times in a row; no longer polled",
                    command.decode(),
                    count,
                )
            raise
        except SIA4ConnectionError:
            raise
        except SIA4Error as exc:
            self.unsupported_reads.add(command)
            _LOGGER.warning(
                "SIA4 %s not supported by the panel (%s); no longer polled",
                command.decode(),
                type(exc).__name__,
            )
            return None
        self._read_timeouts.pop(command, None)
        return result

    async def poll(
        self,
        *,
        zone_alarm: bool,
        zone_omit: bool,
        zone_true_open: bool = False,
        zone_tamper: bool = False,
        zone_fault: bool = False,
    ) -> SIA4Poll:
        """Run one poll cycle and return the decoded snapshot."""
        snapshot = SIA4Poll()
        snapshot.zones_open = decode_bitmap(await self._read(POLL_ZONE_STATE, extended=True))
        if zone_true_open:
            snapshot.zones_true_open = await self._optional_read(POLL_ZONE_TRUE_OPEN)
        if zone_tamper:
            snapshot.zone_tamper = await self._optional_read(POLL_ZONE_TAMPER)
        if zone_fault:
            snapshot.zone_fault = await self._optional_read(POLL_ZONE_FAULT)
        if zone_alarm:
            snapshot.zone_alarm = decode_bitmap(await self._read(POLL_ZONE_ALARM, extended=True))
        if zone_omit:
            snapshot.zone_omit = decode_bitmap(await self._read(POLL_ZONE_OMIT, extended=True))
        snapshot.group_state = decode_group_digits(
            await self._read(POLL_GROUP_STATE, extended=False)
        )
        snapshot.group_alarm = decode_group_digits(
            await self._read(POLL_GROUP_ALARM, extended=False)
        )
        snapshot.outputs_on = decode_bitmap(await self._read(POLL_OUTPUTS, extended=False))
        snapshot.version = self.version
        _LOGGER.debug(
            "SIA4 poll: groups=%s alarms=%s open=%s tamper=%s fault=%s alarm=%s omit=%s outputs_on=%s",
            snapshot.group_state,
            snapshot.group_alarm,
            sorted(
                snapshot.zones_open
                if snapshot.zones_true_open is None
                else snapshot.zones_true_open
            ),
            None if snapshot.zone_tamper is None else sorted(snapshot.zone_tamper),
            None if snapshot.zone_fault is None else sorted(snapshot.zone_fault),
            sorted(snapshot.zone_alarm),
            sorted(snapshot.zone_omit),
            sorted(snapshot.outputs_on),
        )
        return snapshot
