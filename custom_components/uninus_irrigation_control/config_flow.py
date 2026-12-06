"""Create and edit irrigation fields in the native HA config flow."""
from __future__ import annotations

import uuid

import probatio as vol

from homeassistant.config_entries import (
    ConfigEntry, ConfigEntryState, ConfigFlow, ConfigFlowResult, OptionsFlow, UnknownEntry,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector, EntitySelector, EntitySelectorConfig, NumberSelector, NumberSelectorConfig,
    NumberSelectorMode, SelectSelector, SelectSelectorConfig, SelectSelectorMode,
    TextSelector, TextSelectorConfig,
)

from . import (
    ConfigurationChangeError, OutputIdentity, _isolated_replacement_data, _output_identity,
    _failed_outputs, _legacy_commission_targets, _recovery_obligations, _replacement_owner,
    async_apply_config, async_stage_isolated_replacement,
)
from .const import (
    DEFAULT_FAULT_TEMPLATE, DOMAIN, FAULT_NOTIFY_ENABLED, FAULT_NOTIFY_SERVICE,
    FAULT_NOTIFY_TEMPLATE,
)
from .field_schema import field_form_schema
from .fault_notify import validate_notify_service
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


def _zone_option_label(zone):
    """One-line overview for a zone dropdown item: name | valve | duration."""
    valve = str(zone.get("valve") or "")
    slug = valve.rsplit(".", 1)[-1] or valve
    return f"{zone.get('name') or '（未命名）'}｜{slug}｜{zone.get('duration', 0)}s"


def _form_errors(err, *, zone: bool) -> dict:
    """Map a ZoneDefinitionError to field-level form errors when the failing
    field is unambiguous; otherwise keep the generic base error. Field-specific
    errors render next to the offending control (the HA-core pattern) instead
    of one catch-all message. Only _parse_zone-level failures reach these
    forms; role/timing rules run at apply time and surface as aborts."""
    msg = str(err)
    errors: dict[str, str] = {}
    if zone:
        if "缺少名稱" in msg:
            errors["name"] = "zone_name_missing"
        elif "Invalid zone position" in msg:
            errors["position"] = "invalid_position"
        elif "電磁閥" in msg:
            errors["valve"] = "valve_required" if "未設定實體" in msg else "valve_invalid"
        elif "馬達" in msg:
            errors["motor"] = "motor_invalid"
        elif "間隔時間" in msg:
            errors["interval"] = "interval_invalid"
        elif "持續時間" in msg:
            errors["duration"] = "duration_invalid"
    else:
        if "缺少場域名稱" in msg:
            errors["name"] = "field_name_missing"
        elif "模式錯誤" in msg:
            errors["mode"] = "mode_invalid"
        elif "共用間隔" in msg:
            errors["shared_interval"] = "shared_interval_invalid"
        elif "共用持續" in msg:
            errors["shared_duration"] = "shared_duration_invalid"
    if not errors:
        errors["base"] = "invalid_zone" if zone else "invalid_field"
    return errors


class UninusIrrigationControlOptionsFlow(OptionsFlow):
    """Entry options: fault notification service call.

    The structured event channel always fires; this flow only configures the
    optional direct service call. Saving never reloads the entry - the runtime
    reads ``entry.options`` when a fault occurs, so changes apply immediately.
    """

    def _service_options(self):
        """Every registered service except this integration's own domain.

        The dropdown offers the full searchable list; ``custom_value`` keeps
        manual entry possible for services registered after the form rendered.
        """
        services = self.hass.services.async_services()
        return sorted(
            f"{domain}.{name}"
            for domain, names in services.items()
            if domain != DOMAIN
            for name in names
        )

    def _schema(self):
        options = dict(self.config_entry.options or {})
        return vol.Schema({
            vol.Optional(FAULT_NOTIFY_ENABLED,
                         default=bool(options.get(FAULT_NOTIFY_ENABLED, False))): BooleanSelector(),
            vol.Optional(FAULT_NOTIFY_SERVICE,
                         default=options.get(FAULT_NOTIFY_SERVICE) or ""): SelectSelector(
                SelectSelectorConfig(
                    options=self._service_options(),
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=True,
                )
            ),
            vol.Optional(FAULT_NOTIFY_TEMPLATE,
                         default=options.get(FAULT_NOTIFY_TEMPLATE) or DEFAULT_FAULT_TEMPLATE):
                TextSelector(TextSelectorConfig(multiline=True)),
        })

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            if validate_notify_service(user_input.get(FAULT_NOTIFY_SERVICE)) is not None:
                return self.async_show_form(
                    step_id="init", data_schema=self._schema(), errors={"base": "own_domain_service"},
                )
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(step_id="init", data_schema=self._schema())


class UninusIrrigationControlConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Fault notification settings live in the entry options flow."""
        return UninusIrrigationControlOptionsFlow()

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
            runtime = getattr(entry, "runtime_data", None)
            if runtime is not None and runtime.replacement_write_fenced:
                return self.async_abort(reason="config_persistence_uncertain")
            self._baseline = dict(entry.data)
            owner = _replacement_owner(self.hass, entry, self._baseline)
            self._recovery_owner = owner
            self._replacement = owner is not None and bool(
                _failed_outputs(owner) or owner.recovery_failed_outputs or _recovery_obligations(owner)
            )
            if entry.state is ConfigEntryState.FAILED_UNLOAD and not self._replacement:
                return self.async_abort(reason="reconfigure_failed_unload")
            if ((entry.state is not ConfigEntryState.LOADED and not self._replacement)
                    or entry.disabled_by is not None):
                return self.async_abort(reason="entry_not_loaded")
            try:
                config = parse_field_config(self._baseline, legacy=True)
            except ZoneDefinitionError:
                return self.async_abort(reason="invalid_existing_config")
            self._draft = config.as_dict()
            runtime = getattr(entry, "runtime_data", None)
            self._selected: dict[str, OutputIdentity | None] = {}
            self._fresh: dict[tuple[str, str], OutputIdentity] = {}
            self._keep: dict[tuple[str, str], str] = {}
            self._commission_seen: dict[str, OutputIdentity] = {}
            for target in output_ids(config.zones):
                expected = runtime._proofs.get(target) if runtime is not None else None
                self._selected[target] = expected
        errors = {}
        if user_input is not None:
            try:
                _whole_numbers(user_input, "shared_interval", "shared_duration")
                clean = parse_field_config(self._draft | user_input, legacy=True).as_dict()
            except ZoneDefinitionError as err:
                errors = _form_errors(err, zone=False)
            else:
                self._draft = clean
                return await self.async_step_zones()
        return self.async_show_form(step_id="reconfigure", errors=errors, data_schema=(
            self.add_suggested_values_to_schema(field_form_schema(), user_input or self._draft)
        ))

    @staticmethod
    def _replacement_receipt(data, *, settle=False):
        if data.get("unresolved_outputs"):
            return "partial_replacement_saved_restart"
        return "recovery_settled_restart" if settle else "replacement_saved_restart"

    async def async_step_replace_isolated_outputs(self, user_input=None) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="replace_isolated_outputs",
                data_schema=vol.Schema({vol.Required("isolated", default=False): bool}),
                description_placeholders={
                    "outputs": ", ".join(sorted(self._isolated_outputs)),
                    "unresolved": ", ".join(sorted(self._replacement_data.get("unresolved_outputs", {}))) or "—",
                },
            )
        if not user_input["isolated"]:
            return self.async_abort(reason="isolation_not_confirmed")
        if self._commission_targets:
            return await self.async_step_commission_legacy_outputs()
        return await self._async_save_repair()

    async def async_step_commission_legacy_outputs(self, user_input=None) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="commission_legacy_outputs",
                data_schema=vol.Schema({vol.Required("commissioned", default=False): bool}),
                description_placeholders={"outputs": ", ".join(sorted(self._commission_targets))},
            )
        if not user_input["commissioned"]:
            return self.async_abort(reason="commissioning_not_confirmed")
        return await self._async_save_repair(commissioned=self._commission_targets)

    async def async_step_settle_recovered_outputs(self, user_input=None) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="settle_recovered_outputs",
                data_schema=vol.Schema({vol.Required("settled", default=False): bool}),
                description_placeholders={
                    "outputs": ", ".join(sorted(self._settled_outputs)),
                    "unresolved": ", ".join(sorted(self._replacement_data.get("unresolved_outputs", {}))) or "—",
                },
            )
        if not user_input["settled"]:
            return self.async_abort(reason="recovery_not_confirmed")
        if self._isolated_outputs:
            return await self.async_step_replace_isolated_outputs()
        return await self._async_save_repair()

    async def async_step_save_quarantined_settings(self, user_input=None) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="save_quarantined_settings",
                data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
                description_placeholders={"unresolved": ", ".join(sorted(self._replacement_data["unresolved_outputs"]))},
            )
        if not user_input["confirm"]:
            return self.async_abort(reason="recovery_not_confirmed")
        return await self._async_save_repair()

    async def _async_save_repair(self, *, commissioned=()) -> ConfigFlowResult:
        try:
            await async_stage_isolated_replacement(
                self.hass, self._get_reconfigure_entry(), self._baseline, self._replacement_config,
                self._selected, (self._isolated_outputs, self._settled_outputs, self._replacement_data),
                fresh=self._fresh, expected_runtime=self._replacement_runtime, commissioned=commissioned,
            )
        except UnknownEntry:
            return self.async_abort(reason="config_changed")
        except ConfigurationChangeError as err:
            return self.async_abort(reason=str(err))
        return self.async_abort(reason=self._replacement_receipt(
            self._replacement_data, settle=bool(self._settled_outputs and not self._isolated_outputs),
        ))

    async def _async_review_repair(self, entry, config) -> ConfigFlowResult:
        runtime = entry.runtime_data
        self._isolated_outputs, self._settled_outputs, self._replacement_data = _isolated_replacement_data(
            self.hass, entry, self._baseline, config, self._selected, self._fresh,
            keep=self._keep.values(),
        )

        self._replacement_runtime = runtime
        self._replacement_config = config
        self._commission_targets = _legacy_commission_targets(runtime, config, self._isolated_outputs)
        if self._settled_outputs:
            return await self.async_step_settle_recovered_outputs()
        if not self._isolated_outputs:
            return await self.async_step_save_quarantined_settings()
        return await self.async_step_replace_isolated_outputs()

    async def async_step_zones(self, user_input=None) -> ConfigFlowResult:
        zones = self._draft["zones"]
        if user_input is not None:
            action = user_input["action"]
            if action == "save":
                try:
                    entry = self._get_reconfigure_entry()
                    config = parse_field_config(self._draft, legacy=True)
                    if self._replacement:
                        return await self._async_review_repair(entry, config)
                    await async_apply_config(
                        self.hass, entry, self._baseline, config,
                        selected=self._selected,
                    )
                except ZoneDefinitionError:
                    return self.async_abort(reason="invalid_existing_config")
                except UnknownEntry:
                    return self.async_abort(reason="config_changed")
                except ConfigurationChangeError as err:
                    runtime = _replacement_owner(self.hass, entry, self._baseline)
                    if (str(err) in ("reload_failed", "entry_not_loaded")
                            and runtime is not None and (_failed_outputs(runtime) or runtime.recovery_failed_outputs
                                                         or _recovery_obligations(runtime))):
                        try:
                            return await self._async_review_repair(entry, config)
                        except ConfigurationChangeError:
                            # The original ordinary save failed. If its draft
                            # is not a valid repair, preserve that failure.
                            return self.async_abort(reason=str(err))
                    if (str(err) == "entry_not_loaded"
                            and entry.state is ConfigEntryState.FAILED_UNLOAD):
                        return self.async_abort(reason="reconfigure_failed_unload")
                    return self.async_abort(reason=str(err))
                return self.async_abort(reason="reconfigure_successful")
            self._zone_index = (None if action == "add" else
                                next(i for i, zone in enumerate(zones) if _edit_action(zone["id"]) == action))
            return await self.async_step_zone()
        # "套用設定" goes last: applying reloads the entry and stops a running
        # irrigation, so it must never be the first dropdown item. Zone items
        # carry a one-line overview so the dropdown doubles as a summary list.
        options = [{"value": "add", "label": "add"}]
        options.extend({"value": _edit_action(z["id"]), "label": f"{i}. {_zone_option_label(z)}"}
                       for i, z in enumerate(zones, 1))
        options.append({"value": "save", "label": "save"})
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

    def _quarantine_selectors(self, old):
        if not self._replacement or not old:
            return {}
        runtime = self._recovery_owner
        return {role: target for role in ("valve", "motor")
                if (target := old.get(role)) in runtime._proofs
                and (not runtime._binding_matches(target) or (old["id"], role) in self._keep)
                and (old["id"], role) not in self._fresh}

    async def async_step_zone(self, user_input=None) -> ConfigFlowResult:
        zones = self._draft["zones"]
        index = self._zone_index
        old = zones[index] if index is not None else None
        maximum = len(zones) if old else len(zones) + 1
        errors = {}
        if user_input is None:
            # The ordinary selector may echo an old string. Offer a separate,
            # initially blank field bound to the Registry row seen at render.
            self._replacement_selectors = {}
            self._keep_selectors = self._quarantine_selectors(old)
            if self._replacement and old:
                runtime = self._recovery_owner
                for role in ("valve", "motor"):
                    target = old.get(role)
                    proof = runtime._proofs.get(target)
                    if target is None or target not in runtime._proofs or (
                            proof is None and target in self._baseline.get("unresolved_outputs", {})):
                        continue
                    current = self._selection_identity(target)
                    if (current is not None and (proof is None or current[0] != proof[0])
                            and self._fresh.get((old["id"], role)) != current):
                        prefix = "commission" if proof is None else "replacement"
                        expected = self._commission_seen.setdefault(target, current) if proof is None else current
                        self._replacement_selectors[role] = (target, expected, f"{prefix}_{role}")
        if user_input is not None:
            if old and user_input.get("remove"):
                return await self.async_step_remove_zone()
            try:
                row = dict(user_input)
                fresh = {}
                kept = {}
                for role, target in self._keep_selectors.items():
                    if row.pop(f"keep_old_{role}", False):
                        replacement = self._replacement_selectors.get(role)
                        if (row.get(role) not in (None, "")
                                or (replacement and row.get(replacement[2]) not in (None, ""))):
                            raise ConfigurationChangeError("selection_changed")
                        row[role] = target
                        kept[role] = target
                for role, (target, proof, field) in self._replacement_selectors.items():
                    value = row.pop(field, None)
                    if value is not None and value != "":
                        if (row.get(role) not in (None, "") or value != target
                                or self._selection_identity(target) != proof):
                            raise ConfigurationChangeError("selection_changed")
                        row[role] = target
                        fresh[role] = proof
                # The motor field is optional; frontends may submit "" (or a
                # null) when the field was cleared. Normalize to None before
                # validation and persistence so an emptied motor never
                # survives as a stale entity or a string that parse rejects.
                if "motor" in row and not (isinstance(row["motor"], str) and row["motor"].strip()):
                    row["motor"] = None
                matches = [role in kept or role in fresh or (
                                value.strip() != self._keep_selectors.get(role)
                                and self._selection_matches(value.strip()))
                           for role in ("valve", "motor")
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
                for role in ("valve", "motor"):
                    key = row["id"], role
                    if role in kept:
                        self._keep[key] = kept[role]
                    else:
                        self._keep.pop(key, None)
                    if role in fresh:
                        self._fresh[key] = fresh[role]
                        self._selected[row[role]] = fresh[role]
                    elif old and row.get(role) != old.get(role):
                        self._fresh.pop(key, None)
            except ZoneDefinitionError as err:
                errors = _form_errors(err, zone=True)
            except ConfigurationChangeError as err:
                errors["base"] = str(err)
            else:
                return await self.async_step_zones()
        defaults = dict(old or {"interval": 3600, "duration": 90})
        if defaults.get("motor") is None:
            defaults.pop("motor", None)
        defaults["position"] = index + 1 if old else maximum
        self._keep_selectors.update(self._quarantine_selectors(old))
        switch = EntitySelector(EntitySelectorConfig(domain="switch"))
        schema = {
            vol.Required("name"): str,
            (vol.Optional("valve") if "valve" in self._keep_selectors else vol.Required("valve")): switch,
            vol.Optional("motor"): vol.Any(switch, str),
            vol.Required("interval"): _number(maximum=MAX_SECONDS),
            vol.Required("duration"): _number(maximum=MAX_SECONDS),
            vol.Required("position"): _number(1, maximum, seconds=False),
        }
        if old:
            schema[vol.Optional("remove")] = bool
        for _, _, field in self._replacement_selectors.values():
            schema[vol.Optional(field)] = switch
        for role in self._keep_selectors:
            schema[vol.Optional(f"keep_old_{role}")] = bool
        suggestions = dict(user_input if user_input is not None else defaults)
        for role in ("valve", "motor"):
            suggestions.pop(f"replacement_{role}", None)
            suggestions.pop(f"commission_{role}", None)
            value = suggestions.get(role)
            if isinstance(value, str) and not value.strip():
                suggestions.pop(role)
            elif isinstance(value, str) and (not self._selection_matches(value.strip())
                    or value == self._keep_selectors.get(role)):
                suggestions.pop(role)
        return self.async_show_form(step_id="zone", errors=errors, data_schema=(
            self.add_suggested_values_to_schema(vol.Schema(schema), suggestions)
        ))

    async def async_step_remove_zone(self, user_input=None) -> ConfigFlowResult:
        zones = self._draft["zones"]
        if user_input is not None:
            if user_input.get("confirm"):
                zone = zones.pop(self._zone_index)
                for role in ("valve", "motor"):
                    self._keep.pop((zone["id"], role), None)
                    self._fresh.pop((zone["id"], role), None)
            return await self.async_step_zones()
        return self.async_show_form(step_id="remove_zone", data_schema=vol.Schema({
            vol.Required("confirm", default=False): bool,
        }), description_placeholders={"zone": zones[self._zone_index]["name"]})
