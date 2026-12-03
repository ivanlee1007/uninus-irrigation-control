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
            # DIAG bisect: no create — just re-show the form
            schema = vol.Schema({vol.Required("name", default="第一場育苗區"): str})
            return self.async_show_form(step_id="user", data_schema=schema)

        schema = vol.Schema({vol.Required("name", default="第一場育苗區"): str})
        return self.async_show_form(step_id="user", data_schema=schema)
