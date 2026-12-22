"""Optional log of the raw panel traffic (TX/RX), for troubleshooting.

Off by default. When the *Log panel traffic* option is on for an entry, every
SIA4 request and reply and every SIA3 block and reply is written at DEBUG level
to the ``custom_components.honeywell_galaxy.traffic`` logger. The option sets
only that logger's level, and resets it when the last entry turns it off, so
Home Assistant's own *Enable debug logging* keeps working either way.

Each connection checks its own ``log_traffic`` flag before logging, so turning
on debug logging for the integration does not log traffic by itself.

The SIA4 login block carries the PIN: it is always logged as ``login (PIN
hidden)``, never its bytes.
"""

from __future__ import annotations

import logging

LOGGER = logging.getLogger(f"{__package__}.traffic")

_entries: set[str] = set()


def set_enabled(entry_id: str, enabled: bool) -> None:
    """Turn traffic logging on or off for one entry."""
    if enabled:
        _entries.add(entry_id)
    else:
        _entries.discard(entry_id)
    LOGGER.setLevel(logging.DEBUG if _entries else logging.NOTSET)


def show(data: bytes) -> str:
    """A block's data for the log: ``COMMAND*result``, text where printable.

    The command part is ASCII; a binary result (bitmaps, the clock) is shown
    as hex after the ``*``.
    """
    star = data.find(b"*")
    head, tail = (data, b"") if star < 0 else (data[:star], data[star + 1 :])
    text = _printable(head) or head.hex(" ")
    if star < 0:
        return text
    return f"{text}*{_printable(tail) or tail.hex(' ')}" if tail else f"{text}*"


def _printable(data: bytes) -> str:
    """``data`` as text when it is all printable ASCII, else ""."""
    if data and all(0x20 <= byte < 0x7F for byte in data):
        return data.decode("ascii")
    return ""
