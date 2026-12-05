"""UNiNUS irrigation entry lifecycle and administrator actions."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path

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
from .fault_notify import FaultNotifier, async_send_test_notification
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
_ACTIVATION = "config_activation"
_ADDRESS_ONLY = {"address_only": True}
CONFIG_SCHEMA = config_entry_only_config_schema(DOMAIN)

type OutputIdentity = tuple[str, str, str, str | None]


def _valid_output_proof(proof) -> bool:
    return (isinstance(proof, (tuple, list)) and len(proof) == 4
            and all(isinstance(part, str) and part for part in proof[:3])
            and (proof[3] is None or isinstance(proof[3], str)))


def _config_revision(entry: ConfigEntry) -> str:
    encoded = json.dumps(dict(entry.data), sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class EntryRuntime(FieldRuntime):
    """Lifecycle flags owned by the native entry adapter."""

    switch_forwarded = False
    ready = False
    _checkpoint_loaded = False
    activation_pending = False
    committed_mapping: str | None = None
    shutdown_confirmed = False
    replacement_staged = False
    recovery_settled = False
    recovery_failed_outputs: frozenset[str] = frozenset()
    replacement_write_fenced = False
    recovery_quarantined = False
    disabled_switch_keys: frozenset[str] = frozenset()

    def __init__(self, hass: HomeAssistant, config: FieldConfig, entry_id: str, proofs: dict) -> None:
        super().__init__(hass, config, notifier=FaultNotifier(hass, entry_id, config))
        self.entry_id = entry_id
        self.unresolved_outputs: dict[str, list | dict] = {}
        self._proofs = {
            target: tuple(proof) if _valid_output_proof(proof := proofs.get(target)) else None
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
            _check_output(self.hass, target)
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
        self._checkpoint_loaded = True

    @property
    def checkpoint_loaded(self) -> bool:
        # A checked reload may inspect the prior checkpoint but cannot claim
        # it for Stop, detach or unload until the new wiring is activated.
        return self._checkpoint_loaded and not self.activation_pending


type IrrigationEntry = ConfigEntry[EntryRuntime]


class ConfigurationChangeError(HomeAssistantError):
    """The configuration draft could not be applied."""


def _entry_config_image(data: dict, title: str) -> tuple[str, str]:
    # JSON identity ignores key order, but unlike Python equality it does not
    # equate booleans, integers and floats in an independently read image.
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False), title


def _activation_path(hass: HomeAssistant, entry_id: str) -> Path:
    key = hashlib.sha256(entry_id.encode()).hexdigest()
    return Path(hass.config.path(".storage", f"{DOMAIN}.activation.{key}"))


def _activation_digest(image: tuple[str, str]) -> bytes:
    # Activate exact mapping data (including its transaction tag). Core's
    # administrator title is independently editable after commissioning; the
    # transaction still compares and verifies its exact title when saving.
    return hashlib.sha256(image[0].encode()).hexdigest().encode("ascii")


def _read_activation(path: Path) -> bytes | None:
    try:
        with path.open("rb") as handle:
            return handle.read(65)
    except FileNotFoundError:
        return None
    except OSError:
        return b""  # unreadable is not a legacy entry


def _prepare_activation(path: Path, image: tuple[str, str]) -> Path:
    """Prepare and verify an inert, same-directory receipt before publication."""
    receipt = _activation_digest(image)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(receipt)
            handle.flush()
            os.fsync(handle.fileno())
        if _read_activation(staged) != receipt:
            raise OSError("Activation receipt readback differs")
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def _activation_allows(receipt: bytes | None, image: tuple[str, str], data: Mapping) -> bool:
    return (_ACTIVATION not in data if receipt is None else receipt == _activation_digest(image))


def _read_entry_config(path: Path, entry_id: str) -> tuple[str, str] | None:
    """Read the physical entry row, not Core's pending buffer or Store cache."""
    try:
        image = json.loads(path.read_bytes())
        if image["key"] != "core.config_entries" or image["version"] != 1:
            return None
        rows = [row for row in image["data"]["entries"] if row["entry_id"] == entry_id]
        if (len(rows) == 1 and rows[0]["domain"] == DOMAIN
                and isinstance(rows[0]["data"], dict) and isinstance(rows[0]["title"], str)):
            return _entry_config_image(rows[0]["data"], rows[0]["title"])
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


async def _async_read_settled_entry_config(hass: HomeAssistant, entry_id: str) -> tuple[str, str] | None:
    # Core 2026.10.4 schedules ConfigEntry writes and swallows WriteError.
    # Observe this Store's queue/lock without changing either or forcing a save.
    # Never use a deadline to infer failure while the physical writer is active.
    store = hass.config_entries._store
    deadline = hass.loop.time() + 5
    while True:
        if not store._write_lock.locked():
            if store._data is None:
                saved = await hass.async_add_executor_job(_read_entry_config, Path(store.path), entry_id)
                if store._data is None and not store._write_lock.locked():
                    return saved
            elif hass.loop.time() >= deadline:
                return None
        await asyncio.sleep(0.025)


async def _async_commit_entry_config(hass: HomeAssistant, entry: IrrigationEntry, baseline: dict,
                                     data: dict, title: str, verify: Callable[[bool], None],
                                     publish: Callable[[], None], *,
                                     begin: Callable[[], None] = lambda: None) -> None:
    """Under setup_lock, acknowledge only an independently verified Core write."""
    manager = hass.config_entries
    prior = _entry_config_image(baseline, entry.title)
    data = data | {_ACTIVATION: uuid.uuid4().hex}
    candidate = _entry_config_image(data, title)
    path = _activation_path(hass, entry.entry_id)

    async def commit() -> None:
        def verify_live(expected: tuple[str, str], *, writing: bool) -> None:
            if (manager.async_get_entry(entry.entry_id) is not entry
                    or _entry_config_image(dict(entry.data), entry.title) != expected):
                raise ConfigurationChangeError("config_changed")
            verify(writing)

        staged = None
        try:
            receipt = await hass.async_add_executor_job(_read_activation, path)
            if (not _activation_allows(receipt, prior, baseline)
                    or await _async_read_settled_entry_config(hass, entry.entry_id) != prior):
                raise ConfigurationChangeError("config_persistence_uncertain")
            verify_live(prior, writing=False)
            try:
                if receipt is None:
                    # Enroll even the legacy baseline before allowing any Core
                    # write: a bad image cannot evade the guard by losing its tag.
                    staged = await hass.async_add_executor_job(_prepare_activation, path, prior)
                    verify_live(prior, writing=False)
                    os.replace(staged, path)
                    staged = None
                staged = await hass.async_add_executor_job(_prepare_activation, path, candidate)
            except OSError as err:
                raise ConfigurationChangeError("config_persistence_uncertain") from err
            verify_live(prior, writing=False)
            begin()
            manager.async_update_entry(entry, data=data, title=title)
            saved = await _async_read_settled_entry_config(hass, entry.entry_id)
            rejected = ConfigurationChangeError("reload_failed")
            if saved == candidate:
                try:
                    verify_live(candidate, writing=True)
                    # Final linearization point. All file content I/O ran in the
                    # executor. Do not yield between live verification, this
                    # same-directory metadata rename, and in-memory publication.
                    os.replace(staged, path)
                except ConfigurationChangeError as err:
                    rejected = err
                except OSError as err:
                    _LOGGER.warning("Could not publish irrigation activation for %s: %s", entry.entry_id, err)
                else:
                    staged = None
                    publish()
                    return

            # Do not leave a rejected draft in Core memory for a later unrelated
            # save to publish. Restore only fields still owned by this write.
            if manager.async_get_entry(entry.entry_id) is entry:
                live = _entry_config_image(dict(entry.data), entry.title)
                restore = {}
                if live[0] == candidate[0]:
                    restore["data"] = baseline
                if live[1] == candidate[1] and candidate[1] != prior[1]:
                    restore["title"] = prior[1]
                if restore:
                    manager.async_update_entry(entry, **restore)
                if (saved == prior or await _async_read_settled_entry_config(hass, entry.entry_id) == prior):
                    raise rejected
            # A failed compensation cannot authorize the candidate: the
            # activation receipt still describes the old image only.
            _LOGGER.error("Irrigation ConfigEntry persistence could not be reconciled for %s", entry.entry_id)
            raise ConfigurationChangeError("config_persistence_uncertain")
        finally:
            if staged is not None:
                try:
                    await hass.async_add_executor_job(staged.unlink, True)
                except OSError:
                    _LOGGER.warning("Could not remove inert irrigation activation staging file for %s", entry.entry_id)

    # Keep the caller's setup lock/reservation until the owned Core transaction
    # has settled, even if the request is cancelled repeatedly during I/O.
    operation = commit()
    try:
        task = hass.async_create_task(operation, "irrigation ConfigEntry commit", eager_start=False)
    except BaseException:
        operation.close()
        raise
    cancelled = None
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError as err:
            cancelled = err
    if cancelled is not None and not task.cancelled():
        task.exception()
        raise cancelled
    task.result()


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


def _check_other_fields(hass: HomeAssistant, entry_id: str, targets: set[str], *, proofs: Mapping | None = None) -> None:
    data = hass.data[DOMAIN]
    if proofs is None:
        proofs = {target: _output_identity(hass, target, include_disabled=True) for target in targets}
    keys = targets | _registry_lease_keys(targets, proofs)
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
    baseline_image = _entry_config_image(baseline, entry.title)
    if (hass.config_entries.async_get_entry(entry.entry_id) is not entry
            or entry.domain != DOMAIN or _entry_config_image(dict(entry.data), entry.title) != baseline_image):
        raise ConfigurationChangeError("config_changed")
    if entry.state is not ConfigEntryState.LOADED or entry.disabled_by is not None:
        raise ConfigurationChangeError("entry_not_loaded")
    if entry.runtime_data.recovery_quarantined or entry.runtime_data.replacement_staged:
        raise ConfigurationChangeError("replacement_not_safe")
    candidates = hass.data[DOMAIN][_CANDIDATES]
    if entry.entry_id in candidates:
        raise ConfigurationChangeError("config_changed")
    data = baseline | config.as_dict()
    try:
        validate_timing(config, config.zones)
    except ZoneDefinitionError as err:
        raise ConfigurationChangeError("invalid_timing") from err
    previous = entry.runtime_data.config
    try:
        validate_roles(config, previous=previous)
    except ZoneDefinitionError as err:
        raise ConfigurationChangeError(f"invalid_binding：{err}") from err
    targets = output_ids(config.zones)
    previous_targets = output_ids(previous.zones)
    _check_other_fields(hass, entry.entry_id, targets)
    proofs = {}
    for entity_id in targets:
        existing = entry.runtime_data._proofs.get(entity_id)
        if entity_id in previous_targets and existing is None:
            # A formerly missing output may now have a foreign Registry row.
            # A save that still uses its address cannot commission that row.
            raise ConfigurationChangeError("unverified_legacy_binding")
        if selected is not None and (entity_id not in selected or
                selected[entity_id] != _output_identity(hass, entity_id, include_disabled=True)):
            raise ConfigurationChangeError("selection_changed")
        identity = _check_output(hass, entity_id)
        if existing is not None and identity != existing:
            # A metadata save must not bless a reused entity ID. First remove
            # the old mapping (when closure is confirmed), then bind afresh.
            raise ConfigurationChangeError(f"invalid_binding：{entity_id} 註冊身分已變更（平台/唯一 ID 不符）")
        proofs[entity_id] = list(identity)
    data["output_identities"] = proofs
    if _entry_config_image(data, config.name) == baseline_image:
        runtime = entry.runtime_data
        async with entry.setup_lock:
            receipt = await hass.async_add_executor_job(_read_activation, _activation_path(hass, entry.entry_id))
            persisted = await _async_read_settled_entry_config(hass, entry.entry_id)
            if (hass.config_entries.async_get_entry(entry.entry_id) is not entry
                    or _entry_config_image(dict(entry.data), entry.title) != baseline_image
                    or entry.entry_id in candidates):
                raise ConfigurationChangeError("config_changed")
            if entry.state is not ConfigEntryState.LOADED or entry.disabled_by is not None:
                raise ConfigurationChangeError("entry_not_loaded")
            if (getattr(entry, "runtime_data", None) is not runtime or not runtime.ready
                    or not runtime.checkpoint_loaded or runtime._retired or runtime.config != config):
                raise ConfigurationChangeError("reload_failed")
            if persisted != baseline_image or not _activation_allows(receipt, baseline_image, baseline):
                raise ConfigurationChangeError("config_persistence_uncertain")
            runtime._verify_candidate()
        return
    # Proof validation and reservation are synchronous on Core's loop. Only
    # this task may consume the reserved identities; setup and the final
    # commit revalidate them after Core's setup-lock and other reload waits.
    candidates[entry.entry_id] = (asyncio.current_task(), config, proofs)
    try:
        loaded = await hass.config_entries.async_reload(entry.entry_id)
        runtime = getattr(entry, "runtime_data", None)
        if (not loaded or entry.state is not ConfigEntryState.LOADED
                or runtime is None or not runtime._checkpoint_loaded or not runtime.activation_pending
                or runtime.config is not config):
            raise ConfigurationChangeError("reload_failed")
        runtime._verify_candidate()
        async with entry.setup_lock:
            def verify(_writing: bool) -> None:
                if (entry.state is not ConfigEntryState.LOADED or entry.disabled_by is not None
                        or getattr(entry, "runtime_data", None) is not runtime or runtime._retired
                        or not runtime.activation_pending):
                    raise ConfigurationChangeError("entry_not_loaded")
                runtime._verify_candidate()

            def publish() -> None:
                runtime.committed_mapping = _entry_config_image(dict(entry.data), entry.title)[0]
                runtime.activation_pending = False
                runtime.ready = True

            await _async_commit_entry_config(hass, entry, baseline, data, config.name, verify, publish)
    except ConfigurationChangeError:
        raise
    except Exception as err:
        _LOGGER.exception("Irrigation entry reload failed")
        raise ConfigurationChangeError("reload_failed") from err
    finally:
        del candidates[entry.entry_id]


def _failed_outputs(runtime: EntryRuntime) -> set[str]:
    """Exact old outputs lacking a usable closure receipt, not all ON outputs."""
    held = set().union(*runtime._owned.values())
    checking = output_ids(tuple(zone for scope in runtime._recovery_checks.values() for zone in scope))
    return set(runtime.unresolved_outputs) | {target for target in output_ids(runtime.config.zones)
            if target in held or not runtime._binding_matches(target)
            or (state := runtime.hass.states.get(target)) is None
            or state.state not in ("off", "on")
            or (target in checking and state.state != "off")}


def _recovery_obligations(runtime: EntryRuntime) -> set[str]:
    return (set(runtime.unresolved_outputs) | set().union(*runtime._owned.values())
            | output_ids(tuple(zone for scope in runtime._recovery_checks.values() for zone in scope)))


def _replacement_owner(hass, entry, baseline, *, writing=False):
    """Return only a retired owner instantiated from the committed mapping."""
    runtime = getattr(entry, "runtime_data", None)
    if (hass.config_entries.async_get_entry(entry.entry_id) is not entry
            or entry.domain != DOMAIN or entry.disabled_by is not None
            or (not writing and _entry_config_image(dict(entry.data), entry.title)
                != _entry_config_image(baseline, entry.title))
            or runtime is None or not runtime.checkpoint_loaded or not runtime._retired
            or runtime.hass is not hass or runtime.entry_id != entry.entry_id
            or runtime.committed_mapping != _entry_config_image(baseline, entry.title)[0]
            or not (entry.state in (ConfigEntryState.FAILED_UNLOAD, ConfigEntryState.SETUP_ERROR)
                    or (entry.state is ConfigEntryState.LOADED and runtime.recovery_quarantined))
            or runtime.ready or runtime.replacement_write_fenced != writing
            or runtime.shutdown_confirmed
            or entry.entry_id in hass.data[DOMAIN][_CANDIDATES]):
        return None
    return runtime


def _legacy_commission_targets(runtime, config, isolated):
    """New outputs never count as proof of the unverified wiring they replace."""
    if not any(runtime._proofs[target] is None for target in isolated):
        return set()
    targets = output_ids(config.zones)
    return (targets - runtime._proofs.keys()) | (targets & isolated)


def _isolated_replacement_data(hass, entry, baseline, config, selected, fresh, *, writing=False, reviewed=None,
                               keep=()):
    """Validate a restart-only repair without accepting isolation as an OFF report."""
    if (runtime := _replacement_owner(hass, entry, baseline, writing=writing)) is None:
        raise ConfigurationChangeError("config_changed")
    workers = (*runtime._zone_task.values(), runtime._linked_task, *runtime._stops.values())
    if (runtime._closing or runtime._persistence_unconfirmed
            or runtime._control_lock.locked() or runtime._store_lock.locked()
            or any(task is not None and not task.done() for task in workers)):
        raise ConfigurationChangeError("replacement_not_safe")
    held = set().union(*runtime._owned.values())
    failed = _failed_outputs(runtime) | runtime.recovery_failed_outputs
    if reviewed is None:
        # Recovery checks may cover a whole zone even if only one output
        # actually failed. Unaffected siblings still have to prove OFF.
        failed = (failed or _recovery_obligations(runtime)) | set(keep)
        may_settle = failed - set(keep)
    else:
        isolated_reviewed, settled_reviewed, data_reviewed = reviewed
        # Better feedback cannot expand or silently alter the reviewed action.
        # New failures still enter validation and cannot change the plan.
        failed |= isolated_reviewed | settled_reviewed | data_reviewed.get("unresolved_outputs", {}).keys()
        may_settle = settled_reviewed
    old_targets = output_ids(runtime.config.zones)
    targets = output_ids(config.zones)
    if not failed or any(not runtime._reports(target, "off") for target in old_targets - failed):
        raise ConfigurationChangeError("replacement_not_safe")

    def positions(field, target):
        return {(zone.id, role) for zone in field.zones for role in ("valve", "motor")
                if getattr(zone, role) == target}

    # Remaining uses keep the old proof and closure obligation. Removing only
    # some uses is not retirement; adding uses or mixing two identities under
    # one address would instead grant a new binding to unverified wiring.
    unresolved = {}
    isolated = set()
    settled = set()
    for target in failed:
        proposed = positions(config, target)
        old_proof = runtime._proofs[target]
        # A persisted address-only closure remains reserved until retired.
        # An initial name-only mapping may reuse the address only as a freshly
        # selected output, with separate isolation and commissioning consent.
        can_reuse = old_proof is not None or target not in baseline.get("unresolved_outputs", {})
        if not proposed or (can_reuse and all(
                (proof := fresh.get(position)) is not None and (old_proof is None or proof[0] != old_proof[0])
                for position in proposed)):
            isolated.add(target)
        elif (proposed <= positions(runtime.config, target)
              and not any(position in fresh for position in proposed)
              and selected.get(target) == old_proof):
            if (target in may_settle and target not in held and old_proof is not None
                    and list(old_proof) == baseline.get("output_identities", {}).get(target)
                    and runtime._reports(target, "off")):
                settled.add(target)
            else:
                unresolved[target] = list(old_proof) if old_proof is not None else dict(_ADDRESS_ONLY)
        else:
            raise ConfigurationChangeError("replacement_not_safe")
    if reviewed is not None and settled != settled_reviewed:
        raise ConfigurationChangeError("replacement_not_safe")
    if not isolated and not settled and (not unresolved or config == runtime.config):
        if config == runtime.config and any(proof == _ADDRESS_ONLY for proof in unresolved.values()):
            raise ConfigurationChangeError("unverified_legacy_binding")
        raise ConfigurationChangeError("replacement_not_safe")

    try:
        # Grandfathering belongs to retained bindings, not the address of a
        # separately commissioned replacement under that same entity ID.
        validate_roles(config, previous=runtime.config, replaced_outputs=frozenset(isolated & targets))
        validate_timing(config, config.zones)
        proofs = {target: None if proof == _ADDRESS_ONLY else proof for target, proof in unresolved.items()}
        retired_keys = runtime._lease_keys(failed - settled)
        for target in targets - unresolved.keys():
            identity = _check_output(hass, target)
            if target in isolated:
                # An entity ID can be reused, but not its retired Registry row
                # or any old selector occurrence left implicitly in the draft.
                if any(
                    fresh.get((zone.id, role)) != identity
                    for zone in config.zones for role in ("valve", "motor")
                    if getattr(zone, role) == target
                ):
                    raise ConfigurationChangeError("replacement_not_safe")
            if (selected.get(target) != identity
                    or (target in old_targets - failed and identity != runtime._proofs[target])
                    or ("registry", identity[0]) in retired_keys
                    or hass.states.get(target).state != "off"):
                raise ConfigurationChangeError("replacement_not_safe")
            proofs[target] = list(identity)
        # Carried addresses reserve their saved row, not the current occupant.
        # Admitted outputs above supply their freshly checked Registry proof.
        _check_other_fields(hass, entry.entry_id, targets, proofs=proofs)
    except (ZoneDefinitionError, ConfigurationChangeError) as err:
        raise ConfigurationChangeError("replacement_not_safe") from err
    data = baseline | config.as_dict() | {"output_identities": proofs}
    # The checkpoint remains in its original format. Every old obligation
    # is accounted for even if a different mode ignores its control keys:
    # explicit isolation, exact OFF with no live ownership, an unaffected
    # binding checked OFF above, or this mode-independent quarantine.
    if unresolved:
        data["unresolved_outputs"] = unresolved
    else:
        data.pop("unresolved_outputs", None)
    return isolated, settled, data


async def async_stage_isolated_replacement(hass, entry, baseline, config, selected, expected, *,
                                           fresh=None, expected_runtime=None,
                                           commissioned=()):
    fresh = fresh or {}
    async with entry.setup_lock:
        if expected_runtime is not None and getattr(entry, "runtime_data", None) is not expected_runtime:
            raise ConfigurationChangeError("config_changed")
        isolated, settled, data = _isolated_replacement_data(hass, entry, baseline, config, selected, fresh,
                                                            reviewed=expected)
        if (isolated, settled, data) != expected:
            raise ConfigurationChangeError("config_changed")
        # Keep the retired runtime, its ownership, and its checkpoint intact.
        # Core will only instantiate the new mapping in a fresh process.
        runtime = entry.runtime_data
        if set(commissioned) != _legacy_commission_targets(runtime, config, isolated):
            raise ConfigurationChangeError("commissioning_not_confirmed")

        def verify(writing: bool) -> None:
            if (getattr(entry, "runtime_data", None) is not runtime
                    or _isolated_replacement_data(hass, entry, baseline, config, selected, fresh,
                                                  writing=writing, reviewed=expected) != expected):
                raise ConfigurationChangeError("config_changed")

        def begin() -> None:
            runtime.replacement_write_fenced = True

        def publish() -> None:
            runtime.replacement_staged = True
            runtime.recovery_settled = bool(settled and not isolated)
            runtime.replacement_write_fenced = False
            # The staged image is now the committed mapping. Keep the owner
            # check consistent so the operator can continue editing the
            # remaining outputs in this same Core process; activation of the
            # new mapping still requires a restart.
            runtime.committed_mapping = _entry_config_image(dict(entry.data), entry.title)[0]

        try:
            await _async_commit_entry_config(hass, entry, baseline, data, config.name, verify, publish, begin=begin)
        except ConfigurationChangeError as err:
            if str(err) != "config_persistence_uncertain":  # No write, or physical readback verified the prior image.
                runtime.replacement_write_fenced = False
            raise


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
        if (revision := call.data.get("config_revision")) is not None and revision != _config_revision(entry):
            raise ConfigurationChangeError("config_changed")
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
            if runtime.replacement_staged:
                raise ServiceValidationError("Replacement saved; restart Home Assistant without reconnecting isolated outputs")
            if runtime.replacement_write_fenced:
                raise ServiceValidationError("Replacement write is not confirmed; irrigation controls are fenced")
            if runtime.recovery_quarantined:
                raise ServiceValidationError("Replacement incomplete; continue physical isolation in Reconfigure")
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
            probatio.Optional("config_revision"): str,
            probatio.Optional("shared_interval"): int,
            probatio.Optional("shared_duration"): int,
        }),
    )
    async_register_admin_service(
        hass, DOMAIN, "retry_shutdown", _retry_shutdown,
        schema=probatio.Schema({probatio.Required("entry_id"): str}),
    )

    async def _test_fault_notification(call: ServiceCall) -> None:
        await async_send_test_notification(hass, call.data["entry_id"])

    async_register_admin_service(
        hass, DOMAIN, "test_fault_notification", _test_fault_notification,
        schema=probatio.Schema({probatio.Required("entry_id"): str}),
    )
    return True


def _has_switch_platform(hass: HomeAssistant, entry: IrrigationEntry) -> bool:
    return any(platform.domain == Platform.SWITCH and platform.config_entry is entry
               for platform in async_get_platforms(hass, DOMAIN))


def _valid_unresolved_proof(target, proof, proofs) -> bool:
    if target not in proofs:
        return False
    if isinstance(proof, dict):
        return (set(proof) == {"address_only"} and proof["address_only"] is True
                and proofs[target] is None)
    return isinstance(proof, list) and _valid_output_proof(proof) and proof == proofs[target]


async def async_setup_entry(hass: HomeAssistant, entry: IrrigationEntry) -> bool:
    if getattr(entry, "runtime_data", None) is not None:
        # Core can re-enter after SETUP_ERROR without invoking our unloader.
        if not await async_unload_entry(hass, entry):
            return False
        del entry.runtime_data
    task, candidate, proofs = hass.data[DOMAIN][_CANDIDATES].get(entry.entry_id, (None, None, None))
    applying = candidate is not None and task is asyncio.current_task()
    if not applying:
        live_data = dict(entry.data)
        live = _entry_config_image(live_data, entry.title)
        activation = await hass.async_add_executor_job(_read_activation, _activation_path(hass, entry.entry_id))
        if (not _activation_allows(activation, live, live_data)
                or (activation is not None and await _async_read_settled_entry_config(hass, entry.entry_id) != live)
                or hass.config_entries.async_get_entry(entry.entry_id) is not entry
                or entry.disabled_by is not None or _entry_config_image(dict(entry.data), entry.title) != live):
            raise HomeAssistantError("Irrigation configuration activation is not verified")
        proofs = entry.data.get("output_identities", {})
    config = candidate if applying else parse_field_config(dict(entry.data), legacy=True)
    if not isinstance(proofs, Mapping):
        proofs = {}
    unresolved = entry.data.get("unresolved_outputs", {})
    if (not isinstance(unresolved, dict) or not set(unresolved) <= output_ids(config.zones)
            or any(not _valid_unresolved_proof(target, proof, proofs)
                   for target, proof in unresolved.items())):
        raise HomeAssistantError("Invalid irrigation recovery quarantine")
    entry.runtime_data = runtime = EntryRuntime(hass, config, entry.entry_id, proofs)
    runtime.activation_pending = applying
    if not applying:
        runtime.committed_mapping = live[0]
    runtime.unresolved_outputs = {**unresolved, **{
        target: dict(_ADDRESS_ONLY) for target, proof in runtime._proofs.items() if proof is None
    }}
    runtime.recovery_quarantined = bool(runtime.unresolved_outputs)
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
        if runtime.recovery_quarantined:
            runtime.recovery_failed_outputs = frozenset(_failed_outputs(runtime))
            runtime._retired = True  # No command or checkpoint rewrite while claims are pending.
        if applying:
            runtime._verify_candidate()
    except (Exception, asyncio.CancelledError):
        if await async_unload_entry(hass, entry):
            del entry.runtime_data
        raise
    # A candidate can be visible to Core before its saved config is committed.
    # Keep its switches fenced until async_apply_config verifies and saves it.
    runtime.ready = not applying and not runtime.recovery_quarantined
    return True


async def _async_confirm_shutdown(runtime: EntryRuntime) -> bool:
    runtime.ready = False
    if runtime.replacement_staged:
        return False  # Do not issue commands to the retired wiring after staging.
    if runtime.replacement_write_fenced:
        return False  # This process cannot assume which mapping survived the write.
    # An unreadable checkpoint may contain the only evidence of a prior run.
    # P0 starts no workers before loading it. Do not replace it with idle rows.
    if not runtime.checkpoint_loaded or runtime.shutdown_confirmed:
        return True
    if runtime.recovery_quarantined:
        return False  # The old proofs remain reserved until another checked recovery.
    try:
        await runtime.shutdown()
    except Exception:
        runtime.recovery_failed_outputs |= frozenset(_failed_outputs(runtime))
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
