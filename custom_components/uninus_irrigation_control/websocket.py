"""WebSocket contract shared by the Lovelace card and runtime."""
from __future__ import annotations

import logging

import probatio

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


@websocket_api.websocket_command({"type": f"{DOMAIN}/list"})
def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """List actual config entries for authenticated clients, without writes."""
    runtime = hass.data.get(DOMAIN, {})
    connection.send_result(msg["id"], [
        {"entry_id": entry.entry_id, "name": entry.title,
         "loaded": runtime.get("runtimes", {}).get(str(entry.data.get("field_id") or "")) is not None}
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.domain == DOMAIN
    ])


def _field_runtime(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict):
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None:
        connection.send_error(msg["id"], "not_found", "場域條目不存在")
        return None
    runtime = hass.data.get(DOMAIN, {}).get("runtimes", {}).get(str(entry.data.get("field_id") or ""))
    if runtime is None:
        connection.send_error(msg["id"], "not_loaded", "場域尚未載入")
        return None
    return runtime


@websocket_api.websocket_command({"type": f"{DOMAIN}/get", probatio.Required("entry_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_get(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Return the current runtime snapshot for one loaded entry."""
    runtime = _field_runtime(hass, connection, msg)
    if runtime is None:
        return
    connection.send_result(msg["id"], runtime.snapshot())


def async_register_commands(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_get)
