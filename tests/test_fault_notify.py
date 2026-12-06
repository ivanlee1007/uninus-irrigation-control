"""Offline fault-notification tests; run via python tests/test_fault_notify.py -v.

Covers the FaultNotifier pipeline (payload, always-on event channel, dedup,
template rendering with fallback, service delivery with error isolation and
the own-domain guard), the field_runtime hook calls, the confirmed-Stop dedup
reset, and the admin test-notification entry point. Real Jinja rendering and
the options-flow UI are verified on a live Home Assistant host.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


class Store:
    """File-backed Store stub matching the runtime's usage."""

    def __init__(self, hass, version, key, *, atomic_writes=False):
        self.path = hass.store_directory / key
        self.version = version
        self.key = key

    @property
    def data(self):
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))["data"]
        return None

    @data.setter
    def data(self, data):
        pending = self.path.with_suffix(".pending")
        pending.write_text(
            json.dumps({"version": self.version, "key": self.key, "data": data}),
            encoding="utf-8")
        pending.replace(self.path)

    async def async_load(self):
        return self.data

    async def async_save(self, data):
        self.data = data


PACKAGE = "_irrigation_fault_notify_fixture"
TEMPLATE_MODULE = "homeassistant.helpers.template"


class FakeTemplate:
    """Stand-in for homeassistant.helpers.template.Template."""

    result = "rendered"
    calls: list = []

    def __init__(self, source, hass):
        self.source = source
        FakeTemplate.calls.append((source, hass))

    def async_render(self, variables, parse_result=True, **kwargs):
        if self.source == "BROKEN":
            raise ValueError("template boom")
        return type(self).result


def load_modules():
    """Stub the HA modules the units touch, then import them (safety-test pattern)."""
    modules = {name: ModuleType(name) for name in (
        PACKAGE, "homeassistant", "homeassistant.core", "homeassistant.exceptions",
        "homeassistant.helpers", "homeassistant.helpers.storage", TEMPLATE_MODULE,
    )}
    modules[PACKAGE].__path__ = [str(
        Path(__file__).resolve().parents[1] / "custom_components" / "uninus_irrigation_control")]
    modules["homeassistant.core"].HomeAssistant = object
    errors = modules["homeassistant.exceptions"]
    errors.HomeAssistantError = type("HomeAssistantError", (Exception,), {})
    errors.ServiceValidationError = type("ServiceValidationError", (Exception,), {})
    modules["homeassistant.helpers.storage"].Store = Store
    modules[TEMPLATE_MODULE].Template = FakeTemplate
    modules["homeassistant.helpers"].template = modules[TEMPLATE_MODULE]
    with patch.dict(sys.modules, modules):
        fault_notify = importlib.import_module(f"{PACKAGE}.fault_notify")
        runtime = importlib.import_module(f"{PACKAGE}.field_runtime")
        zone = importlib.import_module(f"{PACKAGE}.zone")
    return fault_notify, runtime, zone


fault_notify, runtime_module, zone_module = load_modules()

VALVE = "switch.valve_a"
MOTOR = "switch.motor_a"
VALVE2 = "switch.valve_b"
EVENT_FAULT = fault_notify.EVENT_FAULT


class FakeBus:
    def __init__(self):
        self.events = []

    def async_fire(self, event_type, data=None):
        self.events.append((event_type, data))


class FakeServices:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    async def async_call(self, domain, service, data, *, blocking):
        self.calls.append((domain, service, data, blocking))
        if self.error is not None:
            raise self.error


class RecordingNotifier:
    def __init__(self):
        self.calls = []
        self.cleared = []

    def schedule(self, key, fault_type, *, zone=None, entities=(), reason=""):
        self.calls.append((key, fault_type, zone.id if zone is not None else None,
                           list(entities), reason))

    def clear(self, key=None):
        self.cleared.append(key)


def make_config():
    zones = (
        zone_module.Zone("z1", "第一區", VALVE, MOTOR, 5, 5),
        zone_module.Zone("z2", "第二區", VALVE2, None, 5, 5),
    )
    return zone_module.FieldConfig("field-x", "測試場域", "linked", zones, 5, 5)


class FaultNotifyCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeTemplate.result = "rendered"
        FakeTemplate.calls.clear()
        self.tmp = self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")))

    def make_hass(self, options=None, *, service_error=None, states=None):
        entry = SimpleNamespace(
            entry_id="entry-1", title="測試場域",
            domain="uninus_irrigation_control", options=dict(options or {}))
        bus = FakeBus()
        services = FakeServices(error=service_error)
        pending = []

        def spawn(coro, name):
            pending.append(coro)

        hass = SimpleNamespace(
            bus=bus, services=services, states=dict(states or {}), data={},
            config_entries=SimpleNamespace(
                async_get_entry=lambda entry_id: entry if entry.entry_id == entry_id else None),
            async_create_background_task=spawn,
            async_create_task=asyncio.create_task,
            async_add_executor_job=asyncio.to_thread,
            store_directory=Path(self.tmp),
            pending=pending,
        )
        return hass, entry

    def template_env(self):
        module = ModuleType(TEMPLATE_MODULE)
        module.Template = FakeTemplate
        return patch.dict(sys.modules, {TEMPLATE_MODULE: module})

    async def drain(self, hass):
        pending = list(hass.pending)
        hass.pending.clear()
        for coro in pending:
            await coro


class FaultNotifierTests(FaultNotifyCase):
    def notifier(self, options=None, **kwargs):
        hass, entry = self.make_hass(options=options, **kwargs)
        return fault_notify.FaultNotifier(hass, entry.entry_id, make_config()), hass

    async def test_event_payload_and_channel(self):
        notifier, hass = self.notifier()
        zone = make_config().zones[0]
        notifier.schedule("__field__", "valve_unconfirmed", zone=zone,
                          entities=[VALVE, MOTOR], reason="灌溉中失去輸出開啟確認")
        self.assertEqual(len(hass.bus.events), 1)
        event_type, payload = hass.bus.events[0]
        self.assertEqual(event_type, EVENT_FAULT)
        self.assertEqual(payload["field_id"], "field-x")
        self.assertEqual(payload["field_name"], "測試場域")
        self.assertEqual(payload["entry_id"], "entry-1")
        self.assertEqual(payload["entry_title"], "測試場域")
        self.assertEqual(payload["zone_id"], "z1")
        self.assertEqual(payload["zone_name"], "第一區")
        self.assertEqual(payload["fault_key"], "__field__")
        self.assertEqual(payload["fault_type"], "valve_unconfirmed")
        self.assertEqual(payload["entities"], [VALVE, MOTOR])
        self.assertEqual(payload["reason"], "灌溉中失去輸出開啟確認")
        self.assertEqual(payload["mode"], "linked")
        self.assertIn("灌溉中失去輸出開啟確認", payload["message"])
        self.assertIn("測試場域", payload["message"])
        self.assertTrue(payload["timestamp"])
        # Disabled by default: event only, nothing scheduled.
        self.assertEqual(hass.pending, [])

    async def test_dedup_per_key_and_type_and_reset(self):
        notifier, hass = self.notifier()
        notifier.schedule("__field__", "valve_unconfirmed", reason="a")
        notifier.schedule("__field__", "valve_unconfirmed", reason="a")
        notifier.schedule("z1", "valve_unconfirmed", reason="a")
        notifier.schedule("__field__", "store_fault", reason="b")
        self.assertEqual(len(hass.bus.events), 3)
        notifier.clear("__field__")
        notifier.schedule("__field__", "valve_unconfirmed", reason="a")
        self.assertEqual(len(hass.bus.events), 4)
        # Other keys keep their dedup state.
        notifier.schedule("z1", "valve_unconfirmed", reason="a")
        self.assertEqual(len(hass.bus.events), 4)

    async def test_entities_deduplicated_in_payload(self):
        notifier, hass = self.notifier()
        # A shared motor legitimately appears once per zone; the payload must
        # not repeat it.
        notifier.schedule("__field__", "boot_recovery",
                          entities=[VALVE, MOTOR, VALVE, MOTOR], reason="x")
        payload = hass.bus.events[0][1]
        self.assertEqual(payload["entities"], [VALVE, MOTOR])

    async def test_options_mapping_proxy_is_read(self):
        from types import MappingProxyType
        hass, entry = self.make_hass()
        # Core wraps entry options in MappingProxyType after every update.
        entry.options = MappingProxyType({"fault_notify_enabled": True,
                                          "fault_notify_service": "notify.notify",
                                          "fault_notify_template": "T"})
        notifier = fault_notify.FaultNotifier(hass, entry.entry_id, make_config())
        notifier.schedule("__field__", "valve_unconfirmed", reason="x")
        with self.template_env():
            await self.drain(hass)
        self.assertEqual(len(hass.services.calls), 1)

    async def test_service_delivery_renders_template(self):
        notifier, hass = self.notifier(options={
            "fault_notify_enabled": True, "fault_notify_service": "notify.notify",
            "fault_notify_template": "ALARM {{ reason }}"})
        FakeTemplate.result = "灌溉故障：測試"
        notifier.schedule("__field__", "valve_unconfirmed", reason="灌溉中失去輸出開啟確認")
        with self.template_env():
            await self.drain(hass)
        self.assertEqual(hass.services.calls,
                         [("notify", "notify", {"message": "灌溉故障：測試"}, False)])
        self.assertEqual(FakeTemplate.calls[0][0], "ALARM {{ reason }}")

    async def test_template_failure_falls_back_to_summary(self):
        notifier, hass = self.notifier(options={
            "fault_notify_enabled": True, "fault_notify_service": "notify.notify",
            "fault_notify_template": "BROKEN"})
        notifier.schedule("__field__", "store_fault", reason="狀態儲存未確認（disk full）")
        with self.template_env():
            await self.drain(hass)
        message = hass.services.calls[0][2]["message"]
        self.assertIn("灌溉故障", message)
        self.assertIn("狀態儲存未確認", message)

    async def test_service_error_is_isolated(self):
        notifier, hass = self.notifier(
            options={"fault_notify_enabled": True, "fault_notify_service": "notify.notify"},
            service_error=RuntimeError("notify down"))
        notifier.schedule("__field__", "valve_unconfirmed", reason="x")
        with self.template_env():
            await self.drain(hass)  # Must not raise.
        self.assertEqual(len(hass.services.calls), 1)
        self.assertEqual(len(hass.bus.events), 1)

    async def test_own_domain_service_guarded_at_runtime(self):
        notifier, hass = self.notifier(options={
            "fault_notify_enabled": True,
            "fault_notify_service": "uninus_irrigation_control.retry_shutdown"})
        notifier.schedule("__field__", "valve_unconfirmed", reason="x")
        with self.template_env():
            await self.drain(hass)
        self.assertEqual(hass.services.calls, [])
        self.assertEqual(len(hass.bus.events), 1)

    async def test_malformed_service_guarded(self):
        notifier, hass = self.notifier(options={
            "fault_notify_enabled": True, "fault_notify_service": "bogus"})
        notifier.schedule("__field__", "valve_unconfirmed", reason="x")
        with self.template_env():
            await self.drain(hass)
        self.assertEqual(hass.services.calls, [])

    def test_validate_notify_service(self):
        self.assertIsNone(fault_notify.validate_notify_service(None))
        self.assertIsNone(fault_notify.validate_notify_service("notify.notify"))
        self.assertEqual(
            fault_notify.validate_notify_service("uninus_irrigation_control.sync_field"),
            "own_domain_service")
        self.assertEqual(
            fault_notify.validate_notify_service("uninus_irrigation_control.retry_shutdown"),
            "own_domain_service")

    async def test_send_test_requires_enabled(self):
        notifier, _ = self.notifier()
        with self.assertRaises(fault_notify.ServiceValidationError):
            notifier.send_test()

    async def test_send_test_pipeline(self):
        notifier, hass = self.notifier(options={
            "fault_notify_enabled": True, "fault_notify_service": "notify.notify",
            "fault_notify_template": "TEST"})
        FakeTemplate.result = "test message"
        notifier.send_test()
        self.assertEqual(len(hass.bus.events), 1)
        self.assertEqual(hass.bus.events[0][1]["fault_type"], "test")
        with self.template_env():
            await self.drain(hass)
        self.assertEqual(hass.services.calls[0][2]["message"], "test message")


class RuntimeHookTests(FaultNotifyCase):
    def make_runtime(self, notifier=None, states=None):
        hass, entry = self.make_hass(states=states)
        runtime = runtime_module.FieldRuntime(hass, make_config(), notifier=notifier)
        return runtime, hass

    def test_latch_cycle_fault_notifies_with_context(self):
        recorder = RecordingNotifier()
        runtime, _ = self.make_runtime(notifier=recorder)
        zone = runtime.config.zones[0]
        runtime._latch_cycle_fault(zone, fault_type="motor_unconfirmed",
                                   reason="馬達無法確認開啟", entities=[VALVE, MOTOR])
        self.assertEqual(recorder.calls,
                         [("__field__", "motor_unconfirmed", "z1", [VALVE, MOTOR], "馬達無法確認開啟")])
        # Safety latching is unchanged.
        self.assertIn("__field__", runtime._cycle_faults)
        self.assertTrue(runtime._stop_events["__field__"].is_set())
        self.assertFalse(runtime.enabled)

    def test_latch_cycle_fault_defaults(self):
        recorder = RecordingNotifier()
        runtime, _ = self.make_runtime(notifier=recorder)
        runtime._latch_cycle_fault(runtime.config.zones[0])
        _key, fault_type, _zone_id, entities, reason = recorder.calls[0]
        self.assertEqual(fault_type, "cycle_fault")
        self.assertEqual(entities, [VALVE])
        self.assertEqual(reason, "灌溉輸出開啟未確認")

    def test_store_fault_notifies(self):
        recorder = RecordingNotifier()
        runtime, _ = self.make_runtime(notifier=recorder)
        err = runtime_module._PersistenceError("disk full")
        runtime._mark_store_fault("__field__", runtime, err)
        self.assertEqual(recorder.calls[0][1], "store_fault")
        self.assertIn("disk full", recorder.calls[0][4])
        # Field-level scope covers every zone output.
        self.assertEqual(recorder.calls[0][3], [VALVE, MOTOR, VALVE2])

    def test_recovery_ready_notifies_boot(self):
        recorder = RecordingNotifier()
        runtime, _ = self.make_runtime(
            notifier=recorder, states={VALVE: SimpleNamespace(state="on")})
        runtime._recovery_checks["__field__"] = (runtime.config.zones[0],)
        self.assertFalse(runtime._recovery_ready("__field__", runtime))
        self.assertEqual(recorder.calls[0][1], "boot_recovery")
        self.assertIn("__field__", runtime._boot_recovery)

    def test_runtime_without_notifier_is_silent(self):
        runtime, _ = self.make_runtime()
        runtime._latch_cycle_fault(runtime.config.zones[0])
        runtime._mark_store_fault("__field__", runtime, runtime_module._PersistenceError("x"))
        self.assertIn("__field__", runtime._cycle_faults)
        self.assertIn("__field__", runtime._store_faults)

    async def test_confirmed_stop_clears_dedup(self):
        hass, entry = self.make_hass()
        notifier = fault_notify.FaultNotifier(hass, entry.entry_id, make_config())
        runtime = runtime_module.FieldRuntime(hass, make_config(), notifier=notifier)
        notifier.schedule("__field__", "valve_unconfirmed", reason="x")
        self.assertEqual(len(hass.bus.events), 1)
        zones = runtime.config.zones
        closure = {z.id: set() for z in zones}
        await runtime._finish_stop(zones, runtime, "__field__", closure, retry=False)
        # Confirmed Stop ended the episode; the same fault may notify again.
        notifier.schedule("__field__", "valve_unconfirmed", reason="x")
        self.assertEqual(len(hass.bus.events), 2)
        self.assertNotIn("__field__", runtime._cycle_faults)


class TestNotificationServiceTests(FaultNotifyCase):
    async def test_send_test_notification(self):
        hass, entry = self.make_hass(options={
            "fault_notify_enabled": True, "fault_notify_service": "notify.notify",
            "fault_notify_template": "T"})
        FakeTemplate.result = "ok"
        entry.runtime_data = SimpleNamespace(
            fault_notifier=fault_notify.FaultNotifier(hass, entry.entry_id, make_config()))
        await fault_notify.async_send_test_notification(hass, entry.entry_id)
        self.assertEqual(len(hass.bus.events), 1)
        with self.template_env():
            await self.drain(hass)
        self.assertEqual(hass.services.calls[0][2]["message"], "ok")

    async def test_missing_runtime_rejected(self):
        hass, entry = self.make_hass()
        with self.assertRaises(fault_notify.ServiceValidationError):
            await fault_notify.async_send_test_notification(hass, entry.entry_id)

    async def test_foreign_entry_rejected(self):
        hass, entry = self.make_hass()
        entry.domain = "other_domain"
        with self.assertRaises(fault_notify.ServiceValidationError):
            await fault_notify.async_send_test_notification(hass, entry.entry_id)


if __name__ == "__main__":
    unittest.main()
