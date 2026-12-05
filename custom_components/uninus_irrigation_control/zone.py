"""Zone and field definitions for the UNiNUS Irrigation Control integration."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

LINKED_MODES = ("linked", "linked_independent")
VALID_MODES = ("independent",) + LINKED_MODES
MAX_SECONDS = 2**31 - 1

_ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


class ZoneDefinitionError(ValueError):
    """Raised when a zone definition is invalid."""


@dataclass(frozen=True)
class Zone:
    """One irrigation zone (a single sprinkler head group)."""

    id: str
    name: str
    valve: str
    motor: str | None
    interval: int  # seconds between cycles (independent mode)
    duration: int  # seconds of watering per cycle (independent mode)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "valve": self.valve,
            "motor": self.motor,
            "interval": self.interval,
            "duration": self.duration,
        }


@dataclass(frozen=True)
class FieldConfig:
    """One field (場域): name, mode, ordered zones, shared timing (linked mode)."""

    field_id: str
    name: str
    mode: str  # "independent" | "linked" | "linked_independent"
    zones: tuple[Zone, ...]
    shared_interval: int
    shared_duration: int

    @property
    def is_linked(self) -> bool:
        """Linked modes share the sequential round logic (one switch per field)."""
        return self.mode in LINKED_MODES

    def as_dict(self) -> dict[str, Any]:
        return {
            "field_id": self.field_id,
            "name": self.name,
            "mode": self.mode,
            "zones": [z.as_dict() for z in self.zones],
            "shared_interval": self.shared_interval,
            "shared_duration": self.shared_duration,
        }


def _require_entity_id(value: Any, label: str) -> str:
    entity_id = str(value or "").strip()
    if not entity_id:
        raise ZoneDefinitionError(f"{label} 未設定實體")
    if not _ENTITY_ID_RE.match(entity_id):
        raise ZoneDefinitionError(f"{label} 格式錯誤 ({entity_id!r})")
    if not entity_id.startswith("switch."):
        raise ZoneDefinitionError(f"{label} 必須是 switch 實體 ({entity_id!r})")
    return entity_id


def _require_non_negative_int(value: Any, label: str) -> int:
    if type(value) is int:
        number = value
    elif type(value) is float and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
        number = int(value)
    else:
        raise ZoneDefinitionError(f"{label} 必須是整數")
    if number < 0:
        raise ZoneDefinitionError(f"{label} 不能是負數")
    return number


def validate_timing(config: FieldConfig, zones: tuple[Zone, ...]) -> None:
    """Zero interval deliberately means no delay after confirmed closure."""
    values = [config.shared_interval, config.shared_duration]
    for zone in zones:
        values.extend((zone.interval, zone.duration))
    if any(type(value) is not int or not 0 <= value <= MAX_SECONDS for value in values):
        raise ZoneDefinitionError(f"計時必須介於 0 與 {MAX_SECONDS} 秒之間")
    if any((config.shared_duration if config.mode == "linked" else zone.duration) < 1 for zone in zones):
        raise ZoneDefinitionError("運作區域的灌溉時間至少為 1 秒")


def _parse_zone(raw: Any, index: int) -> Zone:
    if not isinstance(raw, dict):
        raise ZoneDefinitionError(f"第 {index + 1} 區：設定格式錯誤")

    zone_id = str(raw.get("id") or "").strip()
    if not zone_id:
        raise ZoneDefinitionError(f"第 {index + 1} 區：缺少 id")

    name = str(raw.get("name") or "").strip()
    if not name:
        raise ZoneDefinitionError(f"第 {index + 1} 區：缺少名稱")

    valve = _require_entity_id(raw.get("valve"), f"第 {index + 1} 區電磁閥")

    motor_raw = raw.get("motor")
    motor = _require_entity_id(motor_raw, f"第 {index + 1} 區馬達") if motor_raw else None

    interval = _require_non_negative_int(raw.get("interval"), f"第 {index + 1} 區間隔時間")
    duration = _require_non_negative_int(raw.get("duration"), f"第 {index + 1} 區持續時間")

    return Zone(
        id=zone_id,
        name=name,
        valve=valve,
        motor=motor,
        interval=interval,
        duration=duration,
    )


def validate_roles(config: FieldConfig, *, previous: FieldConfig | None = None,
                   replaced_outputs: frozenset[str] = frozenset()) -> None:
    valves: set[str] = set()
    motors: dict[str, set[str]] = {}
    for zone in config.zones:
        if zone.valve in valves:
            raise ZoneDefinitionError("電磁閥不可重複綁定")
        valves.add(zone.valve)
        if zone.motor:
            motors.setdefault(zone.motor, set()).add(zone.id)
    if valves & motors.keys():
        raise ZoneDefinitionError("同一輸出不可同時綁定為電磁閥與馬達")
    if not config.is_linked:
        for motor, members in motors.items():
            if len(members) < 2:
                continue
            if (motor in replaced_outputs or previous is None or previous.is_linked or not members <= {
                    zone.id for zone in previous.zones if zone.motor == motor}):
                raise ZoneDefinitionError("獨立區域不可新設或擴大共用馬達")


def output_ids(zones: tuple[Zone, ...]) -> set[str]:
    return {entity_id for zone in zones for entity_id in (zone.valve, zone.motor) if entity_id}

def parse_field_config(raw: Any, *, legacy: bool = False) -> FieldConfig:
    """Parse and validate the card config payload (the source of truth)."""
    if not isinstance(raw, dict):
        raise ZoneDefinitionError("設定必須是物件")

    field_id = str(raw.get("field_id") or "").strip()
    if not field_id:
        raise ZoneDefinitionError("缺少 field_id")

    name = str(raw.get("name") or "").strip()
    if not name:
        raise ZoneDefinitionError("缺少場域名稱")

    mode = str(raw.get("mode") or "independent").strip()
    if mode not in VALID_MODES:
        raise ZoneDefinitionError(f"模式錯誤：{mode!r}")

    zones_raw = raw.get("zones") or []
    if not isinstance(zones_raw, list):
        raise ZoneDefinitionError("區域設定必須是列表")

    zones = tuple(_parse_zone(z, i) for i, z in enumerate(zones_raw))

    # Stable IDs must not collide.
    ids = [z.id for z in zones]
    if len(set(ids)) != len(ids):
        raise ZoneDefinitionError("區域 id 重複")

    # Shared timing is only meaningful in linked mode; other modes ignore it.
    if mode == "linked":
        shared_interval = _require_non_negative_int(raw.get("shared_interval"), "共用間隔時間")
        shared_duration = _require_non_negative_int(raw.get("shared_duration"), "共用持續時間")
    else:
        interval = raw.get("shared_interval")
        duration = raw.get("shared_duration")
        shared_interval = _require_non_negative_int(0 if interval is None else interval, "共用間隔時間")
        shared_duration = _require_non_negative_int(0 if duration is None else duration, "共用持續時間")

    config = FieldConfig(
        field_id=field_id,
        name=name,
        mode=mode,
        zones=zones,
        shared_interval=shared_interval,
        shared_duration=shared_duration,
    )
    if not legacy:
        validate_timing(config, config.zones)
        validate_roles(config)
    return config
