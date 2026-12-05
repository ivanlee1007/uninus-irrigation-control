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
        retained = getattr(entry, "runtime_data", None)
        if (retained is not None and retained.recovery_quarantined and entry.disabled_by is None
                and entry.state in (ConfigEntryState.LOADED, ConfigEntryState.FAILED_UNLOAD, ConfigEntryState.SETUP_ERROR)
                and not (retained.replacement_staged or retained.replacement_write_fenced)):
            connection.send_error(
                msg["id"], "recovery_required",
                "場域已隔離。請前往設定 → 裝置與服務 → UNiNUS Irrigation Control → 重新設定，依指示完成復原。",
            )
        else:
            connection.send_error(msg["id"], "not_loaded", "場域尚未載入")
        return
    # Dashboards use effective timers; editing uses configured values, including
    # shared timings currently inactive in non-shared modes.
    connection.send_result(msg["id"], runtime.snapshot() | {
        "config_zones": [zone.as_dict() for zone in runtime.config.zones],
        "config_shared_interval": runtime.config.shared_interval,
        "config_shared_duration": runtime.config.shared_duration,
        "config_revision": _config_revision(entry),
    })


@websocket_api.websocket_command({"type": f"{DOMAIN}/schema"})
@websocket_api.require_admin
def ws_schema(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Return the shared field architecture consumed by the card editor.

    Single source of truth for which configuration fields exist and their
    structural metadata; the native config flow renders the same fields.
    """
    from .field_schema import schema_payload
    connection.send_result(msg["id"], schema_payload())


def async_register_commands(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_get)
    websocket_api.async_register_command(hass, ws_schema)
