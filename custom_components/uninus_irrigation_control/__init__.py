"""UNiNUS Irrigation Control integration.

Serves the bundled Lovelace card and keeps its dashboard resource current.
Field/zone runtime is owned per config entry created by the card through the
``sync_field`` service.
"""
from __future__ import annotations

import asyncio
import logging

import probatio

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.config_validation import config_entry_only_config_schema

from .const import DOMAIN
from .frontend import _RESOURCE_LOCK, _async_ensure_card_resource_once, _async_remove_card_resource_locked, async_ensure_card_path, async_ensure_card_resource, clear_card_resource_removed, mark_card_resource_removed
from .field_runtime import FieldRuntime
from .zone import FieldConfig, ZoneDefinitionError, parse_field_config
from .websocket import async_register_commands

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    hass.data[DOMAIN] = {"runtimes": {}}

    async_register_commands(hass)

    # Serve the bundled card immediately (independent of the Lovelace wait below)
    await async_ensure_card_path(hass)

    hass.async_create_task(async_ensure_card_resource(hass))

    @callback
    def _on_started(_event):
        hass.async_create_task(async_ensure_card_resource(hass))

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)

    async def _sync_field(call):
        payload = dict(call.data)
        _LOGGER.debug("sync_field: %s", payload)
        from homeassistant.exceptions import HomeAssistantError
        try:
            entry_id = payload.get("entry_id")
            if not entry_id:
                raise probatio.Invalid("entry_id 缺少")
            entry = hass.config_entries.async_get_entry(entry_id)
            if entry is None:
                raise probatio.Invalid(f"找不到條目 {entry_id}；請先在「設定 → 裝置與服務 → UNiNUS Irrigation Control」建立場域，再將條目 ID 複製到卡片。")
            payload = {**payload, "field_id": entry.data.get("field_id") or f"field-{entry.entry_id}"}
            config = parse_field_config(payload)
            await _upsert_entry(hass, entry, config)
        except probatio.Invalid:
            raise
        except Exception as err:
            _LOGGER.exception("sync_field failed")
            raise HomeAssistantError(f"sync_field failed: {err}") from err

    hass.services.async_register(
        DOMAIN,
        "sync_field",
        _sync_field,
        schema=probatio.Schema(
            {
                probatio.Required("entry_id"): str,
                probatio.Required("name"): str,
                probatio.Required("mode"): probatio.In(("independent", "linked", "linked_independent")),
                probatio.Required("zones"): list,
                probatio.Optional("shared_interval"): int,
                probatio.Optional("shared_duration"): int,
            }
        ),
    )
    return True


async def _upsert_entry(hass: HomeAssistant, entry: ConfigEntry, config: FieldConfig) -> None:
    """Update the given config entry's data and reload it."""
    data = config.as_dict()
    if dict(entry.data) == data:
        return  # identical config — no reload needed

    hass.config_entries.async_update_entry(entry, data=data, title=config.name)
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    config = parse_field_config(dict(entry.data))
    runtime = FieldRuntime(hass, config)
    runtimes = hass.data.setdefault(DOMAIN, {}).setdefault("runtimes", {})
    runtimes[config.field_id] = runtime

    await runtime.resume_after_restart()

    await hass.config_entries.async_forward_entry_setups(entry, ["switch"])
    entry.async_on_unload(entry.add_update_listener(_update_listener))

    # Config-entry setup runs again on a warm reinstall; component setup does
    # not. Repair the shared Lovelace resource before reporting the entry as
    # loaded (a single ensure pass, so it cannot delay setup for long).
    clear_card_resource_removed(hass)
    data = hass.data.setdefault(DOMAIN, {})
    try:
        async with data.setdefault(_RESOURCE_LOCK, asyncio.Lock()):
            await _async_ensure_card_resource_once(hass)
    except Exception as err:  # noqa: BLE001
        _LOGGER.info("Could not refresh the Lovelace card resource: %s", err)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove our shared module once the last entry is permanently removed."""
    data = hass.data.setdefault(DOMAIN, {})
    async with data.setdefault(_RESOURCE_LOCK, asyncio.Lock()):
        remaining = [other.entry_id for other in hass.config_entries.async_entries(DOMAIN) if other.entry_id != entry.entry_id]
        if remaining:
            return
        mark_card_resource_removed(hass)
        try:
            removed = await _async_remove_card_resource_locked(hass)
            _LOGGER.info("Removed %d UNiNUS card resource(s)", removed)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not remove the Lovelace card resource: %s", err)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    runtime = hass.data.get(DOMAIN, {}).get("runtimes", {}).pop(_field_id_from_entry(entry), None)
    if runtime is not None:
        await runtime.shutdown()

    await hass.config_entries.async_unload_platforms(entry, ["switch"])
    return True


async def _update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _field_id_from_entry(entry: ConfigEntry) -> str:
    return str(entry.data.get("field_id") or entry.unique_id or "")
