"""Create and edit irrigation fields in the native HA config flow."""
from __future__ import annotations

import uuid

import probatio as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, UnknownEntry
from homeassistant.helpers.selector import (
    EntitySelector, EntitySelectorConfig, NumberSelector, NumberSelectorConfig,
    NumberSelectorMode, SelectSelector, SelectSelectorConfig, SelectSelectorMode,
)

from . import ConfigurationChangeError, OutputIdentity, _output_identity, async_apply_config
from .const import DOMAIN
from .zone import MAX_SECONDS, VALID_MODES, ZoneDefinitionError, output_ids, parse_field_config


def _choice(options, *, translation_key=None):
    return SelectSelector(SelectSelectorConfig(
        options=options, mode=SelectSelectorMode.DROPDOWN, translation_key=translation_key,
    ))


def _number(minimum=0, maximum=None, *, seconds=True):
    config = {"min": minimum, "step": 1, "mode": NumberSelectorMode.BOX}
    if maximum is not None:
        config["max"] = maximum
    if seconds:
        config["unit_of_measurement"] = "s"
    return NumberSelector(NumberSelectorConfig(**config))


def _whole_numbers(data, *keys):
    """Selectors submit floats; do not silently truncate fractional seconds."""
    for key in keys:
        value = data[key]
        if type(value) is not int and not (type(value) is float and value.is_integer()):
            raise ZoneDefinitionError("Whole numbers required")
        data[key] = int(value)


def _edit_action(zone_id):
    if zone_id in ("add", "save") or zone_id.startswith("zone:"):
        return f"zone:{zone_id}"
    return zone_id


class UninusIrrigationControlConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            name = user_input["name"].strip()
            if name:
                field_id = f"field-{uuid.uuid4().hex[:12]}"
                await self.async_set_unique_id(field_id)
                return self.async_create_entry(title=name, data={
                    "field_id": field_id, "name": name, "mode": "independent", "zones": [],
                    "shared_interval": 3600, "shared_duration": 90,
                })
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required("name", default="第一場育苗區"): str}),
            errors={"base": "invalid_field"} if user_input is not None else {},
        )

    async def async_step_reconfigure(self, user_input=None) -> ConfigFlowResult:
        if user_input is None:
            entry = self._get_reconfigure_entry()
            self._baseline = dict(entry.data)
            try:
                config = parse_field_config(self._baseline, legacy=True)
            except ZoneDefinitionError:
                return self.async_abort(reason="invalid_existing_config")
            self._draft = config.as_dict()
            runtime = getattr(entry, "runtime_data", None)
            self._selected: dict[str, OutputIdentity | None] = {}
            for target in output_ids(config.zones):
                expected = runtime._proofs.get(target) if runtime is not None else None
                self._selected[target] = expected or self._selection_identity(target)
        errors = {}
        if user_input is not None:
            try:
                _whole_numbers(user_input, "shared_interval", "shared_duration")
                clean = parse_field_config(self._draft | user_input, legacy=True).as_dict()
            except ZoneDefinitionError:
                errors["base"] = "invalid_field"
            else:
                self._draft = clean
                return await self.async_step_zones()
        schema = vol.Schema({
            vol.Required("name"): str,
            vol.Required("mode"): _choice(list(VALID_MODES), translation_key="mode"),
            vol.Required("shared_interval"): _number(maximum=MAX_SECONDS),
            vol.Required("shared_duration"): _number(maximum=MAX_SECONDS),
        })
        return self.async_show_form(step_id="reconfigure", errors=errors, data_schema=(
            self.add_suggested_values_to_schema(schema, user_input or self._draft)
        ))

    async def async_step_zones(self, user_input=None) -> ConfigFlowResult:
        zones = self._draft["zones"]
        if user_input is not None:
            action = user_input["action"]
            if action == "save":
                try:
                    await async_apply_config(
                        self.hass, self._get_reconfigure_entry(), self._baseline, parse_field_config(self._draft, legacy=True),
                        selected=self._selected,
                    )
                except ZoneDefinitionError:
                    return self.async_abort(reason="invalid_existing_config")
                except UnknownEntry:
                    return self.async_abort(reason="config_changed")
                except ConfigurationChangeError as err:
                    return self.async_abort(reason=str(err))
                return self.async_abort(reason="reconfigure_successful")
            self._zone_index = (None if action == "add" else
                                next(i for i, zone in enumerate(zones) if _edit_action(zone["id"]) == action))
            return await self.async_step_zone()
        options = [{"value": "save", "label": "save"}, {"value": "add", "label": "add"}]
        options.extend({"value": _edit_action(z["id"]), "label": f"{i}. {z['name']}"}
                       for i, z in enumerate(zones, 1))
        return self.async_show_form(step_id="zones", data_schema=vol.Schema({
            vol.Required("action"): _choice(options, translation_key="zone_action"),
        }))

    def _selection_identity(self, target: str) -> OutputIdentity | None:
        return _output_identity(self.hass, target, include_disabled=True)

    def _selection_matches(self, target: str) -> bool:
        current = self._selection_identity(target)
        # Remember even an echoed selection from a failed row submission. A
        # later submit of the same string cannot distinguish a replacement
        # from the original human selection. Reopening starts a fresh ledger.
        return self._selected.setdefault(target, current) == current

    async def async_step_zone(self, user_input=None) -> ConfigFlowResult:
        zones = self._draft["zones"]
        index = self._zone_index
        old = zones[index] if index is not None else None
        maximum = len(zones) if old else len(zones) + 1
        errors = {}
        if user_input is not None:
            if old and user_input.get("remove"):
                return await self.async_step_remove_zone()
            try:
                row = dict(user_input)
                # The motor field is optional; frontends may submit "" (or a
                # null) when the field was cleared. Normalize to None before
                # validation and persistence so an emptied motor never
                # survives as a stale entity or a string that parse rejects.
                if "motor" in row and not (isinstance(row["motor"], str) and row["motor"].strip()):
                    row["motor"] = None
                matches = [self._selection_matches(value.strip()) for role in ("valve", "motor")
                           if isinstance(value := row.get(role), str) and value.strip()]
                if not all(matches):
                    raise ConfigurationChangeError("selection_changed")
                _whole_numbers(row, "interval", "duration", "position")
                position = row.pop("position")
                if not 1 <= position <= maximum:
                    raise ZoneDefinitionError("Invalid zone position")
                row.pop("remove", None)
                row["id"] = old["id"] if old else f"zone-{uuid.uuid4().hex}"
                candidate = list(zones)
                if old:
                    candidate.pop(index)
                candidate.insert(position - 1, row)
                self._draft = parse_field_config(self._draft | {"zones": candidate}, legacy=True).as_dict()
            except ZoneDefinitionError:
                errors["base"] = "invalid_zone"
            except ConfigurationChangeError as err:
                errors["base"] = str(err)
            else:
                return await self.async_step_zones()
        defaults = dict(old or {"interval": 3600, "duration": 90})
        if defaults.get("motor") is None:
            defaults.pop("motor", None)
        defaults["position"] = index + 1 if old else maximum
        switch = EntitySelector(EntitySelectorConfig(domain="switch"))
        schema = {
            vol.Required("name"): str,
            vol.Required("valve"): switch,
            vol.Optional("motor"): vol.Any(switch, str),
            vol.Required("interval"): _number(maximum=MAX_SECONDS),
            vol.Required("duration"): _number(maximum=MAX_SECONDS),
            vol.Required("position"): _number(1, maximum, seconds=False),
        }
        if old:
            schema[vol.Optional("remove")] = bool
        suggestions = dict(user_input if user_input is not None else defaults)
        for role in ("valve", "motor"):
            value = suggestions.get(role)
            if isinstance(value, str) and not value.strip():
                suggestions.pop(role)
            elif isinstance(value, str) and not self._selection_matches(value.strip()):
                suggestions.pop(role)
        return self.async_show_form(step_id="zone", errors=errors, data_schema=(
            self.add_suggested_values_to_schema(vol.Schema(schema), suggestions)
        ))

    async def async_step_remove_zone(self, user_input=None) -> ConfigFlowResult:
        zones = self._draft["zones"]
        if user_input is not None:
            if user_input.get("confirm"):
                zones.pop(self._zone_index)
            return await self.async_step_zones()
        return self.async_show_form(step_id="remove_zone", data_schema=vol.Schema({
            vol.Required("confirm", default=False): bool,
        }), description_placeholders={"zone": zones[self._zone_index]["name"]})
