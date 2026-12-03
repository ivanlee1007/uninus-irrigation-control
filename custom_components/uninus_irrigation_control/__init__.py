"""UNiNUS Irrigation Control integration.

Serves the bundled Lovelace card and keeps its dashboard resource current.
Field/zone runtime is owned per config entry created by the card through the
``sync_field`` service.
"""
from __future__ import annotations

import logging

import voluptuous as vol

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
        try:
            config = parse_field_config(payload)
        except ZoneDefinitionError as err:
            raise vol.Invalid(str(err)) from err
        await _upsert_entry(hass, config)

    hass.services.async_register(
        DOMAIN,
        "sync_field",
        _sync_field,
        schema=vol.Schema(
            {
                vol.Required("field_id"): str,
                vol.Required("name"): str,
                vol.Required("mode"): vol.In(("independent", "linked")),
                vol.Required("zones"): list,
                vol.Optional("shared_interval"): int,
                vol.Optional("shared_duration"): int,
            }
        ),
    )
    return True


async def _upsert_entry(hass: HomeAssistant, config: FieldConfig) -> None:
    """Create or reload the config entry for this field's card config."""
    existing = None
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.unique_id == config.field_id:
            existing = entry
            break

    data = config.as_dict()

    if existing is None:
        entry = hass.config_entries.async_create_entry(
            DOMAIN, title=config.name, data=data, unique_id=config.field_id
        )
        await hass.config_entries.async_setup(entry.entry_id)
        return

    if dict(existing.data) == data:
        return  # identical config — no reload needed

    hass.config_entries.async_update_entry(existing, data=data, title=config.name)
    await hass.config_entries.async_reload(existing.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    _LOGGER.error("DIAG: async_setup_entry reached")
    config = parse_field_config(dict(entry.data))
    _LOGGER.error("DIAG: parsed config name=%s mode=%s zones=%d", config.name, config.mode, len(config.zones))
    runtime = FieldRuntime(hass, config)
    _LOGGER.error("DIAG: runtime created")
    runtimes = hass.data.setdefault(DOMAIN, {}).setdefault("runtimes", {})
    runtimes[config.field_id] = runtime
    await runtime.resume_after_restart()
    _LOGGER.error("DIAG: resumed")
    pass  # DIAG: disabled forward for bisect
    _LOGGER.error("DIAG: forwarded")
    entry.async_on_unload(entry.add_update_listener(_update_listener))
    return True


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
