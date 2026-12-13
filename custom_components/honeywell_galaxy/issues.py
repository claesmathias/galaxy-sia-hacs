"""Repairs issues: a busy receiver port, lost or missing panel connections.

Each connection (SIA4, SIA3 heartbeats) gets a :class:`ConnectionIssue`
that its runtime marks lost or restored. The issue appears under Settings →
System → Repairs only after a sustained outage (each runtime decides when),
and clears itself when the connection comes back or is stopped. Issues are
not persistent, so a restart starts clean.

The issue registry is imported lazily so the runtimes stay importable in the
lightweight test suite, where no ``ConnectionIssue`` reports anywhere.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from .const import (
    CONF_PANEL_IP,
    CONF_SIA4_PORT,
    DEFAULT_SIA4_PORT,
    DOMAIN,
)

TROUBLESHOOTING_URL = "https://github.com/claesmathias/galaxy-sia-hacs#troubleshooting"
RESET_URL = "https://github.com/claesmathias/galaxy-sia-hacs#alarms-tamper-and-reset"

# How long each connection must be down before Repairs shows it.
SIA4_SECONDS_BEFORE_ISSUE = 120


class ConnectionIssue:
    """Raises a connection's Repairs issue once per outage, and clears it."""

    def __init__(self, report: Callable[[bool], None] | None = None):
        self._report = report
        self.raised = False

    def set(self, lost: bool) -> None:
        if lost == self.raised:
            return
        self.raised = lost
        if self._report is not None:
            self._report(lost)


def connection_issue(hass, entry, connection: str) -> ConnectionIssue:
    """The ``ConnectionIssue`` for ``connection`` ("sia4" or "sia3")."""
    return ConnectionIssue(partial(_report_connection, hass, entry, connection))


def _report_connection(hass, entry, connection: str, lost: bool) -> None:
    from homeassistant.helpers import issue_registry as ir

    issue_id = f"connection_lost_{connection}_{entry.entry_id}"
    if not lost:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    opts = {**entry.data, **entry.options}
    port = opts.get(CONF_SIA4_PORT, DEFAULT_SIA4_PORT) if connection == "sia4" else None
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=f"connection_lost_{connection}",
        translation_placeholders={
            "name": entry.title,
            "address": f"{opts.get(CONF_PANEL_IP, '')}:{port}" if port else "",
        },
        learn_more_url=TROUBLESHOOTING_URL,
    )


def receiver_issue(hass, entry, exc) -> None:
    """Raise (or clear) a Repairs issue for an unbindable receiver port."""
    from homeassistant.helpers import issue_registry as ir

    issue_id = f"receiver_port_{entry.entry_id}"
    if exc is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="receiver_port_in_use" if exc.in_use else "receiver_port_failed",
        translation_placeholders={"address": f"{exc.listen_ip}:{exc.port}"},
        learn_more_url=TROUBLESHOOTING_URL,
    )


def no_connection_issue(hass, entry, raised: bool) -> None:
    """Raise (or clear) the issue for an entry with no connection switched on."""
    from homeassistant.helpers import issue_registry as ir

    issue_id = f"no_connection_{entry.entry_id}"
    if not raised:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="no_connection",
        translation_placeholders={"name": entry.title},
        learn_more_url=TROUBLESHOOTING_URL,
    )


def reset_required_issue(hass, entry, group: str, raised: bool) -> None:
    """Raise (or clear) the issue for a group the panel says needs a reset."""
    from homeassistant.helpers import issue_registry as ir

    issue_id = f"reset_required_{entry.entry_id}_{group}"
    if not raised:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="reset_required",
        translation_placeholders={"name": entry.title, "group": group},
        learn_more_url=RESET_URL,
    )
