"""Durable Core ConfigEntry writes; run with homeassistant==2026.10.4."""
import asyncio
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntries, ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import __version__ as CORE_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError

import test_native_phase2 as fixture


class NativeConfigPersistence(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativePhase2.asyncSetUp
    seed = fixture.NativePhase2.seed
    record_fixture_outputs = fixture.NativePhase2.record_fixture_outputs

    async def wait_for_row(self, entry_id, predicate):
        async with asyncio.timeout(6):
            while True:
                try:
                    rows = (json.loads(self.path.read_bytes())["data"]["entries"]
                            if not self.store._write_lock.locked() else [])
                except (FileNotFoundError, PermissionError, json.JSONDecodeError):
                    rows = []  # The native writer may still be creating the file.
                row = next((row for row in rows if row["entry_id"] == entry_id), None)
                if row is not None and predicate(row):
                    return row
                await asyncio.sleep(0.02)

    async def seed_persisted(self):
        self.assertEqual(CORE_VERSION, "2026.10.4")
        entry = await self.seed()
        self.store = self.hass.config_entries._store
        self.path = Path(self.hass.config.path(".storage", "core.config_entries"))
        await self.wait_for_row(entry.entry_id, lambda row: row["data"] == dict(entry.data))
        return entry

    async def assert_fresh_entry(self, entry, data, title):
        # A new Core has a separate Store and no access to the live entry or
        # its pending buffer. Read before stopping the original Core (no flush).
        fresh = HomeAssistant(self.hass.config.config_dir)
        try:
            fresh.config_entries = ConfigEntries(fresh, {})
            await fresh.config_entries.async_initialize()
            cold = fresh.config_entries.async_get_entry(entry.entry_id)
            self.assertIsNot(cold, entry)
            self.assertEqual(dict(cold.data), data)
            self.assertEqual(cold.title, title)
            self.assertEqual(dict(cold.options), dict(entry.options))
        finally:
            await fresh.async_stop()

    async def assert_refused_write(self, entry, config, operation):
        baseline, title = dict(entry.data), entry.title
        before = self.path.read_bytes()
        write = self.store._write_prepared_data
        attempts = []
        finished = asyncio.Event()
        loop = asyncio.get_running_loop()

        def refuse_candidate(mode, payload):
            rows = json.loads(payload)["data"]["entries"]
            if any(row["entry_id"] == entry.entry_id and row["data"]["name"] == config.name for row in rows):
                attempts.append(mode)
                loop.call_soon_threadsafe(finished.set)
                raise WriteError("native ConfigEntry test refused candidate")
            return write(mode, payload)

        with (patch.object(self.store, "_write_prepared_data", refuse_candidate),
              self.assertLogs("homeassistant.helpers.storage", level="ERROR") as logs):
            # Check the actual API outcome only after observing native I/O so
            # an early unrelated validation refusal cannot masquerade as RED.
            result, _ = await asyncio.gather(operation, asyncio.wait_for(finished.wait(), 6),
                                             return_exceptions=True)
        self.assertEqual(len(attempts), 1)
        self.assertTrue(any("native ConfigEntry test refused candidate" in line for line in logs.output))
        self.assertIsInstance(result, self.module.ConfigurationChangeError)
        self.assertEqual(str(result), "reload_failed")
        self.assertEqual((dict(entry.data), entry.title), (baseline, title))
        self.assertEqual(self.path.read_bytes(), before)

        # An unrelated later public metadata write must not serialize an
        # uncommitted candidate that remained in ConfigEntry memory.
        self.hass.config_entries.async_update_entry(entry, pref_disable_new_entities=True)
        row = await self.wait_for_row(entry.entry_id, lambda row: row["pref_disable_new_entities"])
        self.assertEqual((row["data"], row["title"]), (baseline, title))
        await self.assert_fresh_entry(entry, baseline, title)

    async def test_normal_apply_write_error_never_acknowledges_or_leaks_candidate(self):
        entry = await self.seed_persisted()
        baseline = dict(entry.data)
        config = self.module.parse_field_config(baseline | {"name": "Uncommitted"})
        commands = self.record_fixture_outputs()
        await self.assert_refused_write(entry, config, self.module.async_apply_config(
            self.hass, entry, baseline, config))
        self.assertFalse(entry.runtime_data.ready)
        self.assertEqual(commands, [])

    async def isolated_replacement(self):
        entry = await self.seed_persisted()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        checkpoint = Store(self.hass, 1, f"{fixture.DOMAIN}.legacy", atomic_writes=True)
        await checkpoint.async_save({"zones": {"old-a": {"phase": "watering", "touched": True}}})
        missing = "switch.fixture_p"
        self.hass.states.async_set(missing, "unavailable")
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        with self.assertLogs(f"custom_components.{fixture.DOMAIN}", level="ERROR"):
            self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        baseline = dict(entry.data)
        replacement = "switch.fixture_new"
        config = self.module.parse_field_config(baseline | {"name": "Isolated replacement", "zones": [
            zone | {"motor": replacement} if zone["id"] == "old-a" else zone for zone in baseline["zones"]
        ]})
        selected = {target: self.module._output_identity(self.hass, target)
                    for target in self.module.output_ids(config.zones)}
        reviewed = self.module._isolated_replacement_data(self.hass, entry, baseline, config, selected, {})
        self.assertEqual((reviewed[0], reviewed[1]), ({missing}, set()))
        self.assertNotIn("unresolved_outputs", reviewed[2])
        return entry, config, selected, reviewed, Path(checkpoint.path)

    async def test_staged_replacement_write_error_keeps_retired_owner_and_cold_mapping(self):
        commands = self.record_fixture_outputs()
        entry, config, selected, missing, checkpoint = await self.isolated_replacement()
        retired = entry.runtime_data
        old_checkpoint = checkpoint.read_bytes()
        await self.assert_refused_write(entry, config, self.module.async_stage_isolated_replacement(
            self.hass, entry, dict(entry.data), config, selected, missing))
        self.assertIs(entry.runtime_data, retired)
        self.assertFalse(retired.replacement_staged)
        self.assertFalse(retired.ready)
        self.assertEqual(checkpoint.read_bytes(), old_checkpoint)
        self.assertEqual(commands, [])

    async def assert_held_late_write_error(self, entry, config, operation, projection):
        before = self.path.read_bytes()
        write = self.store._write_prepared_data
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        expected = []

        def write_then_report_late_error(mode, payload):
            rows = json.loads(payload)["data"]["entries"]
            row = next(row for row in rows if row["entry_id"] == entry.entry_id)
            if row["data"]["name"] != config.name:
                return write(mode, payload)
            expected.append(row)
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(6):
                raise AssertionError("test failed to release the native Store writer")
            write(mode, payload)
            raise WriteError("native ConfigEntry test reported after real write")

        with (patch.object(self.store, "_write_prepared_data", write_then_report_late_error),
              self.assertLogs("homeassistant.helpers.storage", level="ERROR") as logs):
            save = asyncio.create_task(operation)
            try:
                await asyncio.wait_for(entered.wait(), 6)
                self.assertFalse(save.done())
                self.assertTrue(entry.setup_lock.locked())
                self.assertFalse(projection())
                self.assertEqual(self.path.read_bytes(), before)
            finally:
                release.set()
                await asyncio.wait_for(save, 6)
        self.assertTrue(any("reported after real write" in line for line in logs.output))
        self.assertEqual(len(expected), 1)
        self.assertTrue(projection())
        image = json.loads(self.path.read_bytes())
        self.assertIn(expected[0], image["data"]["entries"])
        await self.assert_fresh_entry(entry, expected[0]["data"], expected[0]["title"])

    async def test_normal_apply_waits_for_physical_write_and_accepts_exact_late_error(self):
        entry = await self.seed_persisted()
        baseline = dict(entry.data)
        config = self.module.parse_field_config(baseline | {"name": "Durable"})
        commands = self.record_fixture_outputs()
        await self.assert_held_late_write_error(entry, config, self.module.async_apply_config(
            self.hass, entry, baseline, config), lambda: entry.runtime_data.ready)
        self.assertEqual(commands, [])

    async def test_staged_replacement_waits_for_physical_write_and_accepts_exact_late_error(self):
        commands = self.record_fixture_outputs()
        entry, config, selected, missing, checkpoint = await self.isolated_replacement()
        retired, checkpoint_before = entry.runtime_data, checkpoint.read_bytes()
        await self.assert_held_late_write_error(entry, config, self.module.async_stage_isolated_replacement(
            self.hass, entry, dict(entry.data), config, selected, missing), lambda: retired.replacement_staged)
        self.assertIs(entry.runtime_data, retired)
        self.assertFalse(retired.ready)
        self.assertEqual(checkpoint.read_bytes(), checkpoint_before)
        self.assertEqual(commands, [])

    async def test_normal_apply_reconciles_a_nonexact_physical_candidate(self):
        entry = await self.seed_persisted()
        baseline, title = dict(entry.data), entry.title
        config = self.module.parse_field_config(baseline | {"name": "Nonexact"})
        write = self.store._write_prepared_data
        changed = []

        def write_nonexact_candidate(mode, payload):
            image = json.loads(payload)
            row = next(row for row in image["data"]["entries"] if row["entry_id"] == entry.entry_id)
            if row["data"]["name"] != config.name:
                return write(mode, payload)
            zone = row["data"]["zones"][0]
            self.assertIs(type(zone["duration"]), int)
            zone["duration"] = float(zone["duration"])
            altered = json.dumps(image)
            write(mode, altered.encode() if isinstance(payload, bytes) else altered)
            changed.append(True)

        with patch.object(self.store, "_write_prepared_data", write_nonexact_candidate):
            with self.assertRaisesRegex(self.module.ConfigurationChangeError, "^reload_failed$"):
                await self.module.async_apply_config(self.hass, entry, baseline, config)
        self.assertEqual(changed, [True])
        self.assertFalse(entry.runtime_data.ready)
        self.assertEqual((dict(entry.data), entry.title), (baseline, title))
        await self.assert_fresh_entry(entry, baseline, title)


    async def apply_while_write_is_held(self, entry, config, operation, invalidate, *,
                                        expect_error=True, refuse_compensation=False):
        write = self.store._write_prepared_data
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()

        def held_write(mode, payload):
            rows = json.loads(payload)["data"]["entries"]
            row = next(row for row in rows if row["entry_id"] == entry.entry_id)
            if row["data"]["name"] == config.name:
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(6):
                    raise AssertionError("test failed to release native writer")
            elif refuse_compensation:
                raise WriteError("native ConfigEntry test refused compensation")
            return write(mode, payload)

        with patch.object(self.store, "_write_prepared_data", held_write):
            task = asyncio.create_task(operation)
            try:
                await asyncio.wait_for(entered.wait(), 6)
                self.assertTrue(entry.setup_lock.locked())
                await invalidate()
            finally:
                release.set()
                (result,) = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 8)
        if expect_error:
            self.assertIsInstance(result, self.module.ConfigurationChangeError)
            return str(result)
        self.assertIsNone(result)

    async def test_replacement_refuses_after_off_feedback_is_lost_during_native_write(self):
        entry, config, selected, missing, checkpoint = await self.isolated_replacement()
        baseline, title = dict(entry.data), entry.title
        retired = entry.runtime_data
        checkpoint_before = checkpoint.read_bytes()
        commands = self.record_fixture_outputs()
        async def lose_off():
            self.hass.states.async_set("switch.fixture_new", "on")

        reason = await self.apply_while_write_is_held(entry, config,
            self.module.async_stage_isolated_replacement(self.hass, entry, baseline, config, selected, missing),
            lose_off)
        self.assertEqual(reason, "replacement_not_safe")
        self.assertIs(entry.runtime_data, retired)
        self.assertFalse(retired.replacement_staged)
        self.assertFalse(retired.ready)
        self.assertEqual(checkpoint.read_bytes(), checkpoint_before)
        self.assertEqual(commands, [])
        await self.assert_fresh_entry(entry, baseline, title)

    async def test_normal_apply_refuses_entry_disabled_during_native_write(self):
        entry = await self.seed_persisted()
        baseline, title = dict(entry.data), entry.title
        config = self.module.parse_field_config(baseline | {"name": "Disabled during write"})
        runtime = []
        disables = []

        async def disable():
            runtime.append(entry.runtime_data)
            disables.append(asyncio.create_task(self.hass.config_entries.async_set_disabled_by(
                entry.entry_id, ConfigEntryDisabler.USER)))
            async with asyncio.timeout(2):
                while entry.disabled_by is None:
                    await asyncio.sleep(0)

        reason = await self.apply_while_write_is_held(entry, config,
            self.module.async_apply_config(self.hass, entry, baseline, config), disable)
        await asyncio.wait_for(disables[0], 6)
        self.assertEqual(reason, "entry_not_loaded")
        self.assertFalse(runtime[0].ready)
        row = await self.wait_for_row(entry.entry_id, lambda row: row["disabled_by"] == "user")
        self.assertEqual((row["data"], row["title"]), (baseline, title))

    async def test_normal_candidate_stop_cannot_touch_checkpoint_before_activation(self):
        from homeassistant.exceptions import HomeAssistantError

        entry = await self.seed_persisted()
        baseline = dict(entry.data)
        config = self.module.parse_field_config(baseline | {"name": "Not ready for Stop"})
        commands = self.record_fixture_outputs()
        denied = []
        checkpoint = Path(entry.runtime_data.store.path)

        async def attempt_stop():
            switch = entry.runtime_data._entity_for("old-a")
            self.assertIsNotNone(switch)
            before = checkpoint.read_bytes() if checkpoint.exists() else None
            try:
                await switch.async_turn_off()
            except HomeAssistantError:
                denied.append(True)
            self.assertEqual(checkpoint.read_bytes() if checkpoint.exists() else None, before)

        # A valid save still completes once the writer is released.
        await self.apply_while_write_is_held(entry, config,
            self.module.async_apply_config(self.hass, entry, baseline, config), attempt_stop,
            expect_error=False)
        self.assertEqual(denied, [True])
        self.assertEqual(commands, [])
        self.assertTrue(entry.runtime_data.ready)

    async def cold_setup(self, entry, *, expected_data_name, should_load):
        from types import SimpleNamespace

        from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_YAML
        from homeassistant.helpers import translation

        fresh = HomeAssistant(self.hass.config.config_dir)
        self.addAsyncCleanup(fresh.async_stop)
        fixture.frame.async_setup(fresh)
        fixture.loader.async_setup(fresh)
        fresh.config.skip_pip = True
        fresh.config_entries = ConfigEntries(fresh, {})
        await fresh.config_entries.async_initialize()
        fixture.dr.async_setup(fresh)
        await fixture.dr.async_load(fresh)
        await fixture.er.async_load(fresh)
        for object_id in ("fixture_w", "fixture_e", "fixture_p", "fixture_new"):
            target = f"switch.{object_id}"
            registry = fixture.er.async_get(fresh)
            if registry.async_get(target) is None:
                registry.async_get_or_create("switch", "fixture", object_id, suggested_object_id=object_id)
            fresh.states.async_set(target, "off")
        translation.async_setup(fresh)
        fresh.data[LOVELACE_DATA] = SimpleNamespace(resource_mode=MODE_YAML)
        fresh.config.components.update(("frontend", "http"))
        commands = []

        async def record(call):
            commands.append((call.service, dict(call.data)))

        for service in ("turn_on", "turn_off"):
            fresh.services.async_register("switch", service, record)
        self.assertTrue(await fixture.async_setup_component(fresh, fixture.DOMAIN, {}))
        cold = fresh.config_entries.async_get_entry(entry.entry_id)
        self.assertIsNot(cold, entry)
        self.assertEqual(cold.data["name"], expected_data_name)
        self.assertEqual(cold.state, ConfigEntryState.LOADED if should_load else ConfigEntryState.SETUP_ERROR)
        if should_load:
            self.assertTrue(cold.runtime_data.ready)
        else:
            self.assertFalse(hasattr(cold, "runtime_data"))
        self.assertEqual(commands, [])

    async def test_exact_committed_image_loads_with_receipt_and_fails_closed_without_it(self):
        entry = await self.seed_persisted()
        baseline = dict(entry.data)
        config = self.module.parse_field_config(baseline | {"name": "Approved image"})
        await self.module.async_apply_config(self.hass, entry, baseline, config)
        before = self.path.read_bytes()
        await self.module.async_apply_config(self.hass, entry, dict(entry.data), config)
        self.assertEqual(self.path.read_bytes(), before)
        await self.cold_setup(entry, expected_data_name=config.name, should_load=True)
        receipt = self.module._activation_path(self.hass, entry.entry_id)
        await self.hass.async_add_executor_job(receipt.unlink)
        await self.cold_setup(entry, expected_data_name=config.name, should_load=False)

    async def test_native_metadata_rename_does_not_invalidate_an_approved_mapping(self):
        entry = await self.seed_persisted()
        baseline = dict(entry.data)
        config = self.module.parse_field_config(baseline | {"name": "Approved mapping"})
        await self.module.async_apply_config(self.hass, entry, baseline, config)
        self.hass.config_entries.async_update_entry(entry, title="Native administrator title")
        await self.wait_for_row(entry.entry_id, lambda row: row["title"] == "Native administrator title")
        await self.cold_setup(entry, expected_data_name=config.name, should_load=True)

    async def test_exact_replacement_rejected_after_write_cannot_cold_activate_even_when_off_returns(self):
        entry, config, selected, missing, checkpoint = await self.isolated_replacement()
        baseline, retired = dict(entry.data), entry.runtime_data
        before = checkpoint.read_bytes()
        commands = self.record_fixture_outputs()

        async def lose_off():
            self.hass.states.async_set("switch.fixture_new", "on")

        with (self.assertLogs("homeassistant.helpers.storage", level="ERROR") as logs,
              self.assertLogs(f"custom_components.{fixture.DOMAIN}", level="ERROR")):
            reason = await self.apply_while_write_is_held(entry, config,
                self.module.async_stage_isolated_replacement(self.hass, entry, baseline, config, selected, missing),
                lose_off, refuse_compensation=True)
        self.assertEqual(reason, "config_persistence_uncertain")
        self.assertTrue(any("refused compensation" in line for line in logs.output))
        self.assertTrue(retired.replacement_write_fenced)
        self.assertFalse(retired.replacement_staged)
        self.hass.states.async_set("switch.fixture_new", "off")
        await self.cold_setup(entry, expected_data_name=config.name, should_load=False)
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_failed_compensation_does_not_cold_activate_parseable_candidate(self):
        entry = await self.seed_persisted()
        baseline = dict(entry.data)
        config = self.module.parse_field_config(baseline | {"name": "Unaccepted candidate"})
        write = self.store._write_prepared_data
        attempts = []

        def fail_compensation(mode, payload):
            image = json.loads(payload)
            row = next(row for row in image["data"]["entries"] if row["entry_id"] == entry.entry_id)
            attempts.append(row["data"]["name"])
            if row["data"]["name"] == config.name:
                row["title"] = "Parseable but not the requested image"
                # A bad writer can lose the tag as well. The pre-write
                # baseline witness must still block this image independently.
                row["data"].pop("config_activation", None)
                modified = json.dumps(image)
                return write(mode, modified.encode() if isinstance(payload, bytes) else modified)
            raise WriteError("native ConfigEntry test refused compensation")

        with (patch.object(self.store, "_write_prepared_data", fail_compensation),
              self.assertLogs("homeassistant.helpers.storage", level="ERROR") as logs,
              self.assertLogs(f"custom_components.{fixture.DOMAIN}", level="ERROR")):
            with self.assertRaisesRegex(self.module.ConfigurationChangeError, "^config_persistence_uncertain$"):
                await self.module.async_apply_config(self.hass, entry, baseline, config)
        self.assertEqual(attempts, [config.name, baseline["name"]])
        self.assertTrue(any("refused compensation" in line for line in logs.output))
        self.assertFalse(entry.runtime_data.ready)
        await self.cold_setup(entry, expected_data_name=config.name, should_load=False)

    async def test_noop_does_not_acknowledge_fenced_live_runtime(self):
        entry = await self.seed_persisted()
        legacy = dict(entry.data)
        await self.module.async_apply_config(self.hass, entry, legacy, self.module.parse_field_config(legacy))
        baseline = dict(entry.data)
        rejected = self.module.parse_field_config(baseline | {"name": "Rejected runtime"})
        await self.assert_refused_write(entry, rejected, self.module.async_apply_config(
            self.hass, entry, baseline, rejected))
        self.assertFalse(entry.runtime_data.ready)
        with self.assertRaisesRegex(self.module.ConfigurationChangeError, "^reload_failed$"):
            await self.module.async_apply_config(self.hass, entry, baseline, self.module.parse_field_config(baseline))


if __name__ == "__main__":
    unittest.main()
