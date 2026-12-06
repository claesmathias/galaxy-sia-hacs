"""Per-entry runtime objects, stored as the config entry's ``runtime_data``.

``async_setup_entry`` builds one :class:`GalaxyData` per panel: the shared
:class:`.sia_server.GalaxyState` plus whichever connections the entry uses.
Home Assistant removes it again when the entry unloads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry

from .sia_server import GalaxyState

if TYPE_CHECKING:
    from .notifications import GalaxyNotifications
    from .sia4_runtime import SIA4Runtime
    from .sia_server import GalaxySIAServer


@dataclass
class GalaxyData:
    """Everything one loaded panel entry runs."""

    state: GalaxyState
    # The entry options at setup; a change to them reloads the entry.
    options: dict = field(default_factory=dict)
    sia4: SIA4Runtime | None = None
    server: GalaxySIAServer | None = None
    notifications: GalaxyNotifications | None = None

    def connections(self) -> list:
        """The running connections, in the order they are stopped."""
        running = (self.sia4, self.server, self.notifications)
        return [connection for connection in running if connection is not None]


type GalaxyConfigEntry = ConfigEntry[GalaxyData]


def galaxy_data(entry) -> GalaxyData | None:
    """The entry's runtime data, or None while it is not set up."""
    return getattr(entry, "runtime_data", None)
