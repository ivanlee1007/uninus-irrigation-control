"""UNiNUS Irrigation Control integration.

Serves the bundled Lovelace card and keeps its dashboard resource current.
The actual field/zone state machinery is not wired up yet — this is a
skeleton: the card renders a labelled placeholder until the backend lands.
"""
from __future__ import annotations

import logging

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .frontend import async_ensure_card_resource

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    hass.data[DOMAIN] = {}

    @callback
    def _on_started(_event):
        hass.async_create_task(async_ensure_card_resource(hass))

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)
    return True
