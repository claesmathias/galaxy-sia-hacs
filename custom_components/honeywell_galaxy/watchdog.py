"""Passive SIA heartbeat monitoring, independent of outbound GX connections."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import datetime, timezone

from .issues import ConnectionIssue

_LOGGER = logging.getLogger(__name__)


def _plain_task(coro, name):
    return asyncio.create_task(coro, name=name)


class SIAWatchdog:
    """Marks the SIA connection lost when heartbeats stop arriving.

    ``create_task`` starts the monitoring task; setup passes Home Assistant's
    tracked background tasks, tests use plain asyncio tasks. When every
    heartbeat source is lost, ``connection_issue`` raises a Repairs issue; the
    next heartbeat clears it.
    """

    def __init__(
        self,
        state,
        *,
        enabled=True,
        threshold=2.0,
        create_task=_plain_task,
        connection_issue: ConnectionIssue | None = None,
    ):
        self.state = state
        self.connection_issue = connection_issue or ConnectionIssue()
        self._create_task = create_task
        self.enabled = enabled
        self.threshold = threshold
        self.sources = {}
        self._task = None

    def heartbeat(self, source, interval, account):
        if not self.enabled:
            return
        if interval <= 0:
            self.sources.pop(source, None)
            return
        previous = self.sources.get(source)
        self.sources[source] = {
            "seen": time.monotonic(),
            "interval": interval,
            "account": account,
            "lost": False,
        }
        self.state.panel.online = True
        self.state.panel.sia_online = True
        self.state.notify()
        self.connection_issue.set(False)
        if previous and previous["lost"]:
            self._emit(source, "connection_restored")
        # Restart the monitor if it ever ended, so a loss is still detected.
        if self._task is None or self._task.done():
            self._task = self._create_task(self._run(), "Galaxy SIA watchdog")

    def check(self):
        now = time.monotonic()
        for source, data in self.sources.items():
            if not data["lost"] and now - data["seen"] > data["interval"] * self.threshold:
                data["lost"] = True
                if all(item["lost"] for item in self.sources.values()):
                    self.state.panel.sia_online = False
                    self.state.set_offline()
                    self.state.notify()
                    self.connection_issue.set(True)
                self._emit(source, "connection_lost")

    def _emit(self, source, kind):
        restored = kind == "connection_restored"
        description = (
            f"SIA {source.replace('_', ' ')} connection {'restored' if restored else 'lost'}"
        )
        self.state.emit_event(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "code": "MSG",
                "desc": description,
                "ascii": description,
                "account": self.sources[source]["account"],
                "panel_ti": None,
                "is_alarm": False,
                "source": "watchdog",
                "heartbeat_source": source,
                "watchdog_event": kind,
                "category": "restore" if restored else "trouble",
                "priority": 2 if restored else 4,
            }
        )

    async def _run(self):
        while True:
            # Poll at most every five seconds, without altering the advertised interval.
            delay = min([5, *(item["interval"] * self.threshold for item in self.sources.values())])
            await asyncio.sleep(delay)
            try:
                self.check()
            except Exception:
                # One failed check must not end the monitoring.
                _LOGGER.exception("SIA watchdog check failed")

    async def stop(self):
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.sources.clear()
        self.connection_issue.set(False)
