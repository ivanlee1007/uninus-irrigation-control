"""Switch platform for the UNiNUS Irrigation Control integration.

One switch per zone (independent mode) or one switch per field (linked mode).
External HA automations toggle these switches; the integration drives the
state machine behind them.
"""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .zone import FieldConfig, parse_field_config


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    config = parse_field_config(dict(entry.data))
    runtimes = hass.data.setdefault(DOMAIN, {}).setdefault("runtimes", {})
    runtime = runtimes.get(config.field_id)
    if runtime is None:
        # Runtime missing — register it (should not happen after _setup).
        from .field_runtime import FieldRuntime
        runtime = FieldRuntime(hass, config)
        runtimes[config.field_id] = runtime

    entities: list[SwitchEntity] = []
    if config.mode == "linked":
        entities.append(IrrigationFieldSwitch(runtime))
    else:
        for zone in config.zones:
            entities.append(ZoneSwitch(runtime, zone.id))
    async_add_entities(entities)

    # After entities are added, let the runtime know to refresh when state changes.
    for entity in entities:
        if hasattr(entity, "_register_runtime_entity"):
            entity._register_runtime_entity(runtime)


class IrrigationBaseSwitch(SwitchEntity):
    """Shared plumbing: reports runtime state and forwards commands."""

    _attr_has_entity_name = False

    def __init__(self, runtime) -> None:
        self._runtime = runtime

    def _register_runtime_entity(self, runtime) -> None:
        runtime.add_entity(self._entity_key(), self)

    def _entity_key(self) -> str:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        return self._runtime is not None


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
        return self._runtime.zone_snapshot(self._zone_id)

    async def async_turn_on(self, **kwargs) -> None:
        await self._runtime.enable_zone(self._zone_id)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self._runtime.disable_zone(self._zone_id)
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
        return self._runtime.snapshot()

    async def async_turn_on(self, **kwargs) -> None:
        await self._runtime.enable_field()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self._runtime.disable_field()
        self.async_write_ha_state()
