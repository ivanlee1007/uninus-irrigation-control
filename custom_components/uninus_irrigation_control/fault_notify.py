"""Best-effort fault notification for one field entry.

Two channels, both driven by the same structured fault payload:

* the ``uninus_irrigation_control_fault`` event (always fired, zero setup),
  so automations can react with a plain event trigger;
* an optional direct service call configured in the entry options flow
  (``fault_notify_enabled`` / ``fault_notify_service`` /
  ``fault_notify_template``), delivered fire-and-forget with a rendered
  ``message``.

Safety contract: notification must never affect irrigation safety. Every
path catches and logs; delivery runs in a background task so the safe
closure sequence is never delayed. The same (control key, fault type) pair
notifies once until a confirmed Stop clears it, and this integration's own
services are rejected so a notification can never command irrigation back
on around the fail-safe latch.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .const import (
    DEFAULT_FAULT_TEMPLATE,
    DOMAIN,
    EVENT_FAULT,
    FAULT_NOTIFY_ENABLED,
    FAULT_NOTIFY_SERVICE,
    FAULT_NOTIFY_TEMPLATE,
)

_LOGGER = logging.getLogger(__name__)

TEST_FAULT_TYPE = "test"


def validate_notify_service(service: str | None) -> str | None:
    """Return an error reason when the service must not be used for delivery.

    This integration's own services are rejected: a notification that could
    command irrigation would bypass the fail-safe latch (fault -> auto-restart).
    The runtime guard in :meth:`FaultNotifier._deliver` is the backstop; the
    options flow uses this to reject the choice at save time.
    """
    if service and str(service).startswith(f"{DOMAIN}."):
        return "own_domain_service"
    return None


def _summary(field_name: str, zone_name: str | None, reason: str, entities: list[str]) -> str:
    """Pre-formatted fallback summary used when no template is available."""
    where = f"{field_name} / {zone_name}" if zone_name else field_name
    targets = "、".join(entities) if entities else "未指明輸出"
    return f"灌溉故障：{where} — {reason}（{targets}）"


class FaultNotifier:
    """Per-entry fault notification pipeline. Constructed by EntryRuntime."""

    def __init__(self, hass: HomeAssistant, entry_id: str, config: Any) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._config = config
        self._notified: set[tuple[str, str]] = set()

    # ─── public API ──────────────────────────────────────────────────────

    def schedule(self, key: str, fault_type: str, *, zone: Any = None,
                 entities: list[str] | tuple[str, ...] = (), reason: str = "") -> None:
        """Notify once per (control key, fault type). Synchronous, never raises."""
        try:
            dedup = (key, fault_type)
            if dedup in self._notified:
                return
            self._notified.add(dedup)
            payload = self._build_payload(key, fault_type, zone=zone,
                                          entities=list(entities), reason=reason)
            self._fire_event(payload)
            options = self._options()
            if options.get(FAULT_NOTIFY_ENABLED) and options.get(FAULT_NOTIFY_SERVICE):
                template = options.get(FAULT_NOTIFY_TEMPLATE) or DEFAULT_FAULT_TEMPLATE
                self._hass.async_create_background_task(
                    self._deliver(service=str(options[FAULT_NOTIFY_SERVICE]),
                                  template=str(template), payload=payload),
                    f"irrigation fault notification ({fault_type})",
                )
        except Exception:  # noqa: BLE001 - notification must never break safety
            _LOGGER.exception("故障通知處理失敗（不影響灌溉安全）")

    def clear(self, key: str | None = None) -> None:
        """Forget dedup state so the next fault episode can notify again."""
        if key is None:
            self._notified.clear()
        else:
            self._notified = {item for item in self._notified if item[0] != key}

    def send_test(self) -> None:
        """Send one sample notification through the same pipeline."""
        options = self._options()
        if not options.get(FAULT_NOTIFY_ENABLED):
            raise ServiceValidationError("故障通知未啟用；請先在條目選項中啟用")
        entities = [e for z in getattr(self._config, "zones", ())
                    for e in (z.valve, z.motor) if e]
        payload = self._build_payload("__test__", TEST_FAULT_TYPE, zone=None,
                                      entities=entities, reason="測試通知（設定驗證）")
        self._fire_event(payload)
        if options.get(FAULT_NOTIFY_SERVICE):
            template = options.get(FAULT_NOTIFY_TEMPLATE) or DEFAULT_FAULT_TEMPLATE
            self._hass.async_create_background_task(
                self._deliver(service=str(options[FAULT_NOTIFY_SERVICE]),
                              template=str(template), payload=payload),
                "irrigation fault test notification",
            )

    # ─── internals ───────────────────────────────────────────────────────

    def _options(self) -> dict:
        try:
            entry = self._hass.config_entries.async_get_entry(self._entry_id)
        except Exception:  # noqa: BLE001
            entry = None
        options = getattr(entry, "options", None)
        # Core stores entry options as MappingProxyType after updates; a plain
        # dict check would silently disable every configured notification.
        return dict(options) if isinstance(options, Mapping) else {}

    def _build_payload(self, key: str, fault_type: str, *, zone: Any,
                       entities: list[str], reason: str) -> dict:
        try:
            entry = self._hass.config_entries.async_get_entry(self._entry_id)
        except Exception:  # noqa: BLE001
            entry = None
        field_name = str(getattr(self._config, "name", "") or "")
        zone_name = getattr(zone, "name", None) if zone is not None else None
        zone_name = str(zone_name) if zone_name else None
        payload = {
            "field_id": str(getattr(self._config, "field_id", "") or ""),
            "field_name": field_name,
            "entry_id": self._entry_id,
            "entry_title": str(getattr(entry, "title", "") or ""),
            "zone_id": getattr(zone, "id", None) if zone is not None else None,
            "zone_name": zone_name,
            "fault_key": key,
            "fault_type": fault_type,
            "entities": list(dict.fromkeys(entities)),  # order-preserving dedup (shared motors)
            "reason": reason or "灌溉故障",
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "mode": str(getattr(self._config, "mode", "") or ""),
        }
        payload["message"] = _summary(field_name, zone_name, payload["reason"], payload["entities"])
        return payload

    def _fire_event(self, payload: dict) -> None:
        try:
            self._hass.bus.async_fire(EVENT_FAULT, dict(payload))
        except Exception:  # noqa: BLE001
            _LOGGER.exception("無法發送故障事件 %s", EVENT_FAULT)

    def _render(self, template: str, payload: dict) -> str:
        try:
            from homeassistant.helpers.template import Template
            rendered = Template(template, self._hass).async_render(dict(payload), parse_result=False)
            text = str(rendered).strip() if rendered is not None else ""
            return text or payload["message"]
        except Exception:  # noqa: BLE001
            _LOGGER.warning("故障通知模板渲染失敗，改用預設摘要", exc_info=True)
            return payload["message"]

    async def _deliver(self, service: str, template: str, payload: dict) -> None:
        try:
            if validate_notify_service(service) is not None:
                _LOGGER.warning("已略過本整合服務作為故障通知目標：%s（避免繞過安全鎖存）", service)
                return
            domain, _, name = service.partition(".")
            if not domain or not name:
                raise ServiceValidationError(f"無效的通知服務：{service}")
            message = self._render(template, payload)
            await self._hass.services.async_call(domain, name, {"message": message}, blocking=False)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("故障通知服務呼叫失敗：%s", service)


async def async_send_test_notification(hass: HomeAssistant, entry_id: str) -> None:
    """Admin service: send one sample fault notification for a loaded entry."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError("Irrigation entry not found")
    runtime = getattr(entry, "runtime_data", None)
    notifier = getattr(runtime, "fault_notifier", None)
    if notifier is None:
        raise ServiceValidationError("Entry has no loaded runtime for fault notification")
    notifier.send_test()
