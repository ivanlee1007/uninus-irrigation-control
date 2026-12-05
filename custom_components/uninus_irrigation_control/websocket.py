"""WebSocket contract shared by the Lovelace card and runtime."""
from __future__ import annotations

import probatio

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import DOMAIN

def _ready(entry):
    runtime = getattr(entry, "runtime_data", None)
    return runtime if entry.state is ConfigEntryState.LOADED and runtime is not None and runtime.ready else None


@websocket_api.websocket_command({"type": f"{DOMAIN}/list"})
@websocket_api.require_admin
def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """List actual config entries for administrators, without writes."""
    connection.send_result(msg["id"], [
        {"entry_id": entry.entry_id, "name": entry.title,
         "loaded": _ready(entry) is not None}
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.domain == DOMAIN
    ])


@websocket_api.websocket_command({"type": f"{DOMAIN}/get", probatio.Required("entry_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_get(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Return live status and a configuration baseline for one loaded entry."""
    from . import _config_revision

    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN:
        connection.send_error(msg["id"], "not_found", "場域條目不存在")
        return
    runtime = _ready(entry)
    if runtime is None:
        connection.send_error(msg["id"], "not_loaded", "場域尚未載入")
        return
    # Runtime zones keep effective timers for dashboards. Editing must use
    # configured zone values, which may differ in shared-timing mode.
    connection.send_result(msg["id"], runtime.snapshot() | {
        "config_zones": [zone.as_dict() for zone in runtime.config.zones],
        "config_revision": _config_revision(entry),
    })


def async_register_commands(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_get)
