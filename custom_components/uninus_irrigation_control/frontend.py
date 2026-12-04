"""Serve the bundled Lovelace card and keep its dashboard resource current."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from urllib.parse import urlsplit

from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_YAML, MODE_STORAGE

from .const import CARD_PATH, CARD_PREFIX, CARD_URL, DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_DIR = Path(__file__).with_name("frontend")

_RESOURCE_LOCK = f"{DOMAIN}.card_resource_lock"
_RESOURCE_REMOVED = f"{DOMAIN}.card_resource_removed"
_PATH_REGISTERED = f"{DOMAIN}.card_path_registered"


def _is_storage_resources(hass):
    """Return the Lovelace storage resource collection when in storage mode."""
    lovelace = hass.data.get(LOVELACE_DATA)
    mode = getattr(lovelace, "resource_mode", None)
    if mode is None:
        mode = getattr(lovelace, "mode", None)
    if mode != MODE_STORAGE:
        return None
    return getattr(lovelace, "resources", None)


def _ours(hass, url) -> bool:
    """True only for resources pointing at this integration's own module."""
    parts = urlsplit(url or "")
    if parts.path != CARD_PATH:
        return False
    if not parts.netloc:
        return True
    # Absolute URL: accept it only when it targets our own instance. server_host
    # is frequently unset, so also compare against internal/external URLs.
    own = [getattr(hass.config, "server_host", None)]
    for field in ("internal_url", "external_url"):
        value = getattr(hass.config, field, None)
        if value:
            own.append(urlsplit(value).netloc)
    own = [value for value in own if value]
    if not own:
        return False
    for value in own:
        if parts.netloc == value:
            return True
        own_host = urlsplit(f"http://{value}").hostname
        if parts.hostname and parts.hostname == own_host:
            return True
    return False


async def async_ensure_card_path(hass) -> None:
    """Register the static HTTP path serving the card (best effort, once).

    Kept separate from the resource converge so the file is available even
    before Lovelace resources are ready; failures are retried by the
    background ensure in async_setup.
    """
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(_PATH_REGISTERED) or hass.http is None:
        return
    try:
        async with data.setdefault(_RESOURCE_LOCK, asyncio.Lock()):
            await _register_card_path(hass)
    except Exception as err:  # noqa: BLE001
        _LOGGER.info("Static path not registered yet: %s", err)


async def _register_card_path(hass) -> None:
    """Register the card's static path (caller must hold the resource lock)."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(_PATH_REGISTERED) or hass.http is None:
        return
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_PREFIX, str(CARD_DIR), cache_headers=False)]
    )
    data[_PATH_REGISTERED] = True


async def async_ensure_card_resource(hass, attempts: int = 8) -> None:
    """Register the JS path once, upserting only our own storage resource.

    Retries until Lovelace resources are available — called from async_setup,
    which can race the Lovelace integration coming up at startup. Stops early
    once a removal has been requested (see async_remove_entry in __init__).
    """
    data = hass.data.setdefault(DOMAIN, {})
    for attempt in range(attempts):
        if data.get(_RESOURCE_REMOVED):
            _LOGGER.info("Card resource removal requested; skipping ensure")
            return
        try:
            async with data.setdefault(_RESOURCE_LOCK, asyncio.Lock()):
                await _async_ensure_card_resource_once(hass)
            return
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Card resource not ready (%s); retrying (%d/%d)", err, attempt + 1, attempts)
            await asyncio.sleep(5)


async def _async_ensure_card_resource_once(hass) -> None:
    """Single ensure pass. Caller must hold the resource lock."""
    await _register_card_path(hass)

    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is None:
        raise ValueError("Lovelace unavailable")
    resource_mode = getattr(lovelace, "resource_mode", None)
    if resource_mode is None:
        resource_mode = getattr(lovelace, "mode", None)
    if resource_mode == MODE_YAML:
        _LOGGER.info("Lovelace YAML mode: add %s as a module in YAML resources", CARD_URL)
        return
    resources = _is_storage_resources(hass)
    if resources is None:
        raise ValueError("Lovelace storage mode unavailable")

    await resources.async_get_info()
    owned = [item for item in resources.async_items() if _ours(hass, item.get("url") or "")]
    # Prefer a copy already at the desired version; otherwise adopt the first.
    keep = next((item for item in owned if item.get("url") == CARD_URL), None)
    if keep is None:
        keep = owned[0] if owned else None
    if keep is None:
        await resources.async_create_item({"res_type": "module", "url": CARD_URL})
        return
    if keep.get("url") != CARD_URL or keep.get("type") != "module":
        await resources.async_update_item(keep["id"], {"url": CARD_URL, "res_type": "module"})
    # Converge to exactly one copy: redundant duplicates of our own module
    # would otherwise load the card twice.
    for item in owned:
        if item["id"] != keep["id"]:
            await resources.async_delete_item(item["id"])


async def _async_remove_card_resource_locked(hass) -> int:
    """Removal pass; caller must hold the resource lock."""
    resources = _is_storage_resources(hass)
    if resources is None:
        return 0
    await resources.async_get_info()
    removed = 0
    for item in list(resources.async_items()):
        if _ours(hass, item.get("url") or ""):
            await resources.async_delete_item(item["id"])
            removed += 1
    return removed


async def async_remove_card_resource(hass) -> int:
    """Delete only our own storage-mode resources; returns the number removed."""
    data = hass.data.setdefault(DOMAIN, {})
    async with data.setdefault(_RESOURCE_LOCK, asyncio.Lock()):
        return await _async_remove_card_resource_locked(hass)


def mark_card_resource_removed(hass) -> None:
    """Block the delayed startup ensure from re-registering the resource."""
    hass.data.setdefault(DOMAIN, {})[_RESOURCE_REMOVED] = True


def clear_card_resource_removed(hass) -> None:
    hass.data.setdefault(DOMAIN, {}).pop(_RESOURCE_REMOVED, None)
