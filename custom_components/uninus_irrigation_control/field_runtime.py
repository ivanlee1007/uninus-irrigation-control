"""Irrigation state machine for one field.

Safety rules (enforced here, NOT trusted to the card):
  - valve confirmed on before the motor is commanded on (爆管 risk)
  - motor confirmed off before the valve is commanded off (爆管 risk)
  - stop and latch faults on unconfirmed output transitions or lost feedback

Per-zone tasks in independent mode; a single sequential task in linked mode.
The runtime is owned per-entry by the switch platform so entities come and
configured zones disappear with the entry (HA unload).
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .const import (
    DOMAIN,
    MOTOR_OFF_TIMEOUT,
    MOTOR_WAIT_TIMEOUT,
    STORE_VERSION,
    VALVE_OFF_TIMEOUT,
    VALVE_WAIT_TIMEOUT,
)
from .zone import FieldConfig, Zone, ZoneDefinitionError, output_ids, validate_roles, validate_timing

_LOGGER = logging.getLogger(__name__)

IDLE = "idle"
VALVE_OPENING = "valve_opening"
WATERING = "watering"
VALVE_CLOSING = "valve_closing"
PAUSE = "pause"
ERROR = "error"
_QUIESCENT_PHASES = (IDLE, PAUSE)
OUTPUT_CLAIMS = "output_claims"


class _PersistenceError(HomeAssistantError):
    """The requested checkpoint could not be confirmed on disk."""


class ZoneState:
    def __init__(self) -> None:
        self.enabled = False
        self.phase = IDLE
        self.remaining = 0


class FieldRuntime:
    def __init__(self, hass: HomeAssistant, config: FieldConfig, *, notifier=None) -> None:
        self.hass = hass
        self.config = config
        # Best-effort fault notification pipeline (fault_notify.FaultNotifier).
        # None keeps every notification hook a no-op for offline safety tests.
        self.fault_notifier = notifier
        self.store: Store = Store(
            hass, STORE_VERSION, f"uninus_irrigation_control.{config.field_id}", atomic_writes=True
        )
        self.zone_states: dict[str, ZoneState] = {z.id: ZoneState() for z in config.zones}

        # Linked-mode field-wide state.
        self.enabled = False
        self.phase = IDLE
        self.remaining = 0
        self.current_zone_id: str | None = None
        self._round_results: dict[str, str] = {}

        self._zone_task: dict[str, asyncio.Task] = {}
        self._linked_task: asyncio.Task | None = None
        self._entities: dict[str, object] = {}  # zone_id / "__field__" -> SwitchEntity
        # Record obligations before ON, including when the ON report never arrives.
        self._owned: dict[str, set[str]] = {z.id: set() for z in config.zones}
        # Only the current worker closure can still be settling after OFF.
        # Round history and field reservations never confer OFF authority.
        self._closing: dict[str, set[str]] = {}
        keys = ("__field__",) if config.is_linked else tuple(self.zone_states)
        self._stop_events = {key: asyncio.Event() for key in keys}
        self._stops: dict[str, asyncio.Task] = {}
        self._control_lock = asyncio.Lock()
        self._store_lock = asyncio.Lock()
        self._store_faults: set[str] = set()
        self._cycle_faults: set[str] = set()
        self._persistence_unconfirmed: set[str] = set()
        self._boot_recovery: set[str] = set()
        # Keep the recovery feedback scope until the first subsequent ON.
        self._recovery_checks: dict[str, tuple[Zone, ...]] = {}
        # Keep the pre-ON breadcrumb through PAUSE, including when a different
        # independent zone saves the shared Store. Only a confirmed Stop clears it.
        self._touched: set[str] = set()
        self._retired = False
        self._claims = hass.data.setdefault(DOMAIN, {}).setdefault(OUTPUT_CLAIMS, {})

    def add_entity(self, key: str, entity) -> None:
        self._entities[key] = entity

    def remove_entity(self, key: str, entity, *, checkpoint_loaded: bool) -> None:
        if self._entities.get(key) is not entity:
            return
        del self._entities[key]
        # Entry unload already owns closure (or has refused unload). A setup
        # rollback with an unread checkpoint must not replace it with idle.
        if self._retired:
            return
        self._stop_events[key].set()
        if self.config.is_linked:
            st, zones = self, self.config.zones
        else:
            st = self.zone_states[key]
            zones = tuple(zone for zone in self.config.zones if zone.id == key)
        st.enabled = False
        if not checkpoint_loaded:
            return
        stop = self._request_stop(key, st, zones)
        # Keep Core's entity removal independent of a held provider ACK. The
        # runtime still owns the drain and any failed OFF remains retryable.
        stop.add_done_callback(self._report_entity_stop)

    @staticmethod
    def _report_entity_stop(stop: asyncio.Task) -> None:
        if not stop.cancelled() and (err := stop.exception()) is not None:
            _LOGGER.error("Irrigation switch removed with unconfirmed stop", exc_info=err)

    def _refresh(self, key: str) -> None:
        entity = self._entities.get(key)
        if entity is not None:
            try:
                entity.async_write_ha_state()
            except Exception:  # noqa: BLE001
                pass

    # ─── persistence ─────────────────────────────────────────────────────

    async def load_persisted(self) -> None:
        data = await self.store.async_load() or {}
        if self.config.is_linked:
            linked = data.get("field") or {}
            self.enabled = bool(linked.get("enabled"))
            self.phase = linked.get("phase") or IDLE
            self.remaining = int(linked.get("remaining") or 0)
            self.current_zone_id = linked.get("current_zone_id")
            if linked.get("touched"):
                self._touched.add("__field__")
            return
        zones = data.get("zones") or {}
        for zid, raw in zones.items():
            state = self.zone_states.get(zid)
            if state is None or not isinstance(raw, dict):
                continue
            state.enabled = bool(raw.get("enabled"))
            state.phase = raw.get("phase") or IDLE
            state.remaining = int(raw.get("remaining") or 0)
            if raw.get("touched"):
                self._touched.add(zid)

    async def persist(self, *, idle_key: str | None = None,
                      on_confirmed: Callable[[], None] | None = None) -> None:
        def row(key, state):
            idle = key == idle_key
            result = {
                # An admitted worker that has not reached its pre-ON save
                # must not leak enabled/idle into a sibling's checkpoint.
                "enabled": not idle and state.enabled and key in self._touched,
                "phase": IDLE if idle else (ERROR if key in self._store_faults else state.phase),
                "remaining": 0 if idle else state.remaining,
                "touched": not idle and key in self._touched,
            }
            if self.config.is_linked:
                result["current_zone_id"] = None if idle else self.current_zone_id
            return result

        async def save_and_verify() -> None:
            async with self._store_lock:
                data = ({"field": row("__field__", self)} if self.config.is_linked else
                        {"zones": {key: row(key, state) for key, state in self.zone_states.items()}})
                try:
                    await self.store.async_save(data)
                    # Store may log a write error and return normally. Read the
                    # file, not async_load(), which may serve a pending image.
                    if not await self.hass.async_add_executor_job(self._checkpoint_matches, data):
                        raise OSError("irrigation Store readback differs from checkpoint")
                except Exception as err:
                    raise _PersistenceError("灌溉狀態寫入未確認") from err
                if on_confirmed is not None:
                    # Commit its memory image before a queued sibling captures
                    # the next whole-field checkpoint.
                    on_confirmed()

        await self._settle_io(save_and_verify())

    def _checkpoint_matches(self, data: dict) -> bool:
        saved = json.loads(Path(self.store.path).read_bytes())
        return (saved.get("version") == STORE_VERSION and saved.get("key") == self.store.key
                and saved.get("data") == data)

    def _mark_store_fault(self, key: str, st, err: _PersistenceError) -> None:
        self._store_faults.add(key)
        self._persistence_unconfirmed.add(key)
        self._stop_events[key].set()
        st.enabled = False
        st.phase = ERROR
        st.remaining = 0
        _LOGGER.error("%s: %s: %s", key, err, err.__cause__)
        self._refresh(key)
        self._notify_fault(key, "store_fault", reason=f"狀態儲存未確認（{err}）")

    # ─── helpers ─────────────────────────────────────────────────────────

    def _fault_scope(self, key: str) -> tuple[Zone | None, list[str]]:
        """Zone and output entities relevant to a fault on one control key."""
        zones = (tuple(self.config.zones) if key == "__field__"
                 else tuple(z for z in self.config.zones if z.id == key))
        if not zones:
            return None, []
        entities = [e for z in zones for e in (z.valve, z.motor) if e]
        return (zones[0] if len(zones) == 1 else None), entities

    def _notify_fault(self, key: str, fault_type: str, *, zone: Zone | None = None,
                      entities: list[str] | None = None, reason: str = "") -> None:
        """Best-effort fault notification; never changes safety behaviour."""
        if self.fault_notifier is None:
            return
        if entities is None or zone is None:
            scope_zone, scope_entities = self._fault_scope(key)
            zone = scope_zone if zone is None else zone
            entities = scope_entities if entities is None else entities
        self.fault_notifier.schedule(key, fault_type, zone=zone, entities=entities, reason=reason)

    def _effective_seconds(self, zone: Zone) -> tuple[int, int]:
        if self.config.mode == "linked":
            return self.config.shared_interval, self.config.shared_duration
        return zone.interval, zone.duration

    def _state(self, zone_id: str) -> ZoneState:
        return self.zone_states[zone_id]

    def snapshot(self) -> dict:
        if self.config.is_linked:
            zones = []
            for z in self.config.zones:
                status = "pending"
                if self.enabled or self.phase == ERROR:
                    status = self._round_results.get(z.id, "pending")
                    if status == "pending" and z.id == self.current_zone_id:
                        status = "active"
                zones.append({**self._zone_state(z), "status": status})
            return {
                "mode": self.config.mode,
                "field_id": self.config.field_id,
                "name": self.config.name,
                "enabled": self.enabled,
                "phase": self.phase,
                "remaining": self.remaining,
                "current_zone_id": self.current_zone_id,
                "closure_unconfirmed": any(self._owned.values()),
                "persistence_unconfirmed": "__field__" in self._persistence_unconfirmed,
                "shared_interval": self.config.shared_interval if self.config.mode == "linked" else None,
                "shared_duration": self.config.shared_duration if self.config.mode == "linked" else None,
                "switch_entity_id": getattr(self._entities.get("__field__"), "entity_id", None),
                "zones": zones,
            }

        zones = []
        for z in self.config.zones:
            st = self.zone_states[z.id]
            zone = self._zone_state(z)
            zone.update({"enabled": st.enabled, "phase": st.phase, "remaining": st.remaining})
            zones.append(zone)
        return {
            "mode": "independent",
            "field_id": self.config.field_id,
            "name": self.config.name,
            "zones": zones,
        }

    def zone_snapshot(self, zone_id: str) -> dict:
        zone = next((z for z in self.config.zones if z.id == zone_id), None)
        if zone is None:
            return {}
        st = self.zone_states[zone_id]
        return {**self._zone_state(zone), "enabled": st.enabled, "phase": st.phase, "remaining": st.remaining}

    def _zone_state(self, zone: Zone) -> dict:
        valve_state = self.hass.states.get(zone.valve)
        motor_state = self.hass.states.get(zone.motor) if zone.motor else None
        interval, duration = self._effective_seconds(zone)
        entity = self._entity_for(zone.id)
        return {
            "id": zone.id,
            "name": zone.name,
            "valve": zone.valve,
            "motor": zone.motor,
            "interval": interval,
            "duration": duration,
            "valve_on": valve_state is not None and valve_state.state == "on",
            "motor_on": motor_state is not None and motor_state.state == "on",
            "motor_bound": zone.motor is not None,
            "closure_unconfirmed": bool(self._owned[zone.id]),
            "persistence_unconfirmed": self._key(zone) in self._persistence_unconfirmed,
            "switch_entity_id": getattr(entity, "entity_id", None),
        }

    def _entity_for(self, zone_id: str):
        # Independent mode: one switch per zone. Linked mode: one switch per field.
        if self.config.is_linked:
            return self._entities.get("__field__")
        return self._entities.get(zone_id)

    # ─── physical commands ───────────────────────────────────────────────

    @staticmethod
    async def _settle_io(coro):
        """Join admitted I/O before propagating cancellation of its waiter."""
        operation = asyncio.ensure_future(coro)
        cancelled = False
        try:
            while not operation.done():
                try:
                    await asyncio.shield(operation)
                except asyncio.CancelledError:
                    cancelled = True
            return operation.result()
        finally:
            if cancelled:
                raise asyncio.CancelledError

    def _binding_matches(self, entity_id: str) -> bool:
        """The native adapter supplies the captured registry identity."""
        return True

    def _reports(self, entity_id: str, expected: str) -> bool:
        state = self.hass.states.get(entity_id)
        return self._binding_matches(entity_id) and state is not None and state.state == expected

    async def _turn_on(self, zone: Zone, entity_id: str, wait: float, *, pump=False,
                       deadline: float | None = None, on_admitted: Callable[[], float] | None = None) -> bool:
        key = self._key(zone)
        stopping = self._stop_events[key]

        async def dispatch() -> bool:
            # Recheck inside the owned task, where the actual service enters.
            nonlocal deadline
            if deadline is not None and time.monotonic() >= deadline:
                return False
            if stopping.is_set() or not self._recovery_ready(key, self._cycle_state(zone)):
                return False
            if self._claims.get(entity_id) != (self, key):
                return False
            if not self._reports(entity_id, "off"):
                return False  # Never adopt pre-existing ON or unknown feedback.
            if pump and not self._reports(zone.valve, "on"):
                return False
            if not pump and zone.motor and not self._reports(zone.motor, "off"):
                return False
            self._recovery_checks.pop(key, None)
            self._owned[zone.id].add(entity_id)
            if on_admitted is not None:
                deadline = on_admitted()
            await self.hass.services.async_call(
                "switch", "turn_on", {"entity_id": entity_id}, blocking=True
            )
            return True

        try:
            operation = (self._supervise_motor_on(zone, dispatch, deadline)
                         if pump and deadline is not None else dispatch())
            if not await self._settle_io(operation) or stopping.is_set():
                return False
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("無法啟動 %s: %s", entity_id, err)
            return False
        if deadline is not None:
            wait = min(wait, max(0.0, deadline - time.monotonic()))
        return await self._wait_for_state(entity_id, "on", wait, stopping=stopping)

    async def _supervise_motor_on(self, zone: Zone, dispatch, deadline: float) -> bool:
        """Protect an actionable motor without treating OFF as retraction of ON."""
        stopping = self._stop_events[self._key(zone)]
        on = asyncio.create_task(dispatch())
        wake = asyncio.create_task(stopping.wait())
        early_off = None
        try:
            while not on.done():
                remaining = deadline - time.monotonic()
                if not stopping.is_set() and (remaining <= 0 or not self._reports(zone.valve, "on")):
                    self._latch_cycle_fault(zone, fault_type="valve_unconfirmed",
                                            reason="啟泵期間失去電磁閥開啟確認",
                                            entities=[e for e in (zone.valve, zone.motor) if e])
                    self._refresh(self._key(zone))
                if stopping.is_set():
                    if zone.motor in self._owned[zone.id] and self._reports(zone.motor, "on"):
                        early_off = asyncio.create_task(self._submit_off(zone.motor))
                        break
                    # ON may report late; never send early OFF to an unowned or
                    # replaced endpoint. The admitted call remains owned.
                    await asyncio.wait((on,), timeout=0.05)
                else:
                    await asyncio.wait((on, wake), timeout=min(0.05, remaining))
            return await on
        finally:
            wake.cancel()  # Only a local event waiter, never admitted provider I/O.
            if early_off is not None:
                await early_off
            # Join both admitted services, but don't wait for early telemetry.
            # Only the ordered unwind after ON returns can confirm motor OFF.

    async def _submit_off(self, entity_id: str) -> bool:
        if not self._binding_matches(entity_id):
            return False  # A replacement never inherits outstanding OFF authority.
        try:
            await self.hass.services.async_call(
                "switch", "turn_off", {"entity_id": entity_id}, blocking=True
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("無法關閉 %s: %s", entity_id, err)
            return False
        return True  # Service completion alone says nothing about OFF feedback.

    async def _turn_off(self, entity_id: str, wait: float) -> bool:
        before = self.hass.states.get(entity_id)
        reported = getattr(before, "last_reported", None)
        if not await self._submit_off(entity_id):
            return False
        return await self._wait_for_state(entity_id, "off", wait, after=(before, reported))

    async def _wait_for_state(self, entity_id: str, state: str, timeout: float, *,
                              after=None, stopping: asyncio.Event | None = None) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            current = self.hass.states.get(entity_id)
            if not self._binding_matches(entity_id):
                return False
            if current is not None and current.state == state:
                if (after is None or current is not after[0]
                        or getattr(current, "last_reported", None) != after[1]):
                    return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            delay = min(0.5, remaining)
            if stopping is None:
                await asyncio.sleep(delay)
            else:
                try:
                    await asyncio.wait_for(stopping.wait(), timeout=delay)
                except TimeoutError:
                    continue
                return False

    # ─── cycle logic ─────────────────────────────────────────────────────

    def _cycle_state(self, zone: Zone):
        # Independent mode: per-zone state. Linked mode: the field itself is the state.
        if self.config.is_linked:
            return self
        return self.zone_states[zone.id]

    async def _water_until(self, zone: Zone, deadline: float, revoke: Callable[[], None]) -> bool:
        st = self._cycle_state(zone)
        key = self._key(zone)
        while not self._stop_events[key].is_set():
            if not self._reports(zone.valve, "on") or (zone.motor and not self._reports(zone.motor, "on")):
                revoke()
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            st.remaining = math.ceil(remaining)
            self._refresh(key)
            await self._interruptible_wait(key, min(0.25, remaining))
        # An explicit Stop is not a failed watering checkpoint.
        return key not in self._cycle_faults and key not in self._store_faults

    async def _pause_loop(self, zone: Zone, seconds: int) -> None:
        st = self._cycle_state(zone)
        remaining = seconds
        st.phase = PAUSE
        key = "__field__" if self.config.is_linked else zone.id
        while remaining > 0 and st.enabled:
            st.remaining = remaining
            self._refresh(key)
            await self._interruptible_wait(key, 1)
            remaining -= 1
        st.remaining = 0

    async def _interruptible_wait(self, key: str, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop_events[key].wait(), timeout=seconds)
        except TimeoutError:
            pass

    def _watch_valve(self, zone: Zone, revoke: Callable[[], None]) -> Callable[[], None]:
        return lambda: None  # Core adapter subscribes; the countdown also samples feedback.

    def _latch_cycle_fault(self, zone: Zone, *, fault_type: str = "cycle_fault",
                           reason: str = "", entities: list[str] | None = None) -> None:
        key = self._key(zone)
        self._cycle_faults.add(key)
        self._stop_events[key].set()
        self._cycle_state(zone).enabled = False
        if entities is None:
            entities = ([zone.valve] +
                        ([zone.motor] if fault_type == "motor_unconfirmed" and zone.motor else []))
        self._notify_fault(key, fault_type, zone=zone, entities=entities,
                           reason=reason or "灌溉輸出開啟未確認")

    async def _run_zone_cycle(self, zone: Zone, duration: int) -> bool:
        if self.config.is_linked:
            self.current_zone_id = zone.id
        st = self._cycle_state(zone)
        key = self._key(zone)
        stopping = self._stop_events[key]
        watered = False
        unwatch = None
        checkpoint = None
        deadline = None

        def admitted() -> float:
            nonlocal deadline
            # Count from the earliest admitted ON, not its ACK or a Store write.
            deadline = time.monotonic() + duration
            return deadline

        async def save_watering() -> None:
            try:
                await self.persist()
            except _PersistenceError as err:
                self._mark_store_fault(key, st, err)

        def revoke() -> None:
            if not stopping.is_set():
                _LOGGER.error("%s: 灌溉中失去輸出開啟確認", zone.name)
                self._latch_cycle_fault(zone, fault_type="valve_unconfirmed",
                                        reason="灌溉中失去輸出開啟確認",
                                        entities=[zone.valve])

        try:
            st.phase = VALVE_OPENING
            st.remaining = 0
            self._touched.add(key)
            self._refresh(key)
            await self.persist()
            if stopping.is_set():
                return False
            if not await self._turn_on(zone, zone.valve, VALVE_WAIT_TIMEOUT, on_admitted=admitted):
                if not stopping.is_set():
                    _LOGGER.error("%s: 電磁閥無法確認開啟", zone.name)
                    self._latch_cycle_fault(zone, fault_type="valve_unconfirmed",
                                            reason="電磁閥無法確認開啟",
                                            entities=[zone.valve])
            elif not stopping.is_set():
                unwatch = self._watch_valve(zone, revoke)
                if not self._reports(zone.valve, "on"):
                    revoke()
                if zone.motor and not await self._turn_on(
                        zone, zone.motor, MOTOR_WAIT_TIMEOUT, pump=True, deadline=deadline):
                    if not stopping.is_set():
                        _LOGGER.error("%s: 馬達無法確認開啟", zone.name)
                        self._latch_cycle_fault(zone, fault_type="motor_unconfirmed",
                                                reason="馬達無法確認開啟",
                                                entities=[e for e in (zone.valve, zone.motor) if e])
                elif not stopping.is_set():
                    st.phase = WATERING
                    st.remaining = max(0, math.ceil(deadline - time.monotonic()))
                    self._refresh(key)
                    checkpoint = asyncio.create_task(save_watering())
                    watered = await self._water_until(zone, deadline, revoke)
        except _PersistenceError as err:
            self._mark_store_fault(key, st, err)
        finally:
            if unwatch is not None:
                unwatch()
            previously_owned = self._owned[zone.id].copy()
            self._closing[zone.id] = previously_owned
            try:
                try:
                    await self._close_zone(zone)
                finally:
                    # Safety cleanup does not wait for storage; lifecycle completion
                    # still joins the admitted write and honors any late failure.
                    if checkpoint is not None:
                        try:
                            await self._settle_io(checkpoint)
                        finally:
                            # A late Store result must not turn stale OFF feedback into
                            # permission for a following zone (or discard retry authority).
                            self._owned[zone.id].update(
                                target for target in previously_owned if not self._reports(target, "off")
                            )
            finally:
                del self._closing[zone.id]
            closed = not self._owned[zone.id]
            watered = watered and key not in self._store_faults
            if not closed:
                st.enabled = False
                if self.config.is_linked:
                    self._round_results[zone.id] = "failed"
            if not (watered and closed):
                st.phase = ERROR
                st.remaining = 0
                if self.config.is_linked and (key in self._store_faults or key in self._cycle_faults):
                    self._round_results[zone.id] = "failed"
                self._refresh(key)
                try:
                    await self.persist()
                except _PersistenceError as err:
                    self._mark_store_fault(key, st, err)
                    if self.config.is_linked:
                        self._round_results[zone.id] = "failed"
                else:
                    self._persistence_unconfirmed.discard(key)
        return watered and closed

    def _key(self, zone: Zone) -> str:
        return "__field__" if self.config.is_linked else zone.id

    async def _close_zone(self, zone: Zone) -> bool:
        """Release only owned outputs that still report OFF at closure."""
        acknowledged: set[str] = set()
        owned = self._owned[zone.id]
        try:
            await self._settle_io(self._unwind_zone(zone, acknowledged))
        finally:
            # Keep ownership through the last await: an earlier OFF report may
            # become invalid during the valve service or while joining cleanup.
            for entity_id in acknowledged:
                if self._reports(entity_id, "off"):
                    owned.remove(entity_id)
                else:
                    _LOGGER.error("%s: %s 關閉確認已失效", zone.name, entity_id)
        return not owned

    async def _unwind_zone(self, zone: Zone, acknowledged: set[str]) -> None:
        """Request OFF only for owned outputs, in pump-before-valve order."""
        owned = self._owned[zone.id]
        if zone.motor in owned:
            if not await self._turn_off(zone.motor, MOTOR_OFF_TIMEOUT):
                _LOGGER.error("%s: 馬達關閉未確認，不送出電磁閥關閉命令", zone.name)
                return
            acknowledged.add(zone.motor)
        if zone.valve in owned:
            # An unowned motor must not be commanded, but still must be OFF.
            if zone.motor:
                if not self._reports(zone.motor, "off"):
                    _LOGGER.error("%s: 馬達未處於關閉狀態，不關閉電磁閥", zone.name)
                    return
            st = self._cycle_state(zone)
            st.phase = VALVE_CLOSING
            st.remaining = 0
            self._refresh(self._key(zone))
            if not await self._turn_off(zone.valve, VALVE_OFF_TIMEOUT):
                _LOGGER.error("%s: 電磁閥關閉未確認", zone.name)
                return
            acknowledged.add(zone.valve)

    async def _run_independent_zone(self, zone: Zone) -> None:
        st = self.zone_states[zone.id]
        interval, duration = self._effective_seconds(zone)
        try:
            while st.enabled:
                completed = await self._run_zone_cycle(zone, duration)
                if not st.enabled or not completed:
                    return
                await self._pause_loop(zone, interval)
        except asyncio.CancelledError:
            st.enabled = False
        finally:
            st.phase = ERROR if (self._owned[zone.id] or zone.id in self._store_faults
                                 or zone.id in self._boot_recovery or zone.id in self._cycle_faults) else IDLE
            st.remaining = 0
            self._refresh(zone.id)
            self._release_worker_claim(zone.id, (zone,))

    async def _run_linked(self) -> None:
        try:
            while self.enabled and self.config.zones:
                self._round_results.clear()
                if self.config.mode == "linked":
                    # Shared timing: all zones serve in one round without any
                    # per-zone interval; a single shared interval follows the
                    # round, then the loop restarts at the first zone.
                    for zone in self.config.zones:
                        if not self.enabled:
                            return
                        _, duration = self._effective_seconds(zone)
                        completed = await self._run_zone_cycle(zone, duration)
                        if not self.enabled:
                            return
                        self._round_results[zone.id] = "done" if completed else "failed"
                        if not completed:
                            self._refresh("__field__")
                            return
                    await self._pause_loop(self.config.zones[0], self.config.shared_interval)
                else:
                    for zone in self.config.zones:
                        if not self.enabled:
                            return
                        interval, duration = self._effective_seconds(zone)
                        completed = await self._run_zone_cycle(zone, duration)
                        if not self.enabled:
                            return
                        self._round_results[zone.id] = "done" if completed else "failed"
                        if not completed:
                            self._refresh("__field__")
                            return
                        await self._pause_loop(zone, interval)
        except asyncio.CancelledError:
            self.enabled = False
        finally:
            self.remaining = 0
            if (any(self._owned.values()) or "__field__" in self._store_faults
                    or "__field__" in self._boot_recovery or "__field__" in self._cycle_faults):
                self.phase = ERROR
                if self.current_zone_id is not None:
                    self._round_results[self.current_zone_id] = "failed"
            else:
                self.phase = IDLE
                self.current_zone_id = None
                self._round_results.clear()
            self._refresh("__field__")
            self._release_worker_claim("__field__", self.config.zones)

    # ─── control API ──────────────────────────────────────────────────────

    def _start_zone_task(self, zone: Zone) -> None:
        existing = self._zone_task.get(zone.id)
        if existing is not None and not existing.done():
            return
        self._zone_task[zone.id] = self.hass.async_create_task(self._run_independent_zone(zone))

    def _start_linked_task(self) -> None:
        existing = self._linked_task
        if existing is not None and not existing.done():
            return
        self._linked_task = self.hass.async_create_task(self._run_linked())

    async def enable_zone(self, zone_id: str, *, authorized: Callable[[], bool] | None = None) -> None:
        zone = next((z for z in self.config.zones if z.id == zone_id), None)
        if zone is None:
            raise ValueError(f"unknown zone: {zone_id}")
        if self.config.is_linked:
            return  # linked mode: field switch only
        await self._enable(zone_id, self.zone_states[zone_id], (zone,), lambda: self._start_zone_task(zone),
                           authorized=authorized)

    async def disable_zone(self, zone_id: str) -> None:
        zone = next((z for z in self.config.zones if z.id == zone_id), None)
        if zone is None:
            raise ValueError(f"unknown zone: {zone_id}")
        if self.config.is_linked:
            raise ValueError("disable_zone only valid in independent mode")
        await asyncio.shield(self._request_stop(zone_id, self.zone_states[zone_id], (zone,)))

    async def enable_field(self, *, authorized: Callable[[], bool] | None = None) -> None:
        if not self.config.is_linked:
            raise ValueError("enable_field only valid in linked mode")
        await self._enable("__field__", self, self.config.zones, self._start_linked_task, authorized=authorized)

    async def disable_field(self) -> None:
        if not self.config.is_linked:
            raise ValueError("disable_field only valid in linked mode")
        await asyncio.shield(self._request_stop("__field__", self, self.config.zones))

    def _check_timing(self, zones: tuple[Zone, ...]) -> None:
        if not zones:
            raise HomeAssistantError("請先設定至少一個灌溉區域")
        try:
            validate_timing(self.config, zones)
        except ZoneDefinitionError as err:
            raise HomeAssistantError(str(err)) from err

    def _check_bindings(self, zones: tuple[Zone, ...]) -> None:
        try:
            validate_roles(self.config, previous=self.config)
        except ZoneDefinitionError as err:
            raise HomeAssistantError(str(err)) from err
        if not self.config.is_linked:
            for other in self.config.zones:
                if other.id != zones[0].id and other.id in self._boot_recovery:
                    if not output_ids(zones).isdisjoint(output_ids((other,))):
                        raise HomeAssistantError("其他獨立區域需要確認灌溉輸出已關閉")

    def _lease_keys(self, targets: set[str]) -> set[str | tuple[str, str]]:
        return set(targets)

    def _claim_outputs(self, key: str, zones: tuple[Zone, ...]) -> None:
        targets = self._lease_keys(output_ids(zones))
        # HA's loop serializes the entire check-and-claim without an await.
        if any(self._claims.get(target, (self, key)) != (self, key) for target in targets):
            raise HomeAssistantError("其他灌溉控制正使用相同的輸出")
        self._claims.update((target, (self, key)) for target in targets)

    def _release_worker_claim(self, key: str, zones: tuple[Zone, ...]) -> None:
        stop = self._stops.get(key)
        if (any(self._owned[z.id] for z in zones) or (stop is not None and not stop.done())
                or key in self._store_faults or key in self._boot_recovery or key in self._cycle_faults):
            return  # The explicit, verified Stop owns lease release.
        self._release_outputs(key, zones)

    def _release_outputs(self, key: str, zones: tuple[Zone, ...]) -> None:
        for target in self._lease_keys(output_ids(zones)):
            if self._claims.get(target) == (self, key):
                del self._claims[target]

    async def _enable(self, key: str, st, zones: tuple[Zone, ...], start,
                      *, authorized: Callable[[], bool] | None) -> None:
        while True:
            async with self._control_lock:
                if self._retired:
                    raise HomeAssistantError("灌溉控制已停止載入，無法啟動")
                if authorized is not None and not authorized():
                    raise HomeAssistantError("Irrigation switch is no longer attached")
                stop = self._stops.get(key)
                if stop is None or stop.done():
                    if st.enabled:  # duplicate ON must not reset a running cycle
                        return
                    if any(self._owned[z.id] for z in zones):
                        raise HomeAssistantError("灌溉輸出關閉尚未確認，請先重試停止")
                    if key in self._store_faults or key in self._boot_recovery or key in self._cycle_faults:
                        raise HomeAssistantError("灌溉狀態需要復原，請確認設備後先執行停止")
                    self._check_bindings(zones)
                    self._check_timing(zones)
                    if not self._outputs_report_off(zones):
                        raise HomeAssistantError("灌溉輸出未就緒，須確認為關閉狀態")
                    self._claim_outputs(key, zones)
                    event = self._stop_events[key]
                    event.clear()
                    try:
                        # Do not leave boot-restorable intent between admission
                        # and the worker's verified pre-ON checkpoint.
                        await self.persist(idle_key=key)
                        if not event.is_set() and not self._recovery_ready(key, st):
                            await self.persist()
                            raise HomeAssistantError("灌溉輸出關閉未確認，請檢查設備後重試停止")
                        if not event.is_set():
                            self._check_bindings(zones)
                            if not self._outputs_report_off(zones):
                                raise HomeAssistantError("灌溉輸出未就緒，須確認為關閉狀態")
                    except _PersistenceError as err:
                        self._mark_store_fault(key, st, err)
                        raise
                    except (Exception, asyncio.CancelledError):
                        event.set()
                        raise
                    finally:
                        if event.is_set():
                            self._release_outputs(key, zones)
                    if event.is_set():
                        return
                    st.enabled = True
                    st.phase = IDLE
                    start()
                    return
            await asyncio.shield(stop)

    def _request_stop(self, key: str, st, zones: tuple[Zone, ...]) -> asyncio.Task:
        # Fence immediately, before waiting on storage, a lock, or an HA service.
        self._stop_events[key].set()
        st.enabled = False
        stop = self._stops.get(key)
        if stop is None or stop.done():
            # Capture before joining the worker or retry I/O. Only this Stop's
            # unresolved or in-flight closure can survive into its Store check.
            closure = {z.id: self._owned[z.id].union(self._closing.get(z.id, ())) for z in zones}
            stop = self.hass.async_create_task(self._drain_stop(key, st, zones, closure))
            self._stops[key] = stop
        return stop

    async def _drain_stop(self, key: str, st, zones: tuple[Zone, ...], closure: dict[str, set[str]]) -> None:
        async with self._control_lock:
            worker = self._linked_task if self.config.is_linked else self._zone_task.get(key)
        if worker is not None and not worker.done():
            # The worker owns the first cleanup attempt. Do not issue competing OFFs
            # or convert an unconfirmed closure into a successful Stop receipt.
            await asyncio.shield(worker)
            await self._finish_stop(zones, st, key, closure, retry=False)
        else:
            await self._finish_stop(zones, st, key, closure, retry=True)

    def _outputs_report_off(self, zones: tuple[Zone, ...]) -> bool:
        return all(self._reports(entity_id, "off") for entity_id in output_ids(zones))

    def _recovery_ready(self, key: str, st) -> bool:
        zones = self._recovery_checks.get(key)
        if zones is None or self._outputs_report_off(zones):
            return True
        self._boot_recovery.add(key)
        self._notify_fault(key, "boot_recovery", reason="輸出狀態未確認關閉，需要復原確認")
        self._stop_events[key].set()
        st.enabled = False
        st.phase = ERROR
        st.remaining = 0
        if self.config.is_linked:
            self.current_zone_id = zones[0].id if len(zones) == 1 else None
            if self.current_zone_id is not None:
                self._round_results[self.current_zone_id] = "failed"
        self._refresh(key)
        return False

    async def _finish_stop(self, zones: tuple[Zone, ...], st, key: str,
                           closure: dict[str, set[str]], *, retry: bool) -> None:
        if retry:
            for zone in zones:
                if self._owned[zone.id]:
                    await self._close_zone(zone)
        closed = not any(self._owned[z.id] for z in zones)
        recovering = key in self._boot_recovery or key in self._recovery_checks
        if recovering:
            # No live ownership survives reboot. Do not guess which relays to
            # command; require OFF feedback before acknowledging recovery.
            if key not in self._recovery_checks:
                self._recovery_checks[key] = (tuple(z for z in zones if z.id == self.current_zone_id)
                                              or zones) if self.config.is_linked else zones
            if not closed or not self._recovery_ready(key, st):
                raise HomeAssistantError("灌溉輸出關閉未確認，請檢查設備後重試停止")
        if not closed:
            st.phase = ERROR
            st.remaining = 0
            self._refresh(key)

        def revalidate_stop() -> None:
            nonlocal closed
            if not closed:
                return
            lost = set()
            for zone_id, targets in closure.items():
                for target in targets - lost:
                    if not self._reports(target, "off"):
                        self._owned[zone_id].add(target)
                        lost.add(target)
            if lost:
                closed = False
                self._touched.add(key)
                self._cycle_faults.add(key)
                st.phase = ERROR
                st.remaining = 0
                self._refresh(key)
            if recovering and not self._recovery_ready(key, st):
                closed = False

        def confirm_stop() -> None:
            self._persistence_unconfirmed.discard(key)
            # Keep any fault in the shared image before a sibling Store writer
            # takes its snapshot, and retain leases until the waiter rechecks.
            revalidate_stop()
            if closed:
                self._store_faults.discard(key)
                self._cycle_faults.discard(key)
                self._boot_recovery.discard(key)
                self._touched.discard(key)
                if self.fault_notifier is not None:
                    # Confirmed Stop ends the fault episode; a later fault may
                    # notify again.
                    self.fault_notifier.clear(key)
                st.phase = IDLE
                st.remaining = 0
                if self.config.is_linked:
                    self.current_zone_id = None
                    self._round_results.clear()
            self._refresh(key)

        try:
            writing_idle = closed
            await self.persist(idle_key=key if writing_idle else None, on_confirmed=confirm_stop)
            revalidate_stop()
            if writing_idle and not closed:
                # The verified idle image cannot auto-resume. Restore the fault
                # once, without interpreting later feedback as a new Stop.
                await self.persist()
        except _PersistenceError as err:
            # A failed write skips confirmation, but cannot erase this Stop's
            # closure obligations if feedback changed while Store was pending.
            revalidate_stop()
            self._mark_store_fault(key, st, err)
            raise
        if not closed:
            raise HomeAssistantError("灌溉輸出關閉未確認，請檢查設備後重試停止")
        self._release_outputs(key, zones)

    async def resume_after_restart(self) -> None:
        """Reconcile intent and feedback; boot never admits actuator commands."""
        async with self._control_lock:
            if self._retired:
                return
            await self.load_persisted()
            if self.config.is_linked:
                controls = [("__field__", self, self.config.zones)]
            else:
                controls = [(z.id, self.zone_states[z.id], (z,)) for z in self.config.zones]
            for key, st, zones in controls:
                armed = st.enabled
                st.enabled = False
                suspect = tuple(z for z in zones if any(
                    entity_id and self._reports(entity_id, "on") for entity_id in (z.valve, z.motor)
                ))
                legacy_suspect = armed or st.phase not in _QUIESCENT_PHASES or key in self._touched
                if not (legacy_suspect or suspect):
                    # Missing startup dependencies don't prevent loading an idle
                    # entry. Explicit Start checks live feedback before admission.
                    st.phase = IDLE
                    st.remaining = 0
                    self._refresh(key)
                    continue
                self._boot_recovery.add(key)
                self._notify_fault(key, "boot_recovery",
                                   reason="重新啟動時發現輸出狀態可疑，需要復原確認")
                scope = ()
                if legacy_suspect:
                    scope = (tuple(z for z in zones if self.config.is_linked and z.id == self.current_zone_id)
                             or zones)
                self._recovery_checks[key] = tuple(z for z in zones if z in suspect or z in scope)
                st.phase = ERROR
                st.remaining = 0
                if self.config.is_linked and self.current_zone_id is not None:
                    self._round_results[self.current_zone_id] = "failed"
                self._refresh(key)
                # Preserve the Store untouched: a legacy image is not authority
                # to turn a possibly foreign output OFF or clear its breadcrumb.

    async def shutdown(self) -> None:
        self._retired = True
        if self.config.is_linked:
            await asyncio.shield(self._request_stop("__field__", self, self.config.zones))
            return
        stops = [self._request_stop(z.id, self.zone_states[z.id], (z,)) for z in self.config.zones]
        results = await asyncio.gather(*(asyncio.shield(stop) for stop in stops), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def _dispose_store(self) -> None:
        await self.store.async_save({})
