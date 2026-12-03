"""UNiNUS Irrigation Control integration.

Serves the bundled Lovelace card and keeps its dashboard resource current.
Field/zone runtime is owned per config entry created by the card through the
``sync_field`` service.
"""
from __future__ import annotations

import logging

import probatio

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.config_validation import config_entry_only_config_schema

from .const import DOMAIN
from .frontend import async_ensure_card_resource
from .field_runtime import FieldRuntime
from .zone import FieldConfig, ZoneDefinitionError, parse_field_config

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    hass.data[DOMAIN] = {"runtimes": {}}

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
            config = parse_field_config(payload)
            await _upsert_entry(hass, config)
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
                probatio.Required("field_id"): str,
                probatio.Required("name"): str,
                probatio.Required("mode"): probatio.In(("independent", "linked")),
                probatio.Required("zones"): list,
                probatio.Optional("shared_interval"): int,
                probatio.Optional("shared_duration"): int,
            }
        ),
    )
    return True


async def _upsert_entry(hass: HomeAssistant, config: FieldConfig) -> None:
    """Update the existing config entry for this field's card config.

    Entries are created through the config flow (Settings → Integrations →
    UNiNUS Irrigation Control → add). The card syncs zones/timing into an
    already-existing entry.
    """
    existing = None
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.unique_id == config.field_id:
            existing = entry
            break

    data = config.as_dict()

    if existing is None:
        raise probatio.Invalid(
            f"找不到 id 為 {config.field_id} 的場域；請先在「設定 → 裝置與服務 → "
            "UNiNUS Irrigation Control」建立場域，再將 field_id 複製到卡片。"
        )

    if dict(existing.data) == data:
        return  # identical config — no reload needed

    hass.config_entries.async_update_entry(existing, data=data, title=config.name)
    await hass.config_entries.async_reload(existing.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    config = parse_field_config(dict(entry.data))
    runtime = FieldRuntime(hass, config)
    runtimes = hass.data.setdefault(DOMAIN, {}).setdefault("runtimes", {})
    runtimes[config.field_id] = runtime

    await runtime.resume_after_restart()

    await hass.config_entries.async_forward_entry_setups(entry, ["switch"])
    entry.async_on_unload(entry.add_update_listener(_update_listener))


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
