"""Switch platform for the UNiNUS Irrigation Control integration.

One switch per zone (independent mode) or one switch per field (linked mode).
External HA automations toggle these switches; the integration drives the
state machine behind them.
"""
from __future__ import annotations

from collections.abc import Callable

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback, async_get_current_platform

from . import IrrigationEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: IrrigationEntry, _async_add_entities: AddEntitiesCallback
) -> None:
    runtime = entry.runtime_data
    config = runtime.config

    entities: list[IrrigationBaseSwitch] = []
    if config.is_linked:
        entities.append(IrrigationFieldSwitch(runtime))
    else:
        for zone in config.zones:
            entities.append(ZoneSwitch(runtime, zone.id))

    platform = async_get_current_platform()
    if platform.config_entry is not entry:
        raise HomeAssistantError("Irrigation switch platform has the wrong config entry")
    await platform.async_add_entities(entities)
    # Core catches individual add errors even in this awaited call. An empty
    # draft can have no switches, but a registry ID alone is not attachment.
    registry = er.async_get(hass)
    disabled = set()
    for entity in entities:
        if entity.entity_id is not None and platform.entities.get(entity.entity_id) is entity:
            runtime.add_entity(entity._entity_key(), entity)
            continue
        row = registry.async_get(entity.entity_id) if entity.entity_id is not None else None
        if (row is not None and row is entity.registry_entry and row.disabled
                and row.config_entry_id == entry.entry_id and row.platform == entry.domain
                and row.domain == platform.domain and row.unique_id == entity.unique_id):
            disabled.add(entity._entity_key())
            continue
        raise HomeAssistantError("Irrigation switch did not attach to its platform")
    runtime.disabled_switch_keys = frozenset(disabled)
    runtime.switch_forwarded = True


class IrrigationBaseSwitch(SwitchEntity):
    """Shared plumbing: reports runtime state and forwards commands."""

    _attr_has_entity_name = False

    def __init__(self, runtime) -> None:
        self._runtime = runtime
        self._attachment = 0

    async def async_added_to_hass(self) -> None:
        # Initial attachment is verified after the awaited bulk setup. Core
        # also uses this hook when re-adding the same entity after an ID rename.
        if self._runtime.ready:
            self._runtime.add_entity(self._entity_key(), self)

    async def async_will_remove_from_hass(self) -> None:
        self._attachment += 1
        self._runtime.remove_entity(
            self._entity_key(), self, checkpoint_loaded=self._runtime.checkpoint_loaded,
        )

    def _entity_key(self) -> str:
        raise NotImplementedError

    def _is_attached(self) -> bool:
        return self._runtime._entities.get(self._entity_key()) is self

    def _start_authority(self) -> Callable[[], bool]:
        if not self._runtime.ready or not self._is_attached():
            raise HomeAssistantError("Irrigation switch is not ready")
        attachment = self._attachment
        return lambda: self._attachment == attachment and self._is_attached()

    def _check_stop_ready(self) -> None:
        if self._runtime.replacement_staged:
            raise HomeAssistantError("Replacement saved; restart Home Assistant before using irrigation controls")
        if self._runtime.replacement_write_fenced:
            raise HomeAssistantError("Replacement write is not confirmed; irrigation controls are fenced")
        if self._runtime.recovery_quarantined:
            raise HomeAssistantError("Replacement incomplete; continue physical isolation in Reconfigure")
        if not self._runtime.checkpoint_loaded:
            # Even an early Stop must not overwrite the unread checkpoint.
            raise HomeAssistantError("Irrigation checkpoint is not loaded")
        if not self._is_attached():
            raise HomeAssistantError("Irrigation switch is no longer attached")


class ZoneSwitch(IrrigationBaseSwitch):
    def __init__(self, runtime, zone_id: str) -> None:
        super().__init__(runtime)
        self._zone_id = zone_id
        zone = next(z for z in runtime.config.zones if z.id == zone_id)
        self._attr_name = zone.name
        self._attr_unique_id = f"{runtime.config.field_id}:{zone_id}"

    def _entity_key(self) -> str:
        return self._zone_id

    @property
    def is_on(self) -> bool:
        st = self._runtime.zone_states.get(self._zone_id)
        return bool(st and st.enabled)

    @property
    def extra_state_attributes(self) -> dict:
        return _public_status(self._runtime.zone_snapshot(self._zone_id))

    async def async_turn_on(self, **kwargs) -> None:
        await self._runtime.enable_zone(self._zone_id, authorized=self._start_authority())
        if self._is_attached():
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        self._check_stop_ready()
        await self._runtime.disable_zone(self._zone_id)
        if self._is_attached():
            self.async_write_ha_state()


class IrrigationFieldSwitch(IrrigationBaseSwitch):
    """One switch per field in linked mode."""

    def __init__(self, runtime) -> None:
        super().__init__(runtime)
        self._attr_name = runtime.config.name
        self._attr_unique_id = f"{runtime.config.field_id}:field"

    def _entity_key(self) -> str:
        return "__field__"

    @property
    def is_on(self) -> bool:
        return self._runtime.enabled

    @property
    def extra_state_attributes(self) -> dict:
        return _public_status(self._runtime.snapshot())

    async def async_turn_on(self, **kwargs) -> None:
        await self._runtime.enable_field(authorized=self._start_authority())
        if self._is_attached():
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        self._check_stop_ready()
        await self._runtime.disable_field()
        if self._is_attached():
            self.async_write_ha_state()

def _public_status(snapshot: dict) -> dict:
    """Native entity readers do not inherit access to upstream equipment."""
    keys = ("enabled", "phase", "remaining", "closure_unconfirmed", "persistence_unconfirmed")
    return {key: snapshot[key] for key in keys if key in snapshot}
