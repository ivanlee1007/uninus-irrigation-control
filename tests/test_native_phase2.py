"""Offline native Core contract; run via python tests/test_native_phase2.py -v."""
import asyncio
import json
import logging
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

import homeassistant
from homeassistant import loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.config_entries import ConfigEntries, ConfigEntry, ConfigEntryState
from homeassistant.const import __version__ as CORE_VERSION
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er, frame
from homeassistant.setup import async_setup_component

DOMAIN = "uninus_irrigation_control"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
ZONES = [
    {"id": "old-b", "name": "West", "valve": "switch.fixture_w", "motor": None,
     "interval": 123, "duration": 12},
    {"id": "old-a", "name": "East", "valve": "switch.fixture_e", "motor": "switch.fixture_p",
     "interval": 234, "duration": 23},
]


class NativePhase2(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        copied = root / "custom_components" / DOMAIN
        shutil.copytree(SOURCE, copied, ignore=shutil.ignore_patterns("__pycache__"))
        def is_ours(key):
            return key in ("custom_components", f"custom_components.{DOMAIN}") or key.startswith(f"custom_components.{DOMAIN}.")
        previous_modules = {key: sys.modules.pop(key) for key in list(sys.modules) if is_ours(key)}
        def restore_modules():
            for key in list(sys.modules):
                if is_ours(key):
                    del sys.modules[key]
            sys.modules.update(previous_modules)
        self.addCleanup(restore_modules)
        from homeassistant.config_entries import HANDLERS
        previous = HANDLERS.get(DOMAIN)
        def restore_handler():
            if previous is None:
                HANDLERS.pop(DOMAIN, None)
            else:
                HANDLERS[DOMAIN] = previous
        self.addCleanup(restore_handler)
        self.socket_calls = []
        def deny(_socket, *args):
            self.socket_calls.append(True)
            raise AssertionError("outbound socket forbidden in native fixture")
        for method in ("connect", "connect_ex", "sendto"):
            self.enterContext(patch.object(socket.socket, method, deny))
        self.hass = hass = HomeAssistant(str(root))
        self.addAsyncCleanup(hass.async_stop)
        self.addCleanup(self.assertEqual, self.socket_calls, [])
        frame.async_setup(hass)
        loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        dr.async_setup(hass)
        await dr.async_load(hass)
        await er.async_load(hass)
        hass.auth = await auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
        # Install the real dependency stack using the venv's preinstalled deps.
        hass.config.skip_pip = True
        # Avoid standing up a network-facing listener/auto-discovery in these
        # tests; all entry, switch, auth and websocket dispatch are native.
        from types import SimpleNamespace
        from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_YAML
        from homeassistant.helpers import translation
        translation.async_setup(hass)
        hass.data[LOVELACE_DATA] = SimpleNamespace(resource_mode=MODE_YAML)
        hass.config.components.add("frontend")
        hass.config.components.add("http")
        self.assertTrue(await async_setup_component(hass, DOMAIN, {}))
        await hass.async_start()
        self.module = sys.modules[f"custom_components.{DOMAIN}"]
        self.assertEqual(Path(self.module.__file__).resolve(), (copied / "__init__.py").resolve())
        for object_id in ("fixture_w", "fixture_e", "fixture_p", "fixture_new"):
            row = er.async_get(hass).async_get_or_create("switch", "fixture", object_id, suggested_object_id=object_id)
            self.assertEqual(row.entity_id, f"switch.{object_id}")
            hass.states.async_set(row.entity_id, "off")

    async def seed(self, *, unproven=()):
        # Synthetic commissioned topology: save the registry proofs before
        # activating it. Name-only tests explicitly omit the affected proofs.
        targets = {z[role] for z in ZONES for role in ("valve", "motor") if z[role]}
        proofs = {target: list(self.module._output_identity(self.hass, target))
                  for target in targets - set(unproven)}
        entry = ConfigEntry(version=1, minor_version=1, domain=DOMAIN, title="Legacy", source="user",
                            data={"field_id": "legacy", "name": "Legacy", "mode": "independent",
                                  "zones": ZONES, "shared_interval": 222, "shared_duration": 22,
                                  "output_identities": proofs},
                            options={"keep": "options"}, unique_id="legacy", discovery_keys={},
                            subentries_data=[])
        await self.hass.config_entries.async_add(entry)
        return entry

    async def test_legacy_pause_requires_explicit_stop_and_start(self):
        from homeassistant.helpers.storage import Store

        commands = self.record_fixture_outputs()
        store = Store(self.hass, 1, f"{DOMAIN}.legacy", atomic_writes=True)
        await store.async_save({"zones": {"old-a": {"enabled": True, "phase": "pause", "remaining": 3}}})
        entry = await self.seed()
        runtime = entry.runtime_data
        try:
            status = runtime.zone_snapshot("old-a")
            self.assertEqual((status["enabled"], status["phase"]), (False, "error"))
            switch = status["switch_entity_id"]
            with self.assertRaises(HomeAssistantError):
                await self.hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
            await self.hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
            self.assertEqual(commands, [])
            self.assertEqual(runtime.zone_snapshot("old-a")["phase"], "idle")
        finally:
            await runtime.disable_zone("old-a")

    async def test_native_save_rejects_unsafe_bindings_before_reload(self):
        first = await self.seed()
        second = await self.hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        second = (await self.hass.config_entries.flow.async_configure(second["flow_id"], {"name": "Other"}))["result"]
        admin = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        virtual = first.runtime_data.zone_snapshot("old-a")["switch_entity_id"]
        base = {"entry_id": second.entry_id, "name": "Other", "mode": "linked",
                "shared_duration": 10, "shared_interval": 0}
        first_zone = ZONES[0] | {"valve": "switch.fixture_new"}
        for zones in ([ZONES[0]], [first_zone | {"motor": first_zone["valve"]}],
                      [first_zone | {"valve": virtual}], [first_zone, first_zone | {"id": "duplicate"}],
                      [first_zone | {"valve": "switch.missing"}]):
            with self.subTest(zones=zones), self.assertRaises(HomeAssistantError):
                await self.hass.services.async_call(DOMAIN, "sync_field", base | {"zones": zones}, blocking=True,
                                                    context=Context(user_id=admin.id))
            self.assertEqual(second.data["zones"], [])

    async def test_native_start_rejects_same_name_registry_replacement(self):
        registry = er.async_get(self.hass)
        target = "switch.fixture_w"
        old = registry.async_get(target)
        self.assertIsNotNone(old)
        entry = await self.seed()
        commands = self.record_fixture_outputs()
        registry.async_remove(target)
        self.hass.states.async_remove(target)
        new = registry.async_get_or_create("switch", "fixture", "replacement", suggested_object_id="fixture_w")
        self.assertEqual(new.entity_id, target)
        self.assertNotEqual(new.id, old.id)
        self.hass.states.async_set(target, "off")
        try:
            with self.assertRaises(HomeAssistantError):
                await entry.runtime_data.enable_zone("old-b")
            self.assertEqual(commands, [])
        finally:
            await entry.runtime_data.disable_zone("old-b")

    async def test_native_missing_outputs_load_but_cannot_start(self):
        target = "switch.fixture_w"
        self.hass.states.async_remove(target)
        entry = await self.seed()
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        status = entry.runtime_data.zone_snapshot("old-b")
        self.assertEqual((status["enabled"], status["phase"]), (False, "idle"))
        commands = self.record_fixture_outputs()
        try:
            with self.assertRaises(HomeAssistantError):
                await entry.runtime_data.enable_zone("old-b")
            self.assertEqual(commands, [])
        finally:
            await entry.runtime_data.disable_zone("old-b")

    async def test_valve_feedback_loss_latches_even_if_restored_before_next_poll(self):
        entry = await self.seed()
        runtime = entry.runtime_data
        commands = self.record_fixture_outputs()
        await runtime.enable_zone("old-a")
        try:
            async with asyncio.timeout(2):
                while runtime.zone_snapshot("old-a")["phase"] != "watering":
                    await asyncio.sleep(0.005)
            self.hass.states.async_set("switch.fixture_e", "unavailable")
            self.hass.states.async_set("switch.fixture_e", "on")
            async with asyncio.timeout(0.8):
                while runtime.zone_snapshot("old-a")["phase"] != "error":
                    await asyncio.sleep(0.005)
            self.assertEqual(commands, [("turn_on", "switch.fixture_e"), ("turn_on", "switch.fixture_p"),
                                        ("turn_off", "switch.fixture_p"), ("turn_off", "switch.fixture_e")])
            with self.assertRaises(HomeAssistantError):
                await runtime.enable_zone("old-a")
            self.assertEqual(len(commands), 4)
        finally:
            await runtime.disable_zone("old-a")

    async def test_removed_failed_owner_blocks_new_binding_until_native_retry(self):
        first = await self.seed()
        runtime = first.runtime_data
        second = await self.hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        second = (await self.hass.config_entries.flow.async_configure(second["flow_id"], {"name": "Other"}))["result"]
        commands = self.record_fixture_outputs()
        registry_target = "switch.fixture_w"
        hold_off = True
        async def simulate_off(call):
            commands.append((call.service, call.data["entity_id"]))
            if not hold_off:
                self.hass.states.async_set(registry_target, "off")
        self.hass.services.async_register("switch", "turn_off", simulate_off)
        await runtime.enable_zone("old-b")
        try:
            async with asyncio.timeout(2):
                while self.hass.states.get(registry_target).state != "on":
                    await asyncio.sleep(0.005)
            runtime_module = sys.modules[f"custom_components.{DOMAIN}.field_runtime"]
            with patch.object(runtime_module, "VALVE_OFF_TIMEOUT", 0.05):
                await self.hass.config_entries.async_remove(first.entry_id)
            self.assertIsNone(self.hass.config_entries.async_get_entry(first.entry_id))
            self.assertTrue(runtime.zone_snapshot("old-b")["closure_unconfirmed"])
            admin = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
            payload = {"entry_id": second.entry_id, "name": "Other", "mode": "independent", "zones": [ZONES[0]]}
            with self.assertRaises(HomeAssistantError):
                await self.hass.services.async_call(DOMAIN, "sync_field", payload, blocking=True,
                                                    context=Context(user_id=admin.id))
            self.assertEqual(second.data["zones"], [])
        finally:
            hold_off = False
            await self.hass.services.async_call(DOMAIN, "retry_shutdown", {"entry_id": first.entry_id}, blocking=True)
        await self.hass.services.async_call(DOMAIN, "sync_field", payload, blocking=True,
                                            context=Context(user_id=admin.id))
        self.assertEqual(second.data["zones"], [ZONES[0]])

    async def test_native_save_rejects_registry_drift_during_checked_reload(self):
        entry = await self.seed()
        original = dict(entry.data)
        zone = ZONES[0] | {"valve": "switch.fixture_new"}
        target = zone["valve"]
        config = self.module.parse_field_config(original | {"zones": [zone]})
        registry = er.async_get(self.hass)
        reload_entered, release = asyncio.Event(), asyncio.Event()
        reload = self.hass.config_entries.async_reload

        async def held_reload(entry_id):
            reload_entered.set()
            await release.wait()
            return await reload(entry_id)

        with patch.object(self.hass.config_entries, "async_reload", held_reload):
            save = asyncio.create_task(self.module.async_apply_config(self.hass, entry, original, config))
            try:
                await asyncio.wait_for(reload_entered.wait(), 2)
                row = registry.async_get(target)
                registry.async_remove(target)
                self.hass.states.async_remove(target)
                replacement = registry.async_get_or_create("switch", "fixture", "new_unique", suggested_object_id="fixture_new")
                self.assertEqual(replacement.entity_id, target)
                self.assertNotEqual(replacement.id, row.id)
                self.hass.states.async_set(target, "off")
            finally:
                release.set()
            with self.assertRaises(self.module.ConfigurationChangeError):
                await asyncio.wait_for(save, 4)
        self.assertEqual(dict(entry.data), original)

    async def test_replaced_pump_is_not_commanded_for_off_or_used_as_off_feedback(self):
        entry = await self.seed()
        runtime = entry.runtime_data
        commands = self.record_fixture_outputs()
        target = "switch.fixture_p"
        registry = er.async_get(self.hass)
        old = registry.async_get(target)
        await runtime.enable_zone("old-a")
        async with asyncio.timeout(2):
            while runtime.zone_snapshot("old-a")["phase"] != "watering":
                await asyncio.sleep(0.005)
        registry.async_remove(target)
        self.hass.states.async_remove(target)
        new = registry.async_get_or_create("switch", "fixture", "replacement_pump", suggested_object_id="fixture_p")
        self.assertEqual(new.entity_id, target)
        self.assertNotEqual(new.id, old.id)
        self.hass.states.async_set(target, "off")
        async with asyncio.timeout(1.2):
            while runtime.zone_snapshot("old-a")["phase"] != "error":
                await asyncio.sleep(0.005)
        self.assertTrue(runtime.zone_snapshot("old-a")["closure_unconfirmed"])
        self.assertEqual(commands, [("turn_on", "switch.fixture_e"), ("turn_on", target)])
        with self.assertRaises(HomeAssistantError):
            await runtime.disable_zone("old-a")
        self.assertEqual(commands, [("turn_on", "switch.fixture_e"), ("turn_on", target)])

    async def test_legacy_zero_duration_loads_for_repair_and_cannot_start(self):
        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        data = dict(entry.data) | {"zones": [ZONES[0] | {"duration": 0}]}
        self.hass.config_entries.async_update_entry(entry, data=data)
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        commands = self.record_fixture_outputs()
        with self.assertRaises(HomeAssistantError):
            await entry.runtime_data.enable_zone("old-b")
        flow = self.hass.config_entries.flow
        form = await flow.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        form = await flow.async_configure(form["flow_id"], {"name": "Not applied", "mode": "independent",
                                                          "shared_interval": 0, "shared_duration": 0})
        result = await flow.async_configure(form["flow_id"], {"action": "save"})
        self.assertEqual(result.get("reason"), "invalid_timing")
        self.assertEqual(dict(entry.data), data)
        self.assertEqual(commands, [])

    async def test_name_only_save_cannot_rebind_a_same_name_replacement(self):
        entry = await self.seed()
        saved = dict(entry.data)
        config = self.module.parse_field_config(saved | {"name": "Rename only"})
        registry = er.async_get(self.hass)
        target = "switch.fixture_w"
        registry.async_remove(target)
        self.hass.states.async_remove(target)
        replacement = registry.async_get_or_create("switch", "fixture", "replacement_valve", suggested_object_id="fixture_w")
        self.assertEqual(replacement.entity_id, target)
        self.hass.states.async_set(target, "off")
        with self.assertRaises(self.module.ConfigurationChangeError):
            await self.module.async_apply_config(self.hass, entry, saved, config)
        self.assertEqual(dict(entry.data), saved)

    async def test_concurrent_candidates_cannot_reserve_same_actuator(self):
        flow = self.hass.config_entries.flow
        entries = []
        for name in ("One", "Two"):
            draft = await flow.async_init(DOMAIN, context={"source": "user"})
            entries.append((await flow.async_configure(draft["flow_id"], {"name": name}))["result"])
        first, second = entries
        original_first, original_second = dict(first.data), dict(second.data)
        first_config = self.module.parse_field_config(original_first | {"zones": [ZONES[0]]})
        second_config = self.module.parse_field_config(original_second | {"zones": [ZONES[0]]})
        reload = self.hass.config_entries.async_reload
        entered, release = asyncio.Event(), asyncio.Event()
        reload_ids = []

        async def hold_first(entry_id):
            reload_ids.append(entry_id)
            if entry_id == first.entry_id:
                entered.set()
                await release.wait()
            return await reload(entry_id)

        with patch.object(self.hass.config_entries, "async_reload", hold_first):
            save = asyncio.create_task(self.module.async_apply_config(self.hass, first, original_first, first_config))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                with self.assertRaises(self.module.ConfigurationChangeError):
                    await self.module.async_apply_config(self.hass, second, original_second, second_config)
                self.assertEqual(dict(first.data), original_first)
                self.assertEqual(dict(second.data), original_second)
                self.assertEqual(reload_ids, [first.entry_id])
            finally:
                release.set()
                await asyncio.wait_for(save, 4)
        self.assertEqual(first.data["zones"], [ZONES[0]])
        self.assertEqual(dict(second.data), original_second)

    async def test_external_valve_off_stops_pump_while_watering_save_is_held(self):
        entry = await self.seed()
        runtime = entry.runtime_data
        commands = self.record_fixture_outputs()
        save = runtime.store.async_save
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold_watering(data):
            if data["zones"]["old-a"]["phase"] == "watering":
                entered.set()
                await release.wait()
            await save(data)

        with patch.object(runtime.store, "async_save", hold_watering):
            await runtime.enable_zone("old-a")
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.hass.states.async_set("switch.fixture_e", "off")
                async with asyncio.timeout(1):
                    while len(commands) < 4:
                        await asyncio.sleep(0.005)
                self.assertEqual(commands, [("turn_on", "switch.fixture_e"), ("turn_on", "switch.fixture_p"),
                                            ("turn_off", "switch.fixture_p"), ("turn_off", "switch.fixture_e")])
                self.assertFalse(runtime._zone_task["old-a"].done())
                self.assertFalse(runtime.zone_snapshot("old-a")["enabled"])
                release.set()
                await asyncio.wait_for(asyncio.shield(runtime._zone_task["old-a"]), 2)
                self.assertEqual(runtime.zone_snapshot("old-a")["phase"], "error")
            finally:
                release.set()
                await runtime.disable_zone("old-a")

    async def test_native_lifecycle(self):
        entry = await self.seed()
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        original = entry.runtime_data
        self.assertEqual(original.config.field_id, "legacy")
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        self.assertIsNot(original, entry.runtime_data)
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        self.assertEqual(entry.state, ConfigEntryState.NOT_LOADED)
        self.assertFalse(hasattr(entry, "runtime_data"))

    async def test_reconfigure_zone_motor_removal(self):
        """Removing the motor switch in the zone form must clear it from the saved config.

        Covers both submission shapes the frontend can produce: an explicit
        "" and the optional field omitted entirely.
        """
        entry = await self.seed()
        flows = self.hass.config_entries.flow
        form = await flows.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        form = await flows.async_configure(form["flow_id"], {"name": "Legacy", "mode": "independent",
                                                             "shared_interval": 222, "shared_duration": 22})
        # zone old-a: valve switch.fixture_e, motor switch.fixture_p, 234/23s — zone with a motor
        form = await flows.async_configure(form["flow_id"], {"action": "old-a"})
        self.assertEqual(form["step_id"], "zone", form)
        base = {"name": "East", "valve": "switch.fixture_e", "interval": 234,
                "duration": 23, "position": 1}
        # First submission: frontend clears the field by submitting "".
        form = await flows.async_configure(form["flow_id"], base | {"motor": ""})
        self.assertEqual(form["step_id"], "zones", form)
        # Re-enter the same zone form: motor must be empty and carry no stale suggestion.
        form = await flows.async_configure(form["flow_id"], {"action": "old-a"})
        self.assertEqual(form["step_id"], "zone", form)
        motor_desc = None
        for key, _ in form["data_schema"].schema.items():
            if str(key).strip("'\"") == "motor":
                motor_desc = getattr(key, "description", None)
                break
        self.assertIsNone(motor_desc, form["data_schema"].schema)
        # Second submission: optional field omitted entirely.
        form = await flows.async_configure(form["flow_id"], base)
        self.assertEqual(form["step_id"], "zones", form)
        with patch.object(self.hass.config_entries, "async_reload", wraps=self.hass.config_entries.async_reload):
            result = await flows.async_configure(form["flow_id"], {"action": "save"})
        self.assertEqual(result.get("reason"), "reconfigure_successful", result)
        zones = {z["id"]: z for z in entry.data["zones"]}
        self.assertEqual(zones["old-a"]["valve"], "switch.fixture_e", entry.data["zones"])
        self.assertIsNone(zones["old-a"]["motor"], entry.data["zones"])
        self.assertIsNone(next(z for z in entry.runtime_data.config.zones if z.id == "old-a").motor)
        fresh = await flows.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        fresh = await flows.async_configure(fresh["flow_id"], {"name": "Legacy", "mode": "independent",
                                                               "shared_interval": 222, "shared_duration": 22})
        fresh = await flows.async_configure(fresh["flow_id"], {"action": "old-a"})
        self.assertEqual(fresh["step_id"], "zone", fresh)
        motor_key, = (key for key in fresh["data_schema"].schema if str(key) == "motor")
        self.assertIsNone(motor_key.description)

    async def test_native_reconfigure_preserves_order_and_ids(self):
        entry = await self.seed()
        flows = self.hass.config_entries.flow
        form = await flows.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        self.assertEqual(form["type"], FlowResultType.FORM, form)
        form = await flows.async_configure(form["flow_id"], {"name": "Updated", "mode": "linked_independent",
                                                          "shared_interval": 345, "shared_duration": 34})
        self.assertEqual(form["step_id"], "zones", form)
        form = await flows.async_configure(form["flow_id"], {"action": "old-a"})
        self.assertEqual(form["step_id"], "zone", form)
        form = await flows.async_configure(form["flow_id"], {"name": "East updated", "valve": "switch.fixture_new",
                                                          "motor": "switch.fixture_p", "interval": 235,
                                                          "duration": 24, "position": 1})
        with patch.object(self.hass.config_entries, "async_reload", wraps=self.hass.config_entries.async_reload) as reload:
            result = await flows.async_configure(form["flow_id"], {"action": "save"})
            self.assertEqual(result.get("reason"), "reconfigure_successful", result)
            self.assertEqual(reload.await_count, 1)
        self.assertEqual(entry.unique_id, "legacy")
        self.assertEqual(entry.options, {"keep": "options"})
        self.assertEqual(entry.title, "Updated")
        self.assertEqual(entry.data["mode"], "linked_independent")
        self.assertEqual(entry.data["zones"], [ZONES[1] | {"name": "East updated", "valve": "switch.fixture_new",
                                                         "interval": 235, "duration": 24}, ZONES[0]])
        data = dict(entry.data)
        registry = er.async_get(self.hass)
        proofs = {}
        for target in ("switch.fixture_w", "switch.fixture_new", "switch.fixture_p"):
            row = registry.async_get(target)
            proofs[target] = [row.id, row.platform, row.unique_id, row.config_entry_id]
        self.assertEqual(data.pop("output_identities"), proofs)
        self.assertRegex(data.pop("config_activation"), r"^[0-9a-f]{32}$")
        self.assertEqual(entry.runtime_data.config.as_dict(), data)

    async def test_zones_dropdown_puts_apply_last_and_summarizes_zones(self):
        entry = await self.seed()
        flows = self.hass.config_entries.flow
        form = await flows.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        form = await flows.async_configure(form["flow_id"], {
            "name": "Legacy", "mode": "independent", "shared_interval": 222, "shared_duration": 22,
        })
        self.assertEqual(form["step_id"], "zones", form)
        schema = form["data_schema"].schema
        marker = next(key for key in schema
                      if getattr(key, "key", None) == "action" or key == "action")
        selector = schema[marker]
        self.assertEqual(selector.config.get("translation_key"), "zone_action")
        options = selector.config["options"]
        # "套用設定" must never be the first item: applying reloads the entry
        # and stops a running irrigation, so it gets deliberate friction.
        self.assertEqual([option["value"] for option in options],
                         ["add", "old-b", "old-a", "save"])
        # Zone items double as a summary list: name | valve | duration.
        self.assertIn("West", options[1]["label"])
        self.assertIn("fixture_w", options[1]["label"])
        self.assertIn("12s", options[1]["label"])
        self.assertIn("East", options[2]["label"])
        self.assertIn("23s", options[2]["label"])

    async def test_form_errors_point_at_the_offending_field(self):
        entry = await self.seed()
        flows = self.hass.config_entries.flow
        form = await flows.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        # Reconfigure step: field-level errors replace the catch-all base.
        bad = await flows.async_configure(form["flow_id"], {
            "name": "", "mode": "independent", "shared_interval": 222, "shared_duration": 22})
        self.assertEqual(bad["errors"], {"name": "field_name_missing"})
        # Zone step: each failure names its field. The valve field is a bare
        # EntitySelector, so malformed/empty valve values are rejected by the
        # flow manager before this step ever sees them; reachable field errors
        # here are the name and (via the vol.Any str fallback) the motor.
        form = await flows.async_configure(form["flow_id"], {
            "name": "Legacy", "mode": "independent", "shared_interval": 222, "shared_duration": 22})
        self.assertEqual(form["step_id"], "zones", form)
        form = await flows.async_configure(form["flow_id"], {"action": "add"})
        self.assertEqual(form["step_id"], "zone", form)
        base = {"name": "X", "valve": "switch.fixture_new", "interval": 10, "duration": 5, "position": 1}
        bad = await flows.async_configure(form["flow_id"], base | {"name": ""})
        self.assertEqual(bad["errors"], {"name": "zone_name_missing"})
        bad = await flows.async_configure(form["flow_id"], base | {"motor": "banana"})
        self.assertEqual(bad["errors"], {"motor": "motor_invalid"})

    async def test_new_draft_add_remove_and_switch_mode(self):
        flows = self.hass.config_entries.flow
        draft = await flows.async_init(DOMAIN, context={"source": "user"})
        result = await flows.async_configure(draft["flow_id"], {"name": "New"})
        entry = result["result"]
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(entry.data["zones"], [])
        field_id = entry.data["field_id"]
        draft = await flows.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        draft = await flows.async_configure(draft["flow_id"], {
            "name": "New", "mode": "linked", "shared_interval": 111, "shared_duration": 13,
        })
        draft = await flows.async_configure(draft["flow_id"], {"action": "add"})
        payload = {"name": "First", "valve": "switch.fixture_new", "interval": 25, "duration": 5, "position": 1}
        invalid = await flows.async_configure(draft["flow_id"], payload | {"duration": 5.5})
        self.assertEqual(invalid["errors"], {"base": "invalid_zone"})
        draft = await flows.async_configure(draft["flow_id"], payload)
        self.assertEqual(entry.data["zones"], [])
        saved = await flows.async_configure(draft["flow_id"], {"action": "save"})
        self.assertEqual(saved.get("reason"), "reconfigure_successful", saved)
        first, = entry.data["zones"]
        self.assertEqual(first["name"], "First")
        self.assertIsNone(first["motor"])
        self.assertEqual(entry.runtime_data.config.shared_duration, 13)
        draft = await flows.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        draft = await flows.async_configure(draft["flow_id"], {
            "name": "New", "mode": "independent", "shared_interval": 111, "shared_duration": 13,
        })
        draft = await flows.async_configure(draft["flow_id"], {"action": first["id"]})
        draft = await flows.async_configure(draft["flow_id"], payload | {"remove": True})
        self.assertEqual(draft["step_id"], "remove_zone")
        draft = await flows.async_configure(draft["flow_id"], {"confirm": True})
        self.assertEqual([z["id"] for z in entry.data["zones"]], [first["id"]])
        saved = await flows.async_configure(draft["flow_id"], {"action": "save"})
        self.assertEqual(saved.get("reason"), "reconfigure_successful", saved)
        self.assertEqual(entry.data["zones"], [])
        self.assertEqual(entry.data["field_id"], field_id)

    async def test_non_admin_ws_cannot_list_or_get(self):
        entry = await self.seed()
        await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        regular = await self.hass.auth.async_create_user("Regular", group_ids=[GROUP_ID_USER])
        self.assertFalse(regular.is_admin)
        admin = await self.hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
        for row in er.async_entries_for_config_entry(er.async_get(self.hass), entry.entry_id):
            state = self.hass.states.get(row.entity_id)
            self.assertTrue({"valve", "motor", "zones"}.isdisjoint(state.attributes))
        for user in (regular, admin):
            output = []
            connection = ActiveConnection(logging.getLogger(__name__), self.hass, output.append, user, None, None)
            connection.async_handle({"id": 1, "type": f"{DOMAIN}/list"})
            connection.async_handle({"id": 2, "type": f"{DOMAIN}/get", "entry_id": entry.entry_id})
            await self.hass.async_block_till_done()
            replies = {msg["id"]: msg for msg in (
                raw if isinstance(raw, dict) else json.loads(raw) for raw in output
            )}
            if user is regular:
                self.assertFalse(replies[1]["success"], replies[1])
                self.assertFalse(replies[2]["success"], replies[2])
            else:
                self.assertEqual(replies[1]["result"][0]["entry_id"], entry.entry_id)
                self.assertEqual(replies[2]["result"]["zones"][0]["valve"], ZONES[0]["valve"])

    async def test_schema_ws_returns_shared_field_architecture(self):
        from custom_components.uninus_irrigation_control.field_schema import schema_payload
        await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        regular = await self.hass.auth.async_create_user("Regular", group_ids=[GROUP_ID_USER])
        self.assertFalse(regular.is_admin)
        admin = await self.hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
        expected = schema_payload()
        for user, allowed in ((regular, False), (admin, True)):
            output = []
            connection = ActiveConnection(logging.getLogger(__name__), self.hass, output.append, user, None, None)
            connection.async_handle({"id": 1, "type": f"{DOMAIN}/schema"})
            await self.hass.async_block_till_done()
            reply, = [raw if isinstance(raw, dict) else json.loads(raw) for raw in output]
            if not allowed:
                self.assertFalse(reply["success"], reply)
            else:
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["result"], expected)

    async def test_reload_failure_keeps_old_config_and_runtime_for_retry(self):
        entry = await self.seed()
        original = entry.runtime_data
        saved = dict(entry.data)
        commands = []
        watering = asyncio.Event()
        allow_motor_off = False

        async def simulate(call):
            entity_id = call.data["entity_id"]
            commands.append((call.service, entity_id))
            if call.service == "turn_off" and entity_id == "switch.fixture_p" and not allow_motor_off:
                return
            self.hass.states.async_set(entity_id, "on" if call.service == "turn_on" else "off")
            if call.service == "turn_on" and entity_id == "switch.fixture_p":
                watering.set()

        # Simulated switch provider only; both native Core and FieldRuntime run.
        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, simulate)
        await original.enable_zone("old-a")
        await asyncio.wait_for(watering.wait(), 5)
        flow = self.hass.config_entries.flow
        draft = await flow.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        draft = await flow.async_configure(draft["flow_id"], {
            "name": "Not applied", "mode": "linked", "shared_interval": 120, "shared_duration": 15,
        })
        runtime_module = sys.modules[f"custom_components.{DOMAIN}.field_runtime"]
        with patch.object(runtime_module, "MOTOR_OFF_TIMEOUT", 0.1):
            result = await flow.async_configure(draft["flow_id"], {"action": "save"})
        self.assertEqual(result.get("step_id"), "save_quarantined_settings", result)
        self.assertIn("switch.fixture_p", result["description_placeholders"]["unresolved"])
        flow.async_abort(result["flow_id"])
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        self.assertIs(entry.runtime_data, original)
        self.assertEqual(dict(entry.data), saved)
        self.assertEqual(entry.title, "Legacy")
        self.assertEqual(self.hass.states.get("switch.fixture_e").state, "on")
        before_reopen = list(commands)
        recovery = await flow.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        self.assertEqual(recovery.get("step_id"), "reconfigure", recovery)
        flow.async_abort(recovery["flow_id"])
        self.assertEqual(commands, before_reopen)
        self.assertEqual(dict(entry.data), saved)
        allow_motor_off = True
        await self.hass.services.async_call(DOMAIN, "retry_shutdown", {"entry_id": entry.entry_id}, blocking=True)
        self.assertEqual(self.hass.states.get("switch.fixture_p").state, "off")
        self.assertEqual(self.hass.states.get("switch.fixture_e").state, "off")
        self.assertEqual(commands[-2:], [("turn_off", "switch.fixture_p"), ("turn_off", "switch.fixture_e")])
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)  # Core requires restart.

    async def test_switch_platform_failure_refuses_candidate_and_manual_reload_recovers(self):
        entry = await self.seed()
        original_config = dict(entry.data)
        switch_module = sys.modules[f"custom_components.{DOMAIN}.switch"]
        resumed = []
        old_resume = self.module.EntryRuntime.resume_after_restart

        async def trace_resume(runtime):
            resumed.append(runtime.config.name)
            await old_resume(runtime)

        async def fail_platform(*args):
            raise HomeAssistantError("simulated native switch platform setup failure")

        call = {"entry_id": entry.entry_id, **entry.runtime_data.config.as_dict(), "name": "Candidate"}
        call.pop("field_id")
        with (patch.object(switch_module, "async_setup_entry", fail_platform),
              patch.object(self.module.EntryRuntime, "resume_after_restart", trace_resume)):
            with self.assertRaisesRegex(HomeAssistantError, "reload_failed"):
                await self.hass.services.async_call(DOMAIN, "sync_field", call, blocking=True)
        self.assertEqual(resumed, [])
        self.assertEqual(dict(entry.data), original_config)
        self.assertEqual(entry.state, ConfigEntryState.SETUP_ERROR)
        self.assertFalse(hasattr(entry, "runtime_data"))
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        self.assertEqual(entry.runtime_data.config, self.module.parse_field_config(original_config))
        self.assertEqual(dict(entry.data), original_config)

    async def test_legacy_sync_admin_and_owned_domain(self):
        entry = await self.seed()
        await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        regular = await self.hass.auth.async_create_user("Regular", group_ids=[GROUP_ID_USER])
        admin = await self.hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
        original = dict(entry.data)
        call = {"entry_id": entry.entry_id, **entry.runtime_data.config.as_dict(), "name": "Not applied"}
        call.pop("field_id")
        with self.assertRaises(Unauthorized):
            await self.hass.services.async_call(DOMAIN, "sync_field", call, blocking=True,
                                                context=Context(user_id=regular.id))
        foreign = ConfigEntry(version=1, minor_version=1, domain="switch", title="Foreign", source="ignore",
                              data=original, options=None, unique_id=None, discovery_keys={}, subentries_data=[])
        await self.hass.config_entries.async_add(foreign)
        with self.assertRaisesRegex(ServiceValidationError, "not found"):
            await self.hass.services.async_call(DOMAIN, "sync_field", call | {"entry_id": foreign.entry_id},
                                                blocking=True, context=Context(user_id=admin.id))
        self.assertEqual(dict(entry.data), original)
        self.assertEqual(dict(foreign.data), original)

    async def test_entity_registration_failure_never_starts_runtime(self):
        from homeassistant.helpers.entity_platform import EntityPlatform
        add_entities = EntityPlatform.async_add_entities

        async def fail_ours(platform, *args, **kwargs):
            if platform.platform_name == DOMAIN:
                raise HomeAssistantError("simulated entity registration failure")
            return await add_entities(platform, *args, **kwargs)

        with patch.object(EntityPlatform, "async_add_entities", fail_ours):
            entry = await self.seed()
        self.assertEqual(entry.state, ConfigEntryState.SETUP_ERROR)
        self.assertFalse(hasattr(entry, "runtime_data"))
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))


    def record_fixture_outputs(self):
        commands = []
        targets = {"switch.fixture_w", "switch.fixture_e", "switch.fixture_p", "switch.fixture_new"}

        async def simulate(call):
            entity_id = call.data["entity_id"]
            self.assertIn(entity_id, targets)
            commands.append((call.service, entity_id))
            self.hass.states.async_set(entity_id, "on" if call.service == "turn_on" else "off")

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, simulate)
        return commands

    async def test_swallowed_entity_add_refuses_linked_reconfigure(self):
        await self.check_swallowed_entity_add("linked")

    async def test_swallowed_entity_add_refuses_partial_independent_reconfigure(self):
        await self.check_swallowed_entity_add("independent")

    async def test_swallowed_late_entity_add_cannot_use_registry_id_as_attachment(self):
        await self.check_swallowed_entity_add("independent", after_id=True)

    async def check_swallowed_entity_add(self, mode, *, after_id=False):
        from homeassistant.helpers.entity_platform import EntityPlatform, async_get_platforms

        entry = await self.seed()
        original_config = dict(entry.data)
        flow = self.hass.config_entries.flow
        draft = await flow.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        draft = await flow.async_configure(draft["flow_id"], {
            "name": "Candidate", "mode": mode, "shared_interval": 120, "shared_duration": 15,
        })
        draft = await flow.async_configure(draft["flow_id"], {"action": "old-a"})
        draft = await flow.async_configure(draft["flow_id"], {
            "name": "Remapped", "valve": "switch.fixture_new", "motor": "switch.fixture_p",
            "interval": 235, "duration": 24, "position": 2,
        })
        commands = self.record_fixture_outputs()
        resumed, rejected, attached = [], [], []
        real_resume = self.module.EntryRuntime.resume_after_restart
        real_add = EntityPlatform._async_add_entity

        async def trace_resume(runtime):
            resumed.append(runtime.config.name)
            await real_resume(runtime)

        switch_module = sys.modules[f"custom_components.{DOMAIN}.switch"]
        real_added = switch_module.ZoneSwitch.async_added_to_hass

        async def fail_one(platform, entity, *args, **kwargs):
            if (not after_id and platform.config_entry is entry
                    and entity.unique_id in ("legacy:field", "legacy:old-a")):
                rejected.append(entity.unique_id)
                raise HomeAssistantError("simulated swallowed inner irrigation registration failure")
            await real_add(platform, entity, *args, **kwargs)
            if platform.config_entry is entry and platform.entities.get(entity.entity_id) is entity:
                attached.append(entity.unique_id)

        async def fail_after_registry(entity):
            if after_id and entity.unique_id == "legacy:old-a":
                row = er.async_get(self.hass).async_get(entity.entity_id)
                self.assertIs(row, entity.registry_entry)
                self.assertEqual(row.config_entry_id, entry.entry_id)
                rejected.append(entity.unique_id)
                raise HomeAssistantError("simulated swallowed inner irrigation registration failure")
            await real_added(entity)

        with (patch.object(EntityPlatform, "_async_add_entity", fail_one),
              patch.object(switch_module.ZoneSwitch, "async_added_to_hass", fail_after_registry),
              patch.object(self.module.EntryRuntime, "resume_after_restart", trace_resume),
              self.assertLogs(level="ERROR") as logs):
            result = await flow.async_configure(draft["flow_id"], {"action": "save"})
        self.assertTrue(any("simulated swallowed inner irrigation registration failure" in line
                            for line in logs.output), logs.output)
        self.assertEqual(rejected, ["legacy:field" if mode == "linked" else "legacy:old-a"])
        self.assertEqual(attached, [] if mode == "linked" else ["legacy:old-b"])
        self.assertEqual((result.get("reason"), dict(entry.data), resumed, commands),
                         ("reload_failed", original_config, [], []))
        self.assertEqual(entry.title, "Legacy")
        self.assertEqual(entry.state, ConfigEntryState.SETUP_ERROR)
        self.assertFalse(hasattr(entry, "runtime_data"))
        self.assertFalse(any(p.config_entry is entry for p in async_get_platforms(self.hass, DOMAIN)))
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        self.assertEqual(entry.runtime_data.config, self.module.parse_field_config(original_config))
        self.assertEqual(dict(entry.data), original_config)
        self.assertEqual(commands, [])
        await self.hass.async_stop()  # Core's real final-write stage flushes ConfigEntries.
        saved_path = Path(self.hass.config.path(".storage", "core.config_entries"))
        saved = json.loads(await asyncio.to_thread(saved_path.read_bytes))
        row, = [row for row in saved["data"]["entries"] if row["entry_id"] == entry.entry_id]
        self.assertEqual((row["title"], row["data"]), ("Legacy", original_config))

    async def test_registry_disabled_switch_does_not_resume_linked_intent(self):
        await self.check_registry_disabled_switch("linked", "field")

    async def test_registry_disabled_switch_does_not_resume_independent_intent(self):
        await self.check_registry_disabled_switch("independent", "old-a")

    async def check_registry_disabled_switch(self, mode, suffix):
        from homeassistant.helpers.entity_platform import async_get_platforms
        from homeassistant.helpers.storage import Store

        commands = self.record_fixture_outputs()
        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        self.hass.config_entries.async_update_entry(entry, data=dict(entry.data) | {"mode": mode})
        row = er.async_get(self.hass).async_get_or_create(
            "switch", DOMAIN, f"legacy:{suffix}", config_entry=entry,
        )
        er.async_get(self.hass).async_update_entity(row.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
        store = Store(self.hass, 1, f"{DOMAIN}.legacy", atomic_writes=True)
        intent = {"enabled": True, "phase": "idle", "remaining": 0}
        data = {"field": intent} if mode == "linked" else {"zones": {suffix: intent}}
        await store.async_save(data)
        checkpoint = Path(store.path)
        before = await asyncio.to_thread(checkpoint.read_bytes)
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        runtime = entry.runtime_data
        platform, = [p for p in async_get_platforms(self.hass, DOMAIN) if p.config_entry is entry]
        self.assertNotIn(row.entity_id, platform.entities)
        status = runtime.snapshot() if mode == "linked" else runtime.zone_snapshot(suffix)
        self.assertFalse(status["enabled"])
        self.assertIsNone(runtime._linked_task)
        self.assertNotIn(suffix, runtime._zone_task)
        self.assertEqual(commands, [])
        self.assertEqual(await asyncio.to_thread(checkpoint.read_bytes), before)
        if mode == "independent":
            peer = runtime.zone_snapshot("old-b")["switch_entity_id"]
            self.assertIsNotNone(peer)
            self.assertIs(platform.entities[peer], runtime._entities["old-b"])

    async def test_live_registry_disable_drains_independent_switch(self):
        await self.check_live_switch_loss("independent")

    async def test_live_registry_disable_drains_linked_switch(self):
        await self.check_live_switch_loss("linked")

    async def test_live_registry_disable_drains_linked_independent_switch(self):
        await self.check_live_switch_loss("linked_independent")

    async def test_live_registry_remove_drains_linked_switch(self):
        await self.check_live_switch_loss("linked", remove=True)

    async def test_live_disabled_switch_retains_failed_closure_for_shutdown_retry(self):
        await self.check_live_switch_loss("independent", fail_off=True)

    async def test_live_registry_disable_revokes_start_queued_behind_stop(self):
        entry = await self.seed()
        runtime = entry.runtime_data
        owner = runtime._entities["old-b"]
        switch_id = owner.entity_id
        target = "switch.fixture_w"
        entered_on = asyncio.Event()
        entered_off = asyncio.Event()
        release_off = asyncio.Event()
        queued = asyncio.Event()
        commands = []

        async def simulate(call):
            self.assertEqual(call.data["entity_id"], target)
            commands.append(call.service)
            if call.service == "turn_on":
                self.hass.states.async_set(target, "on")
                entered_on.set()
            else:
                entered_off.set()
                await release_off.wait()
                self.hass.states.async_set(target, "off")

        async def start():
            queued.set()
            await owner.async_turn_on()

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, simulate)
        await owner.async_turn_on()
        await asyncio.wait_for(entered_on.wait(), 5)
        stop = asyncio.create_task(owner.async_turn_off())
        start_again = None
        try:
            await asyncio.wait_for(entered_off.wait(), 5)
            start_again = asyncio.create_task(start())
            await asyncio.wait_for(queued.wait(), 5)
            self.assertFalse(start_again.done())
            er.async_get(self.hass).async_update_entity(switch_id, disabled_by=er.RegistryEntryDisabler.USER)
            async with asyncio.timeout(5):
                while switch_id in owner.platform.entities or self.hass.states.get(switch_id) is not None:
                    await asyncio.sleep(0.01)
        finally:
            release_off.set()
            if start_again is not None:
                outcomes = await asyncio.wait_for(asyncio.gather(stop, start_again, return_exceptions=True), 5)
            else:
                await asyncio.wait_for(stop, 5)
            await runtime.shutdown()
        self.assertIsNone(outcomes[0])
        self.assertIsInstance(outcomes[1], HomeAssistantError)
        self.assertEqual(commands, ["turn_on", "turn_off"])
        self.assertEqual(self.hass.states.get(target).state, "off")

    async def check_live_switch_loss(self, mode, *, remove=False, fail_off=False):
        from homeassistant.helpers.entity_platform import async_get_platforms

        async def until(condition, message):
            try:
                async with asyncio.timeout(5):
                    while not condition():
                        await asyncio.sleep(0.01)
            except TimeoutError:
                self.fail(message)

        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        west, east = ZONES
        independent = mode == "independent"
        self.hass.config_entries.async_update_entry(entry, data=dict(entry.data) | {
            "mode": mode, "zones": [west | {"interval": 0, "duration": 1}, east],
            "shared_interval": 0, "shared_duration": 1,
        })
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        runtime = entry.runtime_data
        platform, = [p for p in async_get_platforms(self.hass, DOMAIN) if p.config_entry is entry]
        registry = er.async_get(self.hass)
        switch_id = registry.async_get_entity_id("switch", DOMAIN, "legacy:old-b" if independent else "legacy:field")
        peer_id = registry.async_get_entity_id("switch", DOMAIN, "legacy:old-a") if independent else None
        status = (lambda: runtime.zone_snapshot("old-b")) if independent else runtime.snapshot
        commands = []
        entered_on = asyncio.Event()
        release_on = asyncio.Event()
        allow_off = not fail_off

        async def simulate(call):
            target = call.data["entity_id"]
            commands.append((call.service, target))
            if call.service == "turn_on" and target == west["valve"] and not entered_on.is_set():
                entered_on.set()
                await release_on.wait()
            if call.service == "turn_off" and target == west["valve"] and not allow_off:
                return
            self.hass.states.async_set(target, "on" if call.service == "turn_on" else "off")

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, simulate)

        async def cleanup():
            nonlocal allow_off
            release_on.set()
            allow_off = True
            try:
                await runtime.shutdown()
            except HomeAssistantError:
                # The first drain may have joined the deliberately failed OFF.
                await runtime.shutdown()

        self.addAsyncCleanup(cleanup)
        if peer_id is not None:
            await platform.entities[peer_id].async_turn_on()
            await until(lambda: self.hass.states.get(east["motor"]).state == "on", "peer did not start")
        await platform.entities[switch_id].async_turn_on()
        await asyncio.wait_for(entered_on.wait(), 5)
        self.assertEqual(self.hass.states.get(west["valve"]).state, "off")
        if remove:
            registry.async_remove(switch_id)
        else:
            registry.async_update_entity(switch_id, disabled_by=er.RegistryEntryDisabler.USER)
        try:
            await until(lambda: switch_id not in platform.entities and self.hass.states.get(switch_id) is None,
                        "Core did not remove the switch")
            pending = status()
        finally:
            release_on.set()

        def lost_commands():
            return [event for event in commands if not independent or event[1] == west["valve"]]

        runtime_module = sys.modules[f"custom_components.{DOMAIN}.field_runtime"]
        with patch.object(runtime_module, "VALVE_OFF_TIMEOUT", 0.1):
            await until(lambda: sum(service == "turn_on" for service, _ in lost_commands()) > 1
                        or status()["phase"] == "error"
                        or (not status()["enabled"] and not status()["closure_unconfirmed"]),
                        "worker neither stopped nor exposed a retry")
        self.assertEqual(lost_commands(), [("turn_on", west["valve"]), ("turn_off", west["valve"])])
        self.assertEqual((pending["switch_entity_id"], pending["enabled"], pending["closure_unconfirmed"]),
                         (None, False, True))
        self.assertEqual((status()["switch_entity_id"], status()["enabled"], status()["closure_unconfirmed"]),
                         (None, False, fail_off))
        if peer_id is not None:
            self.assertEqual(runtime.zone_snapshot("old-a")["switch_entity_id"], peer_id)
            self.assertTrue(runtime.zone_snapshot("old-a")["enabled"])
            self.assertEqual(self.hass.states.get(east["motor"]).state, "on")
            self.assertNotIn(("turn_off", east["motor"]), commands)
        if fail_off:
            self.assertEqual(status()["phase"], "error")
            self.assertEqual(self.hass.states.get(west["valve"]).state, "on")
            with (patch.object(runtime_module, "VALVE_OFF_TIMEOUT", 0.1),
                  self.assertLogs(f"custom_components.{DOMAIN}", level="ERROR")):
                self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
            self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
            self.assertIs(entry.runtime_data, runtime)
            allow_off = True
            await self.hass.services.async_call(DOMAIN, "retry_shutdown", {"entry_id": entry.entry_id}, blocking=True)
            self.assertTrue(runtime.shutdown_confirmed)
            self.assertFalse(status()["closure_unconfirmed"])
            self.assertEqual(self.hass.states.get(west["valve"]).state, "off")
            self.assertEqual([event for event in lost_commands() if event[0] == "turn_on"],
                             [("turn_on", west["valve"])])
            return
        self.assertEqual(self.hass.states.get(west["valve"]).state, "off")
        if not remove:
            registry.async_update_entity(switch_id, disabled_by=None)
        # Core normally coalesces entity re-enables into a delayed entry reload.
        # Run the real entry reload now rather than waiting out that delay.
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        self.assertIsNot(entry.runtime_data, runtime)
        await self.hass.async_block_till_done()
        new_runtime = entry.runtime_data
        reattached = (new_runtime.zone_snapshot("old-b") if independent else new_runtime.snapshot())
        self.assertIsNotNone(reattached["switch_entity_id"])
        self.assertFalse(reattached["enabled"])
        self.assertEqual([event for event in lost_commands() if event[0] == "turn_on"],
                         [("turn_on", west["valve"])])

    async def test_disabled_switch_keeps_boot_recovery_until_feedback_is_off(self):
        from homeassistant.helpers.storage import Store

        commands = self.record_fixture_outputs()
        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        registry = er.async_get(self.hass)
        switch_id = registry.async_get_entity_id("switch", DOMAIN, "legacy:old-a")
        registry.async_update_entity(switch_id, disabled_by=er.RegistryEntryDisabler.USER)
        store = Store(self.hass, 1, f"{DOMAIN}.legacy", atomic_writes=True)
        await store.async_save({"zones": {"old-a": {
            "enabled": True, "phase": "watering", "remaining": 3, "touched": True,
        }}})
        self.hass.states.async_set("switch.fixture_p", "on")
        checkpoint = Path(store.path)
        before = await asyncio.to_thread(checkpoint.read_bytes)
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        runtime = entry.runtime_data
        status = runtime.zone_snapshot("old-a")
        self.assertEqual((status["enabled"], status["phase"], status["switch_entity_id"]),
                         (False, "error", None))
        self.assertEqual(await asyncio.to_thread(checkpoint.read_bytes), before)
        with self.assertLogs(f"custom_components.{DOMAIN}", level="ERROR"):
            self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        self.assertIs(entry.runtime_data, runtime)
        saved = json.loads(await asyncio.to_thread(checkpoint.read_bytes))["data"]["zones"]["old-a"]
        self.assertTrue(saved["touched"])
        self.assertEqual(saved["phase"], "error")
        self.assertEqual(commands, [])  # Cold recovery needs OFF feedback, not guessed actuation.
        self.hass.states.async_set("switch.fixture_p", "off")
        await self.hass.services.async_call(DOMAIN, "retry_shutdown", {"entry_id": entry.entry_id}, blocking=True)
        self.assertTrue(runtime.shutdown_confirmed)
        self.assertEqual(commands, [])

    async def test_failed_unload_can_replace_permanently_lost_motor_after_isolation(self):
        await self.check_isolated_motor_recovery("switch.fixture_new")

    async def test_failed_unload_can_clear_permanently_lost_optional_motor_after_isolation(self):
        await self.check_isolated_motor_recovery(None)

    async def check_isolated_motor_recovery(self, replacement):
        from homeassistant.helpers.storage import Store

        commands = self.record_fixture_outputs()
        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        old_store = Store(self.hass, 1, f"{DOMAIN}.legacy", atomic_writes=True)
        await old_store.async_save({"zones": {"old-a": {"phase": "watering", "touched": True}}})
        self.hass.states.async_set("switch.fixture_p", "unavailable")
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        if replacement is not None:
            with self.assertLogs(f"custom_components.{DOMAIN}", level="ERROR"):
                self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
            self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        else:
            self.assertEqual(entry.state, ConfigEntryState.LOADED)
        old = entry.runtime_data
        before = dict(entry.data)
        flow = self.hass.config_entries.flow

        async def draft():
            f = await flow.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
            self.assertEqual(f.get("step_id"), "reconfigure", f)
            fid = f["flow_id"]
            await flow.async_configure(fid, {"name": "Legacy", "mode": "independent",
                                            "shared_interval": 222, "shared_duration": 22})
            await flow.async_configure(fid, {"action": "old-a"})
            zone = {"name": "East", "valve": "switch.fixture_e", "interval": 234,
                    "duration": 23, "position": 1}
            if replacement is not None:
                zone["motor"] = replacement
            await flow.async_configure(fid, zone)
            f = await flow.async_configure(fid, {"action": "save"})
            self.assertEqual(f.get("step_id"), "replace_isolated_outputs", f)
            self.assertEqual(f["description_placeholders"]["outputs"], "switch.fixture_p")
            return fid

        fid = await draft()
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        old_bytes = Path(old_store.path).read_bytes()
        self.assertTrue(json.loads(old_bytes)["data"]["zones"]["old-a"]["touched"])
        result = await flow.async_configure(fid, {"isolated": False})
        self.assertEqual(result.get("reason"), "isolation_not_confirmed", result)
        self.assertEqual(dict(entry.data), before)
        if replacement is not None:
            fid = await draft()
            self.hass.states.async_set(replacement, "on")
            result = await flow.async_configure(fid, {"isolated": True})
            self.assertEqual(result.get("reason"), "replacement_not_safe", result)
            self.assertEqual(dict(entry.data), before)
            self.hass.states.async_set(replacement, "off")
        fid = await draft()
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("reason"), "replacement_saved_restart", result)
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        self.assertFalse(old.ready)
        self.assertEqual(entry.data["zones"][0]["motor"], replacement)
        self.assertEqual(Path(old_store.path).read_bytes(), old_bytes)
        self.assertEqual(commands, [])
        with self.assertRaisesRegex(HomeAssistantError, "Replacement saved"):
            await self.hass.services.async_call(DOMAIN, "retry_shutdown", {"entry_id": entry.entry_id}, blocking=True)
        self.assertEqual(commands, [])
        await self.hass.async_stop()

        # Start a fresh native Core from the same on-disk ConfigEntries and checkpoint.
        root = self.hass.config.config_dir
        new_hass = HomeAssistant(root)
        self.addAsyncCleanup(new_hass.async_stop)
        frame.async_setup(new_hass)
        loader.async_setup(new_hass)
        new_hass.config_entries = ConfigEntries(new_hass, {})
        await new_hass.config_entries.async_initialize()
        dr.async_setup(new_hass)
        await dr.async_load(new_hass)
        await er.async_load(new_hass)
        new_hass.auth = await auth_manager_from_config(new_hass, [{"type": "homeassistant"}], [])
        from types import SimpleNamespace
        from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_YAML
        from homeassistant.helpers import translation
        translation.async_setup(new_hass)
        new_hass.data[LOVELACE_DATA] = SimpleNamespace(resource_mode=MODE_YAML)
        new_hass.config.skip_pip = True
        new_hass.config.components.update(("frontend", "http"))

        async def record(call):
            commands.append((call.service, call.data["entity_id"]))

        for service in ("turn_on", "turn_off"):
            new_hass.services.async_register("switch", service, record)
        for target in ("switch.fixture_e", "switch.fixture_w", "switch.fixture_new"):
            new_hass.states.async_set(target, "off")
        new_hass.states.async_set("switch.fixture_p", "unavailable")
        self.assertTrue(await async_setup_component(new_hass, DOMAIN, {}))
        await new_hass.async_start()
        restored = new_hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(restored.state, ConfigEntryState.LOADED)
        self.assertEqual(restored.runtime_data.config.zones[0].motor, replacement)
        self.assertFalse(restored.runtime_data.zone_snapshot("old-a")["enabled"])
        self.assertEqual(commands, [])
        reopened = await new_hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": restored.entry_id},
        )
        self.assertEqual(reopened.get("step_id"), "reconfigure")
        native_flow = new_hass.config_entries.flow
        fid = reopened["flow_id"]
        await native_flow.async_configure(fid, {"name": "Legacy", "mode": "independent",
                                               "shared_interval": 222, "shared_duration": 22})
        zone_form = await native_flow.async_configure(fid, {"action": "old-a"})
        motor, = (key for key in zone_form["data_schema"].schema if str(key) == "motor")
        self.assertEqual((motor.description or {}).get("suggested_value"), replacement)

    async def test_bad_startup_checkpoint_is_not_cleared_by_setup_rollback(self):
        from homeassistant.helpers.storage import Store
        key = f"{DOMAIN}.legacy"
        store = Store(self.hass, 1, key, atomic_writes=True)
        await store.async_save({"zones": {"old-a": {"enabled": True, "phase": "watering", "remaining": "bad"}}})
        checkpoint = Path(store.path)
        before = await asyncio.to_thread(checkpoint.read_bytes)
        entry = await self.seed()
        self.assertEqual(entry.state, ConfigEntryState.SETUP_ERROR)
        self.assertFalse(hasattr(entry, "runtime_data"))
        self.assertEqual(await asyncio.to_thread(checkpoint.read_bytes), before)


    async def test_core_removal_retains_failed_closure_for_admin_retry(self):
        entry = await self.seed()
        runtime = entry.runtime_data
        attempts = []
        real_shutdown = runtime.shutdown

        async def fail_once():
            attempts.append(runtime.config.field_id)
            if len(attempts) == 1:
                raise HomeAssistantError("simulated unconfirmed shutdown")
            await real_shutdown()

        with patch.object(runtime, "shutdown", fail_once):
            self.assertEqual(await self.hass.config_entries.async_remove(entry.entry_id), {"require_restart": True})
            self.assertIsNone(self.hass.config_entries.async_get_entry(entry.entry_id))
            admin = await self.hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
            await self.hass.services.async_call(DOMAIN, "retry_shutdown", {"entry_id": entry.entry_id},
                                                context=Context(user_id=admin.id), blocking=True)
        self.assertEqual(attempts, ["legacy", "legacy"])
        self.assertTrue(runtime.shutdown_confirmed)


    async def _exercise_held_motor_on(self, *, valve_loss, report_early_off=True):
        entry = await self.seed()
        admin = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        await self.hass.services.async_call(DOMAIN, "sync_field", {
            "entry_id": entry.entry_id, "name": "Legacy", "mode": "independent",
            "zones": [ZONES[1] | {"duration": 30 if valve_loss else 1}],
        }, context=Context(user_id=admin.id), blocking=True)
        runtime = entry.runtime_data
        control = runtime._entities["old-a"]
        valve, motor = ZONES[1]["valve"], ZONES[1]["motor"]
        on_entered, release_on = asyncio.Event(), asyncio.Event()
        early_off, post_on_off = asyncio.Event(), asyncio.Event()
        release_final_report = asyncio.Event()
        commands = []

        async def simulate(call):
            target = call.data["entity_id"]
            commands.append((call.service, target))
            if call.service == "turn_on":
                self.hass.states.async_set(target, "on")
                if target == motor:
                    on_entered.set()
                    await release_on.wait()
                    # A provider can still publish ON before its admitted call returns.
                    self.hass.states.async_set(target, "on")
            else:
                if target == motor:
                    if not release_on.is_set():
                        if report_early_off:
                            self.hass.states.async_set(motor, "off")
                        early_off.set()
                        return
                    post_on_off.set()
                    await release_final_report.wait()
                self.hass.states.async_set(target, "off")

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, simulate)

        await control.async_turn_on()
        try:
            await asyncio.wait_for(on_entered.wait(), 2)
            if valve_loss:
                # Capture the unavailable event, not merely the restored current state.
                self.hass.states.async_set(valve, "unavailable")
                self.hass.states.async_set(valve, "on")
            try:
                await asyncio.wait_for(early_off.wait(), 1.8)
            except TimeoutError:
                self.fail(f"No protective OFF entered with motor ON ACK held: {commands}")
            self.assertEqual(self.hass.states.get(motor).state, "off" if report_early_off else "on")
            self.assertIn(motor, runtime._owned["old-a"])
            self.assertIn(motor, runtime._claims)
            self.assertNotIn(("turn_off", valve), commands)
            with self.assertRaises(HomeAssistantError):
                await control.async_turn_on()

            release_on.set()
            try:
                await asyncio.wait_for(post_on_off.wait(), 2)
            except TimeoutError:
                self.fail(f"Post-ON OFF waited on pre-ACK telemetry: {commands}")
            self.assertEqual(self.hass.states.get(motor).state, "on")
            self.assertIn(motor, runtime._owned["old-a"])
            self.assertIn(motor, runtime._claims)
            self.assertNotIn(("turn_off", valve), commands)
            with self.assertRaises(HomeAssistantError):
                await control.async_turn_on()
        finally:
            release_on.set()
            release_final_report.set()
            if early_off.is_set() and not post_on_off.is_set():
                self.hass.states.async_set(motor, "off")
            await asyncio.wait_for(control.async_turn_off(), 3)
        self.assertEqual(commands, [("turn_on", valve), ("turn_on", motor),
                                    ("turn_off", motor), ("turn_off", motor), ("turn_off", valve)])
        self.assertEqual(self.hass.states.get(motor).state, "off")
        self.assertEqual(self.hass.states.get(valve).state, "off")
        self.assertNotIn(motor, runtime._claims)

    async def test_deadline_dispatches_off_during_held_motor_on(self):
        await self._exercise_held_motor_on(valve_loss=False)

    async def test_valve_loss_dispatches_off_during_held_motor_on(self):
        await self._exercise_held_motor_on(valve_loss=True)

    async def test_missing_early_off_report_cannot_delay_post_on_off(self):
        await self._exercise_held_motor_on(valve_loss=True, report_early_off=False)

    async def _new_empty_field(self):
        flows = self.hass.config_entries.flow
        form = await flows.async_init(DOMAIN, context={"source": "user"})
        return (await flows.async_configure(form["flow_id"], {"name": "Other"}))["result"]

    async def _sync_one_output(self, entry, target, context):
        await self.hass.services.async_call(DOMAIN, "sync_field", {
            "entry_id": entry.entry_id, "name": entry.title, "mode": "independent",
            "zones": [ZONES[0] | {"valve": target}],
        }, context=context, blocking=True)

    async def test_renamed_registry_row_keeps_removed_owner_lease(self):
        old = await self.seed()
        new = await self._new_empty_field()
        admin = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        context = Context(user_id=admin.id)
        original, renamed = ZONES[0]["valve"], "switch.fixture_renamed"
        registry = er.async_get(self.hass)
        row_id = registry.async_get(original).id
        commands = self.record_fixture_outputs()
        runtime = old.runtime_data
        await runtime._entities["old-b"].async_turn_on()
        async with asyncio.timeout(2):
            while runtime.zone_snapshot("old-b")["phase"] != "watering":
                await asyncio.sleep(0.005)

        registry.async_update_entity(original, new_entity_id=renamed)
        self.hass.states.async_remove(original)
        self.hass.states.async_set(renamed, "off")
        self.assertEqual(registry.async_get(renamed).id, row_id)
        await self.hass.config_entries.async_remove(old.entry_id)
        try:
            self.assertIsNone(self.hass.config_entries.async_get_entry(old.entry_id))
            self.assertTrue(runtime.zone_snapshot("old-b")["closure_unconfirmed"])
            self.assertIn(original, runtime._claims)
            with self.assertRaises(HomeAssistantError):
                await self._sync_one_output(new, renamed, context)
            self.assertEqual(new.data["zones"], [])
            self.assertEqual(commands, [("turn_on", original)])
        finally:
            # Restore the exact name and row; shutdown must never follow the
            # rename or treat the report at the new address as closure.
            registry.async_update_entity(renamed, new_entity_id=original)
            self.hass.states.async_remove(renamed)
            self.hass.states.async_set(original, "on")
            await self.hass.services.async_call(DOMAIN, "retry_shutdown", {"entry_id": old.entry_id},
                                                context=context, blocking=True)
        self.assertNotIn(original, runtime._claims)
        self.assertEqual(commands, [("turn_on", original), ("turn_off", original)])
        await self._sync_one_output(new, original, context)
        self.assertEqual(new.data["zones"], [ZONES[0]])

    async def test_pending_candidate_reserves_row_across_registry_rename(self):
        first = await self._new_empty_field()
        second = await self._new_empty_field()
        admin = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        context = Context(user_id=admin.id)
        original, renamed = "switch.fixture_new", "switch.fixture_renamed"
        registry = er.async_get(self.hass)
        row_id = registry.async_get(original).id
        entered, release = asyncio.Event(), asyncio.Event()
        reload_entry = self.hass.config_entries.async_reload

        async def hold_first(entry_id):
            if entry_id == first.entry_id:
                entered.set()
                await release.wait()
            return await reload_entry(entry_id)

        with patch.object(self.hass.config_entries, "async_reload", hold_first):
            save = asyncio.create_task(self._sync_one_output(first, original, context))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                registry.async_update_entity(original, new_entity_id=renamed)
                self.hass.states.async_remove(original)
                self.hass.states.async_set(renamed, "off")
                self.assertEqual(registry.async_get(renamed).id, row_id)
                with self.assertRaises(HomeAssistantError):
                    await self._sync_one_output(second, renamed, context)
                self.assertEqual(second.data["zones"], [])
            finally:
                registry.async_update_entity(renamed, new_entity_id=original)
                self.hass.states.async_remove(renamed)
                self.hass.states.async_set(original, "off")
                release.set()
                await asyncio.wait_for(save, 4)
        self.assertEqual(first.data["zones"], [ZONES[0] | {"valve": original}])

    async def _exercise_feedback_loss_during_active_stop(self, *, linked):
        entry = await self.seed()
        if linked:
            admin = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
            await self.hass.services.async_call(DOMAIN, "sync_field", {
                "entry_id": entry.entry_id, "name": "Legacy", "mode": "linked", "zones": [ZONES[0]],
                "shared_interval": 222, "shared_duration": 22,
            }, context=Context(user_id=admin.id), blocking=True)
        runtime = entry.runtime_data
        control = runtime._entities["__field__" if linked else "old-b"]
        target = ZONES[0]["valve"]
        commands = self.record_fixture_outputs()

        def row(data):
            return data["field"] if linked else data["zones"]["old-b"]

        def status():
            return runtime.snapshot() if linked else runtime.zone_snapshot("old-b")

        await control.async_turn_on()
        self.addAsyncCleanup(control.async_turn_off)
        async with asyncio.timeout(2):
            while status()["phase"] != "watering":
                await asyncio.sleep(0.005)
        entered, release = asyncio.Event(), asyncio.Event()
        save = runtime.store.async_save

        async def hold_idle(data):
            if row(data)["phase"] == "idle":
                entered.set()
                await release.wait()
            await save(data)

        try:
            with patch.object(runtime.store, "async_save", hold_idle):
                stop = asyncio.create_task(control.async_turn_off())
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    self.assertEqual(self.hass.states.get(target).state, "off")
                    self.hass.states.async_set(target, "unavailable")
                finally:
                    release.set()
                with self.assertRaises(HomeAssistantError):
                    await asyncio.wait_for(stop, 3)
            self.assertIn(target, runtime._claims)
            self.assertTrue(status()["closure_unconfirmed"])
            self.assertEqual(status()["phase"], "error")
            checkpoint = Path(runtime.store.path).read_bytes()
            self.assertFalse(row(json.loads(checkpoint)["data"])["enabled"])
            self.assertEqual(row(json.loads(checkpoint)["data"])["phase"], "error")
            self.hass.states.async_set(target, "off")
            with self.assertRaises(HomeAssistantError):
                await control.async_turn_on()
            self.assertEqual(Path(runtime.store.path).read_bytes(), checkpoint)
        finally:
            self.hass.states.async_set(target, "off")
            await control.async_turn_off()
        self.assertEqual(commands, [("turn_on", target), ("turn_off", target), ("turn_off", target)])
        self.assertNotIn(target, runtime._claims)

    async def test_independent_stop_revalidates_after_verified_idle_save(self):
        await self._exercise_feedback_loss_during_active_stop(linked=False)

    async def test_linked_stop_revalidates_after_verified_idle_save(self):
        await self._exercise_feedback_loss_during_active_stop(linked=True)

    async def test_linked_stop_never_reacquires_released_west_output(self):
        entry = await self.seed()
        admin = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        await self.hass.services.async_call(DOMAIN, "sync_field", {
            "entry_id": entry.entry_id, "name": "Legacy", "mode": "linked_independent",
            "zones": [ZONES[0] | {"duration": 1, "interval": 0},
                      ZONES[1] | {"duration": 30, "interval": 0}],
            "shared_duration": 1, "shared_interval": 0,
        }, context=Context(user_id=admin.id), blocking=True)
        runtime = entry.runtime_data
        control = runtime._entities["__field__"]
        west, east, motor = ZONES[0]["valve"], ZONES[1]["valve"], ZONES[1]["motor"]
        commands = self.record_fixture_outputs()
        await control.async_turn_on()
        try:
            async with asyncio.timeout(4):
                while runtime.phase != "watering" or runtime.current_zone_id != "old-a":
                    await asyncio.sleep(0.005)
            expected = [("turn_on", west), ("turn_off", west), ("turn_on", east), ("turn_on", motor)]
            self.assertEqual(commands, expected)
            self.assertFalse(runtime._owned["old-b"])
            self.assertIn(west, runtime._claims)  # A run reservation is not OFF authority.
            self.assertEqual(self.hass.states.get(west).state, "off")
            self.hass.states.async_set(west, "on")  # External actor on the same native output.
            refused = []
            for _ in range(2):
                try:
                    await asyncio.wait_for(control.async_turn_off(), 4)
                except HomeAssistantError:
                    refused.append(True)
                else:
                    refused.append(False)
            self.assertEqual(commands, expected + [("turn_off", motor), ("turn_off", east)])
            self.assertEqual(self.hass.states.get(west).state, "on")
            self.assertEqual(refused, [False, False])
            self.assertFalse(runtime.snapshot()["closure_unconfirmed"])
            self.assertNotIn(west, runtime._claims)
        finally:
            self.hass.states.async_set(west, "off")
            await asyncio.wait_for(control.async_turn_off(), 4)

    async def test_linked_stop_retries_only_current_pump_after_idle_store_raises(self):
        entry = await self.seed()
        admin = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        await self.hass.services.async_call(DOMAIN, "sync_field", {
            "entry_id": entry.entry_id, "name": "Legacy", "mode": "linked_independent",
            "zones": [ZONES[0] | {"duration": 1, "interval": 0},
                      ZONES[1] | {"duration": 30, "interval": 0}],
            "shared_duration": 1, "shared_interval": 0,
        }, context=Context(user_id=admin.id), blocking=True)
        runtime = entry.runtime_data
        control = runtime._entities["__field__"]
        west, east, motor = ZONES[0]["valve"], ZONES[1]["valve"], ZONES[1]["motor"]
        commands = self.record_fixture_outputs()
        storage = Path(runtime.store.path)
        save = runtime.store.async_save
        idle_entered, release_idle, release_off = asyncio.Event(), asyncio.Event(), asyncio.Event()
        retry_first = asyncio.get_running_loop().create_future()
        retry_saves = []

        async def fail_idle(data):
            if data["field"]["phase"] == "idle":
                idle_entered.set()
                await release_idle.wait()
                raise OSError("injected idle save error before underlying write")
            await save(data)

        async def retry_off(call):
            target = call.data["entity_id"]
            commands.append((call.service, target))
            if not retry_first.done():
                retry_first.set_result((call.service, target))
            await release_off.wait()
            self.hass.states.async_set(target, "off")

        async def observe_retry_save(data):
            if not retry_first.done():
                retry_first.set_result(("save", data["field"]["phase"]))
            retry_saves.append((data["field"], self.hass.states.get(motor).state))
            await save(data)

        await control.async_turn_on()
        try:
            async with asyncio.timeout(4):
                while runtime.phase != "watering" or runtime.current_zone_id != "old-a":
                    await asyncio.sleep(0.005)
            expected = [("turn_on", west), ("turn_off", west), ("turn_on", east), ("turn_on", motor)]
            self.assertEqual(commands, expected)
            self.assertFalse(runtime._owned["old-b"])
            self.hass.states.async_set(west, "on")
            expected += [("turn_off", motor), ("turn_off", east)]
            with patch.object(runtime.store, "async_save", fail_idle):
                stop = asyncio.create_task(control.async_turn_off())
                try:
                    await asyncio.wait_for(idle_entered.wait(), 3)
                    self.assertEqual(commands, expected)
                    self.assertEqual(self.hass.states.get(motor).state, "off")
                    self.assertEqual(self.hass.states.get(east).state, "off")
                    checkpoint = storage.read_bytes()
                    self.assertNotEqual(json.loads(checkpoint)["data"]["field"]["phase"], "idle")
                    self.hass.states.async_set(motor, "on")
                finally:
                    release_idle.set()
                    with self.assertRaisesRegex(HomeAssistantError, "灌溉狀態寫入未確認"):
                        await asyncio.wait_for(stop, 4)
            self.assertEqual(storage.read_bytes(), checkpoint)
            failed = self.hass.states.get(control.entity_id).attributes
            owned = {zone: set(targets) for zone, targets in runtime._owned.items()}
            self.hass.services.async_register("switch", "turn_off", retry_off)
            with patch.object(runtime.store, "async_save", observe_retry_save):
                retry = asyncio.create_task(control.async_turn_off())
                try:
                    self.assertEqual(await asyncio.wait_for(asyncio.shield(retry_first), 3), ("turn_off", motor))
                    self.assertFalse(retry.done())
                    self.assertEqual(self.hass.states.get(motor).state, "on")
                    self.assertEqual(storage.read_bytes(), checkpoint)
                    self.assertEqual(retry_saves, [])
                    self.assertEqual(owned, {"old-b": set(), "old-a": {motor}})
                    self.assertEqual((failed["enabled"], failed["phase"], failed["closure_unconfirmed"],
                                      failed["persistence_unconfirmed"]), (False, "error", True, True))
                finally:
                    release_off.set()
                    await asyncio.wait_for(retry, 4)
            self.assertEqual(commands, expected + [("turn_off", motor)])
            self.assertEqual(self.hass.states.get(west).state, "on")
            self.assertEqual(self.hass.states.get(east).state, "off")
            self.assertEqual(self.hass.states.get(motor).state, "off")
            idle = {"enabled": False, "phase": "idle", "remaining": 0, "touched": False, "current_zone_id": None}
            self.assertEqual(retry_saves, [(idle, "off")])
            self.assertEqual(json.loads(storage.read_bytes())["data"], {"field": idle})
            settled = self.hass.states.get(control.entity_id).attributes
            self.assertEqual((settled["enabled"], settled["phase"], settled["closure_unconfirmed"],
                              settled["persistence_unconfirmed"]), (False, "idle", False, False))
        finally:
            self.hass.states.async_set(motor, "off")
            self.hass.states.async_set(west, "off")
            await asyncio.wait_for(control.async_turn_off(), 4)

    async def _exercise_native_draft_selection(self, *, drift):
        entry = await self.seed()
        baseline = dict(entry.data), dict(entry.options), entry.title
        commands = self.record_fixture_outputs()
        flows = self.hass.config_entries.flow
        form = await flows.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        fid = form["flow_id"]
        form = await flows.async_configure(fid, {"name": "Changed", "mode": "independent",
                                               "shared_interval": 222, "shared_duration": 22})
        self.assertEqual(form["step_id"], "zones")
        self.assertEqual((await flows.async_configure(fid, {"action": "old-b"}))["step_id"], "zone")
        target = "switch.fixture_new"
        payload = {"name": "West", "valve": target, "interval": 123, "duration": 12, "position": 1}
        if drift == "echo":
            error = await flows.async_configure(fid, payload | {"duration": 12.5})
            self.assertEqual(error["errors"], {"base": "invalid_zone"})
        else:
            self.assertEqual((await flows.async_configure(fid, payload))["step_id"], "zones")

        registry = er.async_get(self.hass)
        old = registry.async_get(target)

        def change_registry():
            registry.async_remove(target)
            self.hass.states.async_remove(target)
            if drift != "deletion":
                new = registry.async_get_or_create("switch", "fixture", "unselected_replacement",
                                                   suggested_object_id="fixture_new")
                self.assertEqual(new.entity_id, target)
                self.assertNotEqual(new.id, old.id)
                self.hass.states.async_set(target, "off")

        if drift == "setup_lock":
            async with entry.setup_lock:
                task = asyncio.create_task(flows.async_configure(fid, {"action": "save"}))
                async with asyncio.timeout(2):
                    while entry.entry_id not in self.hass.data[DOMAIN]["reload_candidates"]:
                        await asyncio.sleep(0.005)
                change_registry()
            result = await asyncio.wait_for(task, 4)
        else:
            change_registry()
            if drift == "echo":
                result = await flows.async_configure(fid, payload)
                # Baseline accepts the hidden replacement; expose its actual
                # final Save instead of failing just on the step transition.
                if result["step_id"] == "zones":
                    result = await flows.async_configure(fid, {"action": "save"})
            else:
                result = await flows.async_configure(fid, {"action": "save"})

        self.assertNotEqual(result.get("reason"), "reconfigure_successful", result)
        self.assertEqual((dict(entry.data), dict(entry.options), entry.title), baseline)
        self.assertEqual(commands, [])

    async def test_native_draft_rejects_replacement_after_zone_selection(self):
        await self._exercise_native_draft_selection(drift="replacement")

    async def test_native_draft_rejects_replacement_of_echoed_selection(self):
        await self._exercise_native_draft_selection(drift="echo")

    async def test_native_draft_rejects_deletion_after_zone_selection(self):
        await self._exercise_native_draft_selection(drift="deletion")

    async def test_native_draft_rejects_replacement_during_setup_lock_wait(self):
        await self._exercise_native_draft_selection(drift="setup_lock")

    async def test_options_flow_saves_fault_notification_settings(self):
        entry = await self.seed()
        self.assertTrue(entry.supports_options)
        flow = self.hass.config_entries.options
        form = await flow.async_init(entry.entry_id, context={"source": "user"})
        self.assertEqual(form["type"], "form")
        self.assertEqual(form["step_id"], "init")
        result = await flow.async_configure(form["flow_id"], {
            "fault_notify_enabled": True,
            "fault_notify_service": "notify.notify",
            "fault_notify_template": "灌溉故障：{{ reason }}",
        })
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(entry.options["fault_notify_enabled"], True)
        self.assertEqual(entry.options["fault_notify_service"], "notify.notify")
        self.assertEqual(entry.options["fault_notify_template"], "灌溉故障：{{ reason }}")

    async def test_options_flow_rejects_own_domain_service(self):
        entry = await self.seed()
        flow = self.hass.config_entries.options
        form = await flow.async_init(entry.entry_id, context={"source": "user"})
        result = await flow.async_configure(form["flow_id"], {
            "fault_notify_enabled": True,
            "fault_notify_service": "uninus_irrigation_control.sync_field",
            "fault_notify_template": "T",
        })
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"]["base"], "own_domain_service")
        # The rejected save must leave the seeded options untouched.
        self.assertEqual(dict(entry.options), {"keep": "options"})

    async def test_options_flow_save_omitted_service_defaults_empty(self):
        entry = await self.seed()
        flow = self.hass.config_entries.options
        form = await flow.async_init(entry.entry_id, context={"source": "user"})
        # The service key is omitted entirely: the schema default ("") must
        # carry the save through validation instead of a 400 "expected str".
        result = await flow.async_configure(form["flow_id"], {
            "fault_notify_enabled": True,
            "fault_notify_template": "T",
        })
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(entry.options.get("fault_notify_service", ""), "")

    async def test_options_service_selector_excludes_own_domain(self):
        entry = await self.seed()
        flow = self.hass.config_entries.options
        form = await flow.async_init(entry.entry_id, context={"source": "user"})
        schema = form["data_schema"].schema
        marker = next(key for key in schema
                      if getattr(key, "key", None) == "fault_notify_service" or key == "fault_notify_service")
        selector = schema[marker]
        self.assertEqual(selector.selector_type, "select")
        # Manual entry stays possible for services registered after render.
        self.assertTrue(selector.config["custom_value"])
        options = selector.config["options"]
        self.assertEqual(options, sorted(options))
        # The own-domain exclusion is what keeps a notification from
        # commanding irrigation around the fail-safe latch.
        self.assertFalse([option for option in options if option.startswith(DOMAIN + ".")])

    async def test_test_fault_notification_service_pipeline(self):
        entry = await self.seed()
        self.hass.config_entries.async_update_entry(entry, options={
            "fault_notify_enabled": True,
            "fault_notify_service": "test_target.echo",
            "fault_notify_template": "{{ reason }}",
        })
        calls: list = []
        events: list = []

        async def echo(call):
            calls.append(dict(call.data))

        self.hass.services.async_register("test_target", "echo", echo)
        self.hass.bus.async_listen(
            "uninus_irrigation_control_fault", lambda event: events.append(dict(event.data)))
        await self.hass.services.async_call(
            DOMAIN, "test_fault_notification", {"entry_id": entry.entry_id}, blocking=True)
        for _ in range(200):
            if calls and events:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["fault_type"], "test")
        self.assertEqual(events[0]["entry_id"], entry.entry_id)
        self.assertEqual(calls, [{"message": "測試通知（設定驗證）"}])


if __name__ == "__main__":
    print(f"HA Core {CORE_VERSION}; {sys.version}", flush=True)
    unittest.main()
