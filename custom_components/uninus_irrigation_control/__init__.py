"""UNiNUS irrigation entry lifecycle and administrator actions."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping

import probatio

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_validation import config_entry_only_config_schema
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.service import async_register_admin_service

from .const import DOMAIN
from .field_runtime import OUTPUT_CLAIMS, FieldRuntime
from .frontend import (
    _RESOURCE_LOCK, _async_ensure_card_resource_once, _async_remove_card_resource_locked,
    async_ensure_card_path, async_ensure_card_resource, clear_card_resource_removed,
    mark_card_resource_removed,
)
from .websocket import async_register_commands
from .zone import (
    VALID_MODES, FieldConfig, Zone, ZoneDefinitionError, output_ids,
    parse_field_config, validate_roles, validate_timing,
)

_LOGGER = logging.getLogger(__name__)
_PLATFORMS = (Platform.SWITCH,)
_CANDIDATES = "reload_candidates"
_REMOVED_CLOSURES = "removed_closures"
CONFIG_SCHEMA = config_entry_only_config_schema(DOMAIN)

type OutputIdentity = tuple[str, str, str, str | None]


class EntryRuntime(FieldRuntime):
    """Lifecycle flags owned by the native entry adapter."""

    switch_forwarded = False
    ready = False
    checkpoint_loaded = False
    shutdown_confirmed = False
    disabled_switch_keys: frozenset[str] = frozenset()

    def __init__(self, hass: HomeAssistant, config: FieldConfig, entry_id: str, proofs: dict) -> None:
        super().__init__(hass, config)
        self.entry_id = entry_id
        self._proofs = {
            target: tuple(proofs[target]) if target in proofs else _output_identity(hass, target, include_disabled=True)
            for target in output_ids(config.zones)
        }

    def _binding_matches(self, entity_id: str) -> bool:
        expected = self._proofs[entity_id]
        return expected is not None and expected == _output_identity(self.hass, entity_id)

    def _lease_keys(self, targets: set[str]) -> set[str | tuple[str, str]]:
        return super()._lease_keys(targets) | _registry_lease_keys(targets, self._proofs)

    def _check_bindings(self, zones: tuple[Zone, ...]) -> None:
        super()._check_bindings(zones)
        targets = output_ids(zones)
        _check_other_fields(self.hass, self.entry_id, targets)
        for target in targets:
            identity = _check_output(self.hass, target)
            if self._proofs[target] is None:
                # Old entries never stored a proof; a late dependency may now
                # be registered. Only explicit admission can acquire it.
                self._proofs[target] = identity
            if not self._binding_matches(target):
                raise ConfigurationChangeError(f"invalid_binding：{target} 註冊身分已變更（與上次儲存的身分不符）")

    def _verify_candidate(self) -> None:
        targets = output_ids(self.config.zones)
        _check_other_fields(self.hass, self.entry_id, targets)
        for target in targets:
            _check_output(self.hass, target)
            if not self._binding_matches(target):
                raise ConfigurationChangeError(f"invalid_binding：{target} 註冊身分已變更（與上次儲存的身分不符）")

    def _watch_valve(self, zone: Zone, revoke: Callable[[], None]) -> Callable[[], None]:
        @callback
        def changed(event):
            state = event.data["new_state"]
            if state is None or state.state != "on" or not self._binding_matches(zone.valve):
                revoke()

        return async_track_state_change_event(self.hass, (zone.valve,), changed)

    async def load_persisted(self) -> None:
        await super().load_persisted()
        self.checkpoint_loaded = True


type IrrigationEntry = ConfigEntry[EntryRuntime]


class ConfigurationChangeError(HomeAssistantError):
    """The configuration draft could not be applied."""


def _owned_entry(hass: HomeAssistant, entry_id: str) -> IrrigationEntry:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError("Irrigation entry not found")
    return entry


def _output_identity(hass: HomeAssistant, entity_id: str, *, include_disabled=False) -> OutputIdentity | None:
    row = er.async_get(hass).async_get(entity_id)
    if row is None or row.platform == DOMAIN or (row.disabled_by is not None and not include_disabled):
        return None
    return row.id, row.platform, row.unique_id, row.config_entry_id


def _check_output(hass: HomeAssistant, entity_id: str) -> OutputIdentity:
    row = er.async_get(hass).async_get(entity_id)
    if row is None:
        raise ConfigurationChangeError(f"invalid_binding：{entity_id} 未在實體登錄表，請確認輸出實體已存在")
    if row.platform == DOMAIN:
        raise ConfigurationChangeError(f"invalid_binding：{entity_id} 為本整合建立的實體，不可作為輸出")
    if row.disabled_by is not None:
        raise ConfigurationChangeError(f"invalid_binding：{entity_id} 已停用")
    state = hass.states.get(entity_id)
    if state is None:
        raise ConfigurationChangeError(f"invalid_binding：{entity_id} 沒有目前狀態")
    if state.state not in ("off", "on"):
        raise ConfigurationChangeError(f"invalid_binding：{entity_id} 狀態為 {state.state}，需為 off 或 on")
    return row.id, row.platform, row.unique_id, row.config_entry_id


def _registry_lease_keys(targets: set[str], proofs: Mapping) -> set[tuple[str, str]]:
    # Row identity survives a rename, but never authorizes dispatch to a new
    # address. Dispatch and feedback still require the full exact binding.
    return {("registry", proof[0]) for target in targets
            if isinstance(proof := proofs.get(target), (tuple, list))
            and len(proof) == 4 and isinstance(proof[0], str)}


def _check_other_fields(hass: HomeAssistant, entry_id: str, targets: set[str]) -> None:
    data = hass.data[DOMAIN]
    keys = targets | _registry_lease_keys(targets, {
        target: _output_identity(hass, target, include_disabled=True) for target in targets
    })
    for target in keys:
        claim = data.get(OUTPUT_CLAIMS, {}).get(target)
        if claim is not None and claim[0].entry_id != entry_id:
            other = hass.config_entries.async_get_entry(claim[0].entry_id)
            owner = other.title if other else claim[0].entry_id
            raise ConfigurationChangeError(f"invalid_binding：{target} 已被場域「{owner}」佔用")
    for removed in data[_REMOVED_CLOSURES].values():
        runtime = removed.runtime_data
        conflicting = keys & runtime._lease_keys(output_ids(runtime.config.zones))
        if conflicting:
            raise ConfigurationChangeError(f"invalid_binding：{'/'.join(sorted({str(c) for c in conflicting}))} 與已移除場域仍有衝突")
    # Read saved mappings directly: a malformed or unloaded legacy entry still
    # reserves its names, as does a concurrent candidate waiting for reload.
    for other in hass.config_entries.async_entries(DOMAIN):
        if other.entry_id == entry_id:
            continue
        rows = other.data.get("zones")
        names = {value.strip() for row in rows if isinstance(row, dict)
                 for role in ("valve", "motor") if isinstance(value := row.get(role), str)
                 } if isinstance(rows, (tuple, list)) else set()
        proofs = other.data.get("output_identities")
        reserved = names | (_registry_lease_keys(names, proofs) if isinstance(proofs, Mapping) else set())
        if (runtime := getattr(other, "runtime_data", None)) is not None:
            reserved |= runtime._lease_keys(output_ids(runtime.config.zones))
        if not keys.isdisjoint(reserved):
            conflicting = keys & reserved
            raise ConfigurationChangeError(f"invalid_binding：{'/'.join(sorted({str(c) for c in conflicting}))} 已被其他場域佔用")
    for other_id, (_, config, proofs) in data[_CANDIDATES].items():
        names = output_ids(config.zones)
        reserved = names | _registry_lease_keys(names, proofs)
        if other_id != entry_id and not keys.isdisjoint(reserved):
            conflicting = keys & reserved
            raise ConfigurationChangeError(f"invalid_binding：{'/'.join(sorted({str(c) for c in conflicting}))} 與待處理場域（{other_id}）衝突")


async def async_apply_config(hass: HomeAssistant, entry: IrrigationEntry,
                             baseline: dict, config: FieldConfig, *,
                             selected: Mapping[str, OutputIdentity | None] | None = None) -> None:
    """Apply one checked reload; leave saved mappings intact on failure."""
    if (hass.config_entries.async_get_entry(entry.entry_id) is not entry
            or entry.domain != DOMAIN or dict(entry.data) != baseline):
        raise ConfigurationChangeError("config_changed")
    if entry.state is not ConfigEntryState.LOADED or entry.disabled_by is not None:
        raise ConfigurationChangeError("entry_not_loaded")
    candidates = hass.data[DOMAIN][_CANDIDATES]
    if entry.entry_id in candidates:
        raise ConfigurationChangeError("config_changed")
    data = baseline | config.as_dict()
    try:
        validate_timing(config, config.zones)
    except ZoneDefinitionError as err:
        raise ConfigurationChangeError("invalid_timing") from err
    previous = entry.runtime_data.config
    unchanged_wiring = (previous.mode == config.mode
                        and {(z.id, z.valve, z.motor) for z in previous.zones}
                        == {(z.id, z.valve, z.motor) for z in config.zones})
    try:
        validate_roles(config, legacy=unchanged_wiring)
    except ZoneDefinitionError as err:
        raise ConfigurationChangeError(f"invalid_binding：{err}") from err
    targets = output_ids(config.zones)
    _check_other_fields(hass, entry.entry_id, targets)
    proofs = {}
    for entity_id in targets:
        if selected is not None and (entity_id not in selected or
                selected[entity_id] != _output_identity(hass, entity_id, include_disabled=True)):
            raise ConfigurationChangeError("selection_changed")
        identity = _check_output(hass, entity_id)
        existing = entry.runtime_data._proofs.get(entity_id)
        if existing is not None and identity != existing:
            # A metadata save must not bless a reused entity ID. First remove
            # the old mapping (when closure is confirmed), then bind afresh.
            raise ConfigurationChangeError(f"invalid_binding：{entity_id} 註冊身分已變更（平台/唯一 ID 不符）")
        proofs[entity_id] = list(identity)
    data["output_identities"] = proofs
    if data == baseline and entry.title == config.name:
        return
    # Proof validation and reservation are synchronous on Core's loop. Only
    # this task may consume the reserved identities; setup and the final
    # commit revalidate them after Core's setup-lock and other reload waits.
    candidates[entry.entry_id] = (asyncio.current_task(), config, proofs)
    try:
        loaded = await hass.config_entries.async_reload(entry.entry_id)
        runtime = getattr(entry, "runtime_data", None)
        if (not loaded or entry.state is not ConfigEntryState.LOADED
                or runtime is None or not runtime.checkpoint_loaded or runtime.config is not config):
            raise ConfigurationChangeError("reload_failed")
        runtime._verify_candidate()
        hass.config_entries.async_update_entry(entry, data=data, title=config.name)
        runtime.ready = True
    except ConfigurationChangeError:
        raise
    except Exception as err:
        _LOGGER.exception("Irrigation entry reload failed")
        raise ConfigurationChangeError("reload_failed") from err
    finally:
        del candidates[entry.entry_id]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    data = hass.data.setdefault(DOMAIN, {})
    data[_CANDIDATES] = {}
    removed_closures = data.setdefault(_REMOVED_CLOSURES, {})
    async_register_commands(hass)
    await async_ensure_card_path(hass)

    @callback
    def ensure_resource(_event=None):
        hass.async_create_background_task(async_ensure_card_resource(hass), "irrigation card resource")

    ensure_resource()
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, ensure_resource)

    async def _sync_field(call: ServiceCall) -> None:
        entry = _owned_entry(hass, call.data["entry_id"])
        baseline = dict(entry.data)
        try:
            parsed = parse_field_config({**call.data, "field_id": baseline.get("field_id")}, legacy=True)
        except ZoneDefinitionError as err:
            raise ServiceValidationError(str(err)) from err
        await async_apply_config(hass, entry, baseline, parsed)

    async def _retry_shutdown(call: ServiceCall) -> None:
        entry_id = call.data["entry_id"]
        removed = entry_id in removed_closures
        entry = removed_closures[entry_id] if removed else _owned_entry(hass, entry_id)
        async with entry.setup_lock:
            if not removed and entry.state not in (ConfigEntryState.FAILED_UNLOAD, ConfigEntryState.SETUP_ERROR):
                raise ServiceValidationError("Entry has no failed lifecycle to recover")
            if (runtime := getattr(entry, "runtime_data", None)) is None:
                raise ServiceValidationError("Entry has no retained runtime")
            if not await _async_confirm_shutdown(runtime):
                raise HomeAssistantError("Irrigation shutdown is not confirmed")
            if removed:
                if not await async_unload_entry(hass, entry):
                    raise HomeAssistantError("Outputs closed, but platform unload was not confirmed")
                removed_closures.pop(entry_id, None)

    async_register_admin_service(
        hass, DOMAIN, "sync_field", _sync_field,
        schema=probatio.Schema({
            probatio.Required("entry_id"): str,
            probatio.Required("name"): str,
            probatio.Required("mode"): probatio.In(VALID_MODES),
            probatio.Required("zones"): list,
            probatio.Optional("shared_interval"): int,
            probatio.Optional("shared_duration"): int,
        }),
    )
    async_register_admin_service(
        hass, DOMAIN, "retry_shutdown", _retry_shutdown,
        schema=probatio.Schema({probatio.Required("entry_id"): str}),
    )
    return True


def _has_switch_platform(hass: HomeAssistant, entry: IrrigationEntry) -> bool:
    return any(platform.domain == Platform.SWITCH and platform.config_entry is entry
               for platform in async_get_platforms(hass, DOMAIN))


async def async_setup_entry(hass: HomeAssistant, entry: IrrigationEntry) -> bool:
    if getattr(entry, "runtime_data", None) is not None:
        # Core can re-enter after SETUP_ERROR without invoking our unloader.
        if not await async_unload_entry(hass, entry):
            return False
        del entry.runtime_data
    task, candidate, proofs = hass.data[DOMAIN][_CANDIDATES].get(entry.entry_id, (None, None, None))
    applying = candidate is not None and task is asyncio.current_task()
    if not applying:
        proofs = entry.data.get("output_identities", {})
    config = candidate if applying else parse_field_config(dict(entry.data), legacy=True)
    entry.runtime_data = runtime = EntryRuntime(hass, config, entry.entry_id, proofs or {})
    try:
        if applying:
            runtime._verify_candidate()
        await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
        # Core bulk forwarding does not expose a per-platform result.
        if not runtime.switch_forwarded or not _has_switch_platform(hass, entry):
            raise HomeAssistantError("Irrigation switch platform did not set up")
        clear_card_resource_removed(hass)
        try:
            async with hass.data[DOMAIN].setdefault(_RESOURCE_LOCK, asyncio.Lock()):
                await _async_ensure_card_resource_once(hass)
        except Exception as err:
            _LOGGER.info("Could not refresh the Lovelace card resource: %s", err)
        await runtime.resume_after_restart()
        if applying:
            runtime._verify_candidate()
    except (Exception, asyncio.CancelledError):
        if await async_unload_entry(hass, entry):
            del entry.runtime_data
        raise
    # A candidate can be visible to Core before its saved config is committed.
    # Keep its switches fenced until async_apply_config verifies and saves it.
    runtime.ready = not applying
    return True


async def _async_confirm_shutdown(runtime: EntryRuntime) -> bool:
    runtime.ready = False
    # An unreadable checkpoint may contain the only evidence of a prior run.
    # P0 starts no workers before loading it. Do not replace it with idle rows.
    if not runtime.checkpoint_loaded or runtime.shutdown_confirmed:
        return True
    try:
        await runtime.shutdown()
    except Exception:
        _LOGGER.exception("Irrigation shutdown unconfirmed; retaining runtime")
        return False
    runtime.shutdown_confirmed = True
    return True


async def async_unload_entry(hass: HomeAssistant, entry: IrrigationEntry) -> bool:
    runtime = getattr(entry, "runtime_data", None)
    if runtime is not None and not await _async_confirm_shutdown(runtime):
        return False
    if runtime is not None and _has_switch_platform(hass, entry):
        return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove our shared module once the last entry is permanently removed."""
    data = hass.data.setdefault(DOMAIN, {})
    # Core may remove the entry even when unload returns False. Keep the
    # retired, OFF-only owner reachable through retry_shutdown in this process.
    runtime = getattr(entry, "runtime_data", None)
    if runtime is not None and runtime.checkpoint_loaded and not runtime.shutdown_confirmed:
        data[_REMOVED_CLOSURES][entry.entry_id] = entry
        _LOGGER.error("Irrigation entry %s removed with unconfirmed shutdown; retry before restarting Core", entry.entry_id)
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
