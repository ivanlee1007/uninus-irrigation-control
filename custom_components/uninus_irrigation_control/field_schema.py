"""Shared field schema — single source of truth for irrigation config fields.

Both configuration surfaces consume this one definition so they cannot drift:

* The native HA config flow (``config_flow.py``) builds its form schemas from
  :func:`field_form_schema` / :func:`zone_form_schema`.
* The Lovelace card editor fetches :func:`schema_payload` over WebSocket and
  renders the same fields.

Authoritative validation stays in :func:`zone.parse_field_config` (used by the
``sync_field`` service and the config flow). The payload below carries the
structural metadata (types, required flags, bounds, options) that both surfaces
need to render inputs and do optimistic client-side checks.
"""
from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .zone import MAX_SECONDS, VALID_MODES

# Field types: "text" | "select" | "number" | "entity".
# `translation_key` feeds the native selector option labels; `label` is the
# human-readable name surfaced to the card over WebSocket.

MODE_OPTION_LABELS = {
    "independent": "獨立模式",
    "linked": "連動模式",
    "linked_independent": "連動-獨立計時",
}

FIELD_FIELDS: tuple[dict[str, Any], ...] = (
    {"key": "name", "type": "text", "required": True,
     "translation_key": "name", "label": "場域名稱"},
    {"key": "mode", "type": "select", "required": True,
     "translation_key": "mode", "label": "模式",
     "options": list(VALID_MODES), "option_labels": dict(MODE_OPTION_LABELS)},
    {"key": "shared_interval", "type": "number", "required": True,
     "translation_key": "shared_interval", "label": "共用間隔（秒）",
     "unit": "s", "min": 0, "max": MAX_SECONDS},
    {"key": "shared_duration", "type": "number", "required": True,
     "translation_key": "shared_duration", "label": "共用持續（秒）",
     "unit": "s", "min": 0, "max": MAX_SECONDS},
)

ZONE_FIELDS: tuple[dict[str, Any], ...] = (
    {"key": "name", "type": "text", "required": True,
     "translation_key": "name", "label": "區域名稱"},
    {"key": "valve", "type": "entity", "required": True,
     "translation_key": "valve", "label": "電磁閥開關", "domain": "switch"},
    {"key": "motor", "type": "entity", "required": False,
     "translation_key": "motor", "label": "馬達開關（選填）", "domain": "switch"},
    {"key": "interval", "type": "number", "required": True,
     "translation_key": "interval", "label": "間隔（秒）",
     "unit": "s", "min": 0, "max": MAX_SECONDS},
    {"key": "duration", "type": "number", "required": True,
     "translation_key": "duration", "label": "持續（秒）",
     "unit": "s", "min": 0, "max": MAX_SECONDS},
)


def _selector(spec: dict[str, Any]):
    """Map a field spec to the HA form control used by the native flow."""
    kind = spec["type"]
    if kind == "select":
        return SelectSelector(SelectSelectorConfig(
            options=spec["options"], mode=SelectSelectorMode.DROPDOWN,
            translation_key=spec.get("translation_key"),
        ))
    if kind == "number":
        config: dict[str, Any] = {
            "min": spec.get("min", 0), "step": 1, "mode": NumberSelectorMode.BOX,
        }
        if spec.get("max") is not None:
            config["max"] = spec["max"]
        if spec.get("unit"):
            config["unit_of_measurement"] = spec["unit"]
        return NumberSelector(NumberSelectorConfig(**config))
    if kind == "entity":
        return EntitySelector(EntitySelectorConfig(
            domain=spec.get("domain", "switch"), multiple=False,
        ))
    return str  # text


def build_schema(fields: tuple[dict[str, Any], ...]) -> vol.Schema:
    """Build a voluptuous form schema from a tuple of field specs."""
    schema: dict[Any, Any] = {}
    for spec in fields:
        marker = vol.Required(spec["key"]) if spec.get("required") else vol.Optional(spec["key"])
        schema[marker] = _selector(spec)
    return vol.Schema(schema)


def field_form_schema() -> vol.Schema:
    """Schema for the field-level reconfigure step (name/mode/shared timing)."""
    return build_schema(FIELD_FIELDS)


def zone_form_schema() -> vol.Schema:
    """Schema for the base zone fields; callers add position/replacement/keep."""
    return build_schema(ZONE_FIELDS)


def schema_payload() -> dict[str, Any]:
    """JSON-serializable field architecture for the card editor over WebSocket."""
    return {
        "fields": [dict(spec) for spec in FIELD_FIELDS],
        "zone_fields": [dict(spec) for spec in ZONE_FIELDS],
        "mode_option_labels": dict(MODE_OPTION_LABELS),
    }
