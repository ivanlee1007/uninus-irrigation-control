"""Serve the bundled Lovelace card and keep its dashboard resource current."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_YAML

from .const import CARD_PATH, CARD_URL, DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_PATH_ON_DISK = Path(__file__).with_name("frontend") / "card.js"


async def async_ensure_card_resource(hass, attempts: int = 8) -> None:
    """Register the JS path once, upserting only our own storage resource.

    Retries until Lovelace resources are available — called from async_setup,
    which can race the Lovelace integration coming up at startup.
    """
    for attempt in range(attempts):
        try:
            await _async_ensure_card_resource_once(hass)
            return
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Card resource not ready (%s); retrying (%d/%d)", err, attempt + 1, attempts)
            await asyncio.sleep(5)


async def _async_ensure_card_resource_once(hass) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    async with data.setdefault("_card_path_lock", asyncio.Lock()):
        if not data.get("_path_registered"):
            await hass.http.async_register_static_paths([
                StaticPathConfig(CARD_PATH, str(CARD_PATH_ON_DISK), cache_headers=False)
            ])
            data["_path_registered"] = True

    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is None:
        raise ValueError("Lovelace unavailable")
    if lovelace.resource_mode == MODE_YAML:
        _LOGGER.info("Lovelace YAML mode: add %s as a module in YAML resources", CARD_URL)
        return
    resources = lovelace.resources
    await resources.async_get_info()
    owned = [item for item in resources.async_items()
             if item.get("url", "").split("?")[0] == CARD_PATH]
    if len(owned) > 1:
        raise ValueError("Duplicate UNiNUS Irrigation Control resources; resolve before updating")
    if owned:
        item = owned[0]
        if item.get("url") != CARD_URL or item.get("type") != "module":
            await resources.async_update_item(item["id"], {"url": CARD_URL, "res_type": "module"})
    else:
        await resources.async_create_item({"url": CARD_URL, "res_type": "module"})
