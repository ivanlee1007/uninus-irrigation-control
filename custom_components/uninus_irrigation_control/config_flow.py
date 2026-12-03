"""Config flow for the UNiNUS Irrigation Control integration.

Registering this flow makes the integration load right after the marketplace
install, so the Lovelace card resource is registered automatically. Each
entry represents a field (場域); the card fills in the zone data via the
``uninus_irrigation_control.sync_field`` service.
"""
from __future__ import annotations

import uuid

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class UninusIrrigationControlConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            name = str(user_input.get("name") or "第一場育苗區").strip() or "第一場育苗區"
            field_id = f"field-{uuid.uuid4().hex[:12]}"
            data = {
                "field_id": field_id,
                "name": name,
                "mode": "independent",
                "zones": [],
                "shared_interval": 3600,
                "shared_duration": 90,
            }
            await self.async_set_unique_id(field_id)
            return self.async_create_entry(title=name, data=data)

        schema = vol.Schema({vol.Required("name", default="第一場育苗區"): str})
        return self.async_show_form(step_id="user", data_schema=schema)
