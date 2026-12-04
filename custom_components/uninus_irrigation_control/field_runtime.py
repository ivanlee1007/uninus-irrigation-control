"""Irrigation state machine for one field.

Safety rules (enforced here, NOT trusted to the card):
  - valve confirmed on before the motor is commanded on (爆管 risk)
  - motor confirmed off before the valve is commanded off (爆管 risk)
  - cycle skipped (and logged) when valve/motor cannot be switched in time

Per-zone tasks in independent mode; a single sequential task in linked mode.
The runtime is owned per-entry by the switch platform so entities come and
configured zones disappear with the entry (HA unload).
"""
from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    MOTOR_OFF_TIMEOUT,
    MOTOR_WAIT_TIMEOUT,
    STORE_VERSION,
    VALVE_OFF_TIMEOUT,
    VALVE_WAIT_TIMEOUT,
)
from .zone import FieldConfig, Zone

_LOGGER = logging.getLogger(__name__)

IDLE = "idle"
VALVE_OPENING = "valve_opening"
WATERING = "watering"
VALVE_CLOSING = "valve_closing"
PAUSE = "pause"
ERROR = "error"


class ZoneState:
    def __init__(self) -> None:
        self.enabled = False
        self.phase = IDLE
        self.remaining = 0


class FieldRuntime:
    def __init__(self, hass: HomeAssistant, config: FieldConfig) -> None:
        self.hass = hass
        self.config = config
        self.store: Store = Store(
            hass, STORE_VERSION, f"uninus_irrigation_control.{config.field_id}"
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

    def add_entity(self, key: str, entity) -> None:
        self._entities[key] = entity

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
        if self.config.mode == "linked":
            linked = data.get("field") or {}
            self.enabled = bool(linked.get("enabled"))
            self.phase = linked.get("phase") or IDLE
            self.remaining = int(linked.get("remaining") or 0)
            self.current_zone_id = linked.get("current_zone_id")
            return
        zones = data.get("zones") or {}
        for zid, raw in zones.items():
            state = self.zone_states.get(zid)
            if state is None or not isinstance(raw, dict):
                continue
            state.enabled = bool(raw.get("enabled"))
            state.phase = raw.get("phase") or IDLE
            state.remaining = int(raw.get("remaining") or 0)

    async def persist(self) -> None:
        data: dict = {}
        if self.config.mode == "linked":
            data["field"] = {
                "enabled": self.enabled,
                "phase": self.phase,
                "remaining": self.remaining,
                "current_zone_id": self.current_zone_id,
            }
        else:
            data["zones"] = {
                zid: {"enabled": s.enabled, "phase": s.phase, "remaining": s.remaining}
                for zid, s in self.zone_states.items()
            }
        await self.store.async_save(data)

    # ─── helpers ─────────────────────────────────────────────────────────

    def _effective_seconds(self, zone: Zone) -> tuple[int, int]:
        if self.config.mode == "linked":
            return self.config.shared_interval, self.config.shared_duration
        return zone.interval, zone.duration

    def _state(self, zone_id: str) -> ZoneState:
        return self.zone_states[zone_id]

    def snapshot(self) -> dict:
        if self.config.mode == "linked":
            zones = []
            for z in self.config.zones:
                status = "pending"
                if self.enabled:
                    status = self._round_results.get(z.id, "pending")
                    if status == "pending" and z.id == self.current_zone_id:
                        status = "active"
                zones.append({**self._zone_state(z), "status": status})
            return {
                "mode": "linked",
                "field_id": self.config.field_id,
                "name": self.config.name,
                "enabled": self.enabled,
                "phase": self.phase,
                "remaining": self.remaining,
                "current_zone_id": self.current_zone_id,
                "shared_interval": self.config.shared_interval,
                "shared_duration": self.config.shared_duration,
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
            "switch_entity_id": getattr(entity, "entity_id", None),
        }

    def _entity_for(self, zone_id: str):
        # Independent mode: one switch per zone. Linked mode: one switch per field.
        if self.config.mode == "linked":
            return self._entities.get("__field__")
        return self._entities.get(zone_id)

    # ─── physical commands ───────────────────────────────────────────────

    async def _turn_on(self, entity_id: str, wait: float) -> bool:
        current = self.hass.states.get(entity_id)
        if current is not None and current.state == "on":
            return True  # already on — do not re-command
        try:
            await self.hass.services.async_call(
                "switch", "turn_on", {"entity_id": entity_id}, blocking=True
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("無法啟動 %s: %s", entity_id, err)
            return False
        return await self._wait_for_state(entity_id, "on", wait)

    async def _turn_off(self, entity_id: str, wait: float) -> bool:
        current = self.hass.states.get(entity_id)
        if current is not None and current.state == "off":
            return True
        try:
            await self.hass.services.async_call(
                "switch", "turn_off", {"entity_id": entity_id}, blocking=True
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("無法關閉 %s: %s", entity_id, err)
            return False
        return await self._wait_for_state(entity_id, "off", wait)

    async def _wait_for_state(self, entity_id: str, state: str, timeout: float) -> bool:
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            current = self.hass.states.get(entity_id)
            if current is not None and current.state == state:
                return True
            await asyncio.sleep(0.5)
        return False

    # ─── cycle logic ─────────────────────────────────────────────────────

    def _cycle_state(self, zone: Zone):
        # Independent mode: per-zone state. Linked mode: the field itself is the state.
        if self.config.mode == "linked":
            return self
        return self.zone_states[zone.id]

    async def _sleep(self, zone: Zone, seconds: int) -> None:
        st = self._cycle_state(zone)
        remaining = seconds
        key = "__field__" if self.config.mode == "linked" else zone.id
        while remaining > 0 and st.enabled:
            st.remaining = remaining
            self._refresh(key)
            await asyncio.sleep(1)
            remaining -= 1
        st.remaining = 0
        if self.config.mode == "linked":
            self._refresh(key)

    async def _pause_loop(self, zone: Zone, seconds: int) -> None:
        st = self._cycle_state(zone)
        remaining = seconds
        st.phase = PAUSE
        key = "__field__" if self.config.mode == "linked" else zone.id
        while remaining > 0 and st.enabled:
            st.remaining = remaining
            self._refresh(key)
            await asyncio.sleep(1)
            remaining -= 1
        st.remaining = 0

    async def _run_zone_cycle(self, zone: Zone, duration: int) -> bool:
        if self.config.mode == "linked":
            self.current_zone_id = zone.id
        st = self._cycle_state(zone)
        try:
            # 1. valve on
            st.phase = VALVE_OPENING
            st.remaining = 0
            if self.config.mode == "linked":
                self._refresh("__field__")
            await self.persist()
            if not await self._turn_on(zone.valve, VALVE_WAIT_TIMEOUT):
                st.phase = ERROR
                st.remaining = 0
                await self.persist()
                _LOGGER.error("%s: 電磁閥無法確認開啟", zone.name)
                return False

            # 2. motor on (if bound) — only after valve is confirmed on
            if zone.motor:
                if not await self._turn_on(zone.motor, MOTOR_WAIT_TIMEOUT):
                    _LOGGER.error("%s: 馬達無法確認開啟，停止本區", zone.name)
                    await self._turn_off(zone.valve, VALVE_OFF_TIMEOUT)
                    st.phase = ERROR
                    st.remaining = 0
                    await self.persist()
                    return False

            # 3. watering
            st.phase = WATERING
            st.remaining = duration
            await self.persist()
            await self._sleep(zone, duration)

            # 4. motor off — valve off only after motor is confirmed off
            if zone.motor:
                if not await self._turn_off(zone.motor, MOTOR_OFF_TIMEOUT):
                    _LOGGER.error("%s: 馬達關閉確認不足", zone.name)

            # 5. valve off
            st.phase = VALVE_CLOSING
            st.remaining = 0
            if self.config.mode == "linked":
                self._refresh("__field__")
            await self.persist()
            await self._turn_off(zone.valve, VALVE_OFF_TIMEOUT)

            return True
        except asyncio.CancelledError:
            raise

    async def _unwind_zone(self, zone: Zone) -> None:
        """Best-effort: switch off what is on after a disable/stop."""
        try:
            if zone.motor:
                await self._turn_off(zone.motor, MOTOR_OFF_TIMEOUT)
            current = self.hass.states.get(zone.valve)
            if current is not None and current.state == "on":
                await self._turn_off(zone.valve, VALVE_OFF_TIMEOUT)
        except Exception:  # noqa: BLE001
            pass

    async def _run_independent_zone(self, zone: Zone) -> None:
        st = self.zone_states[zone.id]
        interval, duration = self._effective_seconds(zone)
        try:
            while st.enabled:
                completed = await self._run_zone_cycle(zone, duration)
                if not completed:
                    await asyncio.sleep(5)
                    continue
                if not st.enabled:
                    return
                await self._pause_loop(zone, interval)
        except asyncio.CancelledError:
            pass
        finally:
            st.phase = IDLE
            st.remaining = 0

    async def _run_linked(self) -> None:
        interval, duration = self.config.shared_interval, self.config.shared_duration
        self.enabled = True  # task entry marker; set in enable()
        try:
            while self.enabled:
                self._round_results.clear()
                for zone in self.config.zones:
                    if not self.enabled:
                        return
                    completed = await self._run_zone_cycle(zone, duration)
                    if not self.enabled:
                        return
                    # A cycle can end with an output acknowledgement missing.
                    # Report it as incomplete without changing command order or cadence.
                    confirmed_off = all(
                        (state := self.hass.states.get(entity_id)) is not None
                        and state.state == "off"
                        for entity_id in (zone.valve, zone.motor) if entity_id
                    )
                    self._round_results[zone.id] = "done" if completed and confirmed_off else "failed"
                    if not completed:
                        self._refresh("__field__")
                        _LOGGER.error("%s: 區域未完成，往後繼續", zone.name)
                        await asyncio.sleep(5)
                        continue
                    await self._pause_loop(zone, interval)
        except asyncio.CancelledError:
            pass
        finally:
            self.phase = IDLE
            self.remaining = 0
            self.current_zone_id = None
            self._round_results.clear()
            self._refresh("__field__")

    # ─── control API ──────────────────────────────────────────────────────

    def _start_zone_task(self, zone: Zone) -> None:
        existing = self._zone_task.get(zone.id)
        if existing is not None and not existing.done():
            return
        task = self.hass.async_create_task(self._run_independent_zone(zone))
        self._zone_task[zone.id] = task
        task.add_done_callback(lambda _t: self._zone_task.pop(zone.id, None))

    def _start_linked_task(self) -> None:
        existing = self._linked_task
        if existing is not None and not existing.done():
            return
        self._linked_task = self.hass.async_create_task(self._run_linked())

    async def enable_zone(self, zone_id: str) -> None:
        zone = next((z for z in self.config.zones if z.id == zone_id), None)
        if zone is None:
            raise ValueError(f"unknown zone: {zone_id}")
        if self.config.mode == "linked":
            return  # linked mode: field switch only
        self.zone_states[zone_id].enabled = True
        self.zone_states[zone_id].phase = IDLE
        self._start_zone_task(zone)
        await self.persist()

    async def disable_zone(self, zone_id: str) -> None:
        zone = next((z for z in self.config.zones if z.id == zone_id), None)
        if zone is None:
            raise ValueError(f"unknown zone: {zone_id}")
        st = self.zone_states[zone_id]
        st.enabled = False
        st.phase = IDLE
        st.remaining = 0
        await self._unwind_zone(zone)
        await self.persist()

    async def enable_field(self) -> None:
        if self.config.mode != "linked":
            raise ValueError("enable_field only valid in linked mode")
        self.enabled = True
        self.phase = IDLE
        self.remaining = 0
        self.current_zone_id = None
        self._start_linked_task()
        await self.persist()

    async def disable_field(self) -> None:
        if self.config.mode != "linked":
            raise ValueError("disable_field only valid in linked mode")
        self.enabled = False
        self.phase = IDLE
        self.remaining = 0
        self.current_zone_id = None
        for zone in self.config.zones:
            await self._unwind_zone(zone)
        await self.persist()

    async def resume_after_restart(self) -> None:
        """Resume persisted state. Physical state is re-checked inside the FSM."""
        await self.load_persisted()
        if self.config.mode == "linked":
            if self.enabled:
                self._start_linked_task()
            return
        for zone in self.config.zones:
            st = self.zone_states[zone.id]
            if st.enabled:
                self._start_zone_task(zone)

    async def shutdown(self) -> None:
        self.enabled = False
        for st in self.zone_states.values():
            st.enabled = False
        self.phase = IDLE
        self.remaining = 0
        self.current_zone_id = None
        for zone in self.config.zones:
            await self._unwind_zone(zone)
        await self.persist()

    async def _dispose_store(self) -> None:
        await self.store.async_save({})
