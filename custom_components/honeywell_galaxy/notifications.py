"""Bounded local delivery of newly received SIA3 events through HA services."""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
import logging
import re
import time

from .const import (
    ALARM_CODES,
    ARM_CODES,
    CONF_NOTIFICATIONS_ENABLED,
    CONF_NOTIFY_CATEGORIES,
    CONF_NOTIFY_CODES,
    CONF_NOTIFY_CRITICAL,
    CONF_NOTIFY_DEFAULT_PRIORITY,
    CONF_NOTIFY_DEVICE_MODE,
    CONF_NOTIFY_DEVICES,
    CONF_NOTIFY_PRIORITY,
    CONF_NOTIFY_RETRIES,
    CONF_NOTIFY_SERVICES,
    CONF_NOTIFY_TITLE,
    CONF_SITE_NAME,
    CONF_WATCHDOG_NOTIFY,
    DEFAULT_PRIORITY_CODES,
    DISARM_CODES,
    EVENT_SIA,
    RESTORE_CODES,
    TROUBLE_CODES,
    TROUBLE_RESTORE_CODES,
)

_LOGGER = logging.getLogger(__name__)


def mobile_devices(hass):
    """Discover registered Companion app actions without contacting devices."""
    return sorted(
        f"notify.{name}"
        for name in hass.services.async_services().get("notify", {})
        if name.startswith("mobile_app_")
    )


def notification_destinations(hass, config):
    """Keep legacy actions opt-in; never broaden a selected device list."""
    mode = config.get(CONF_NOTIFY_DEVICE_MODE, "actions")
    if mode == "all":
        return mobile_devices(hass)
    if mode == "selected":
        available = set(mobile_devices(hass))
        return sorted(set(config.get(CONF_NOTIFY_DEVICES, [])) & available)
    return list(dict.fromkeys(config.get(CONF_NOTIFY_SERVICES, ["persistent_notification.create"])))


def category(code):
    if code in ALARM_CODES:
        return "alarm"
    if code in RESTORE_CODES or code in TROUBLE_RESTORE_CODES:
        return "restore"
    if code in TROUBLE_CODES:
        return "trouble"
    if code in ARM_CODES or code in DISARM_CODES:
        return "arming"
    return "system"


def _level(value):
    try:
        level = int(value)
    except (ValueError, TypeError):
        return 5
    return level if 1 <= level <= 5 else 5


def event_priority(code, config):
    mode = str(config.get(CONF_NOTIFY_PRIORITY, "event"))
    if mode != "event":
        return _level(mode)
    for level, defaults in DEFAULT_PRIORITY_CODES.items():
        codes = (
            str(config.get(f"notify_priority_{level}", defaults)).upper().replace(",", " ").split()
        )
        if code in codes:
            return level
    return _level(config.get(CONF_NOTIFY_DEFAULT_PRIORITY, 5))


def mobile_priority_data(priority, critical=False):
    # Critical delivery must be explicitly opted into; priority 5 alone does not
    # request bypassing an iPhone's mute/DND settings.
    data = {
        "priority": "high" if priority >= 4 else "normal",
        "push": {
            "interruption-level": "passive"
            if priority <= 2
            else "active"
            if priority == 3
            else "time-sensitive"
        },
    }
    if priority >= 4:
        data["ttl"] = 0
    if priority == 5 and critical:
        data["push"] = {
            "interruption-level": "critical",
            "sound": {"name": "default", "critical": 1, "volume": 1.0},
        }
    return data


def format_notification_text(event):
    """Use SIA-Server's ASCII-first notification layout."""
    if event.get("source") == "watchdog":
        return event["ascii"]
    event_time = event.get("panel_ti") or "??"
    text = event.get("ascii")
    zone = event.get("zone")
    if text:
        message = f"{event_time} {text}"
        if zone is not None and not re.search(
            r"(?<!\d)" + re.escape(str(zone)) + r"(?!\d)", str(text)
        ):
            message += f" (Zone {zone})"
        return message.strip()
    message = str(event_time)
    if event.get("code"):
        message += f" Event: {event['code']} ({event.get('desc', '')})"
    for key, label in (
        ("user", "User"),
        ("zone", "Zone"),
        ("group", "Area"),
        ("peripheral", "Peripheral"),
        ("value", "Value"),
    ):
        value = event.get(key)
        if value is not None and value != "":
            if key in ("user", "group", "peripheral"):
                value = str(value).lstrip("0") or "0"
            message += f" {label}: {value}"
    return message.strip()


class GalaxyNotifications:
    def __init__(self, hass, entry_id, state, config):
        self.hass, self.entry_id, self.config = hass, entry_id, config
        self.queue = asyncio.Queue(maxsize=100)
        self._pending = []
        self._sequence = itertools.count()
        self._seen = {}
        self._unsubscribe = state.register_event_listener(self.receive)
        self._task = None

    def start(self) -> None:
        # A tracked background task: Home Assistant cancels it on shutdown.
        self._task = self.hass.async_create_background_task(self._run(), "Galaxy SIA notifications")

    def receive(self, event):
        now = time.monotonic()
        self._seen = {k: t for k, t in self._seen.items() if now - t < 30}
        # Suppress retransmissions with panel timestamps, not untimed events.
        key = tuple((k, str(v)) for k, v in sorted(event.items()) if k != "time")
        if event.get("panel_ti") and key in self._seen:
            return
        self._seen[key] = now
        if len(self._seen) > 256:
            self._seen.pop(next(iter(self._seen)))
        event = {
            **event,
            "entry_id": self.entry_id,
            "category": event.get("category", category(event["code"])),
            "site_name": self.config.get(CONF_SITE_NAME, "").strip(),
            "priority": event.get("priority", event_priority(event["code"], self.config)),
        }
        self.hass.bus.async_fire(EVENT_SIA, event)
        if not self.config.get(CONF_NOTIFICATIONS_ENABLED, False):
            return
        if not self._allowed(event):
            return
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            _LOGGER.warning("SIA notification queue is full; delivery dropped")

    def _allowed(self, event):
        if not self.config.get(CONF_NOTIFICATIONS_ENABLED, False):
            return False
        if event.get("source") == "watchdog":
            return self.config.get(CONF_WATCHDOG_NOTIFY, True)
        codes = self.config.get(CONF_NOTIFY_CODES, "").upper().replace(",", " ").split()
        return (not codes or event["code"] in codes) and event["category"] in self.config.get(
            CONF_NOTIFY_CATEGORIES, ["alarm", "trouble"]
        )

    @staticmethod
    def _retry_delay(attempt):
        return min(60 * 2 ** (attempt - 1), 900)

    async def _run(self):
        while True:
            if self._pending and self._pending[0][0] <= time.monotonic():
                _, _, event, services, attempt = heapq.heappop(self._pending)
                await self._deliver(event, services, attempt)
                continue
            timeout = max(0, self._pending[0][0] - time.monotonic()) if self._pending else None
            try:
                event = (
                    await asyncio.wait_for(self.queue.get(), timeout)
                    if timeout is not None
                    else await self.queue.get()
                )
            except asyncio.TimeoutError:
                continue
            try:
                await self._deliver(event)
            finally:
                # join() waits for initial attempts; delayed retries are separate.
                self.queue.task_done()

    async def _deliver(self, event, services=None, attempt=0):
        if not self._allowed(event):
            return
        available = notification_destinations(self.hass, self.config)
        services = available if services is None else [s for s in services if s in available]
        title = self.config.get(CONF_NOTIFY_TITLE, "Galaxy alarm")
        account_display = event.get("site_name") or event.get("account", "")
        payload = {
            "title": f"{title}: {account_display}",
            "message": format_notification_text(event),
        }
        failed = []
        for service in services:
            if not self._allowed(event):
                break
            domain, name = service.split(".", 1)
            delivery = dict(payload)
            if domain == "notify" and name.startswith("mobile_app_"):
                delivery["data"] = mobile_priority_data(
                    event["priority"],
                    self.config.get(CONF_NOTIFY_CRITICAL, False),
                )
            try:
                async with asyncio.timeout(15):
                    await self.hass.services.async_call(domain, name, delivery, blocking=True)
            except Exception:
                failed.append(service)
                # Never log event text, credentials or raw exception messages.
                _LOGGER.warning("SIA notification delivery failed for %s", service)
        if not failed:
            return
        if attempt >= self.config.get(CONF_NOTIFY_RETRIES, 3):
            _LOGGER.warning("SIA notification retry limit reached; delivery dropped")
            return
        if len(self._pending) >= 100:
            _LOGGER.warning("SIA notification retry queue is full; delivery dropped")
            return
        attempt += 1
        heapq.heappush(
            self._pending,
            (
                time.monotonic() + self._retry_delay(attempt),
                next(self._sequence),
                event,
                failed,
                attempt,
            ),
        )

    async def stop(self):
        self._unsubscribe()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._pending.clear()
        while not self.queue.empty():
            self.queue.get_nowait()
            self.queue.task_done()
        self._seen.clear()
