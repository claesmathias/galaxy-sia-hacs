"""Translated errors for actions, entities and setup.

``galaxy_error`` builds an exception carrying both the English message (for
logs and tracebacks) and a translation key, so the Home Assistant frontend
shows the message in the user's language.
"""

from __future__ import annotations

import asyncio
import logging

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import DOMAIN, EXCEPTION_MESSAGES

_LOGGER = logging.getLogger(__name__)


def galaxy_error(key: str, error: type[HomeAssistantError] = HomeAssistantError):
    """An ``error`` for ``key`` in :data:`.const.EXCEPTION_MESSAGES`."""
    return error(EXCEPTION_MESSAGES[key], translation_domain=DOMAIN, translation_key=key)


async def sia4_command(awaitable, what: str) -> None:
    """Run one SIA4 command, turning its failures into translated errors.

    A command the panel would refuse in its current state, or that is switched
    off, is a :class:`ServiceValidationError` (nothing was sent); a command
    the panel refused or did not confirm is a :class:`HomeAssistantError`.
    """
    from .sia4 import SIA4Error
    from .sia4_runtime import SIA4CommandNotAllowed, SIA4CommandRefused, SIA4UnsupportedMode

    try:
        await awaitable
    except SIA4CommandNotAllowed as exc:
        raise galaxy_error(exc.key, ServiceValidationError) from exc
    except SIA4UnsupportedMode as exc:
        raise galaxy_error("sia4_mode_unsupported", ServiceValidationError) from exc
    except SIA4CommandRefused as exc:
        _LOGGER.debug("SIA4 %s refused by the panel", what)
        raise galaxy_error(exc.key) from exc
    except (SIA4Error, OSError, ValueError, asyncio.TimeoutError) as exc:
        _LOGGER.debug("SIA4 %s failed (%s)", what, type(exc).__name__)
        raise galaxy_error("sia4_command_unconfirmed") from exc
