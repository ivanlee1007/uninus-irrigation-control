"""Isolated native lifecycle regressions for fault replacement."""
import asyncio
import json
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_YAML
from homeassistant.config_entries import ConfigEntries, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import translation
from homeassistant.helpers.storage import Store

import test_native_phase2 as native


class NativeFaultReplacement(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativePhase2.asyncSetUp
    seed = native.NativePhase2.seed
    record_fixture_outputs = native.NativePhase2.record_fixture_outputs

    async def open_zones(self, entry):
        flow = self.hass.config_entries.flow
        result = await flow.async_init(native.DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        self.assertEqual(result.get("step_id"), "reconfigure", result)
        fid = result["flow_id"]
        result = await flow.async_configure(fid, {"name": "Legacy", "mode": "independent",
                                                "shared_interval": 222, "shared_duration": 22})
        self.assertEqual(result.get("step_id"), "zones", result)
        return flow, fid

    async def edit_motor(self, flow, fid, motor):
        result = await flow.async_configure(fid, {"action": "old-a"})
        self.assertEqual(result.get("step_id"), "zone", result)
        return await flow.async_configure(fid, {"name": "East", "valve": "switch.fixture_e", "motor": motor,
                                              "interval": 234, "duration": 23, "position": 2})

    async def seed_failed_checkpoint(self, states, zones=("old-a",), *, missing=()):
        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        if missing:
            proofs = {target: proof for target, proof in entry.data["output_identities"].items() if target not in missing}
            self.hass.config_entries.async_update_entry(entry, data=dict(entry.data) | {"output_identities": proofs})
        store = Store(self.hass, 1, f"{native.DOMAIN}.legacy", atomic_writes=True)
        await store.async_save({"zones": {z: {"phase": "watering", "touched": True} for z in zones}})
        for target in missing:
            er.async_get(self.hass).async_remove(target)
            self.hass.states.async_remove(target)
        for target, state in states.items():
            self.hass.states.async_set(target, state)
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        if missing:  # Quarantine refuses unload without trying any provider.
            self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        else:
            with self.assertLogs(f"custom_components.{native.DOMAIN}", level="ERROR"):
                self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        return entry, Path(store.path)

    async def test_stuck_on_old_feedback_is_not_required_after_physical_isolation(self):
        motor, replacement = "switch.fixture_p", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({motor: "on"})
        before = checkpoint.read_bytes()
        flow, fid = await self.open_zones(entry)
        self.assertEqual((await self.edit_motor(flow, fid, replacement)).get("step_id"), "zones")
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        self.assertEqual(form["description_placeholders"]["outputs"], motor)
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("reason"), "replacement_saved_restart", result)
        disk = Path(self.hass.config_entries._store.path)
        row, = [row for row in json.loads(disk.read_bytes())["data"]["entries"] if row["entry_id"] == entry.entry_id]
        self.assertEqual(row["data"]["zones"][1]["motor"], replacement)
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        self.assertFalse(entry.runtime_data.ready)
        self.assertEqual(self.hass.states.get(motor).state, "on")
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_same_entity_id_requires_a_fresh_recovery_selection(self):
        motor = "switch.fixture_p"
        commands = self.record_fixture_outputs()
        entry = await self.seed()
        registry = er.async_get(self.hass)
        old = registry.async_get(motor)
        # Load a touched checkpoint under the original identity before replacing the Registry row.
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        store = Store(self.hass, 1, f"{native.DOMAIN}.legacy", atomic_writes=True)
        await store.async_save({"zones": {"old-a": {"phase": "watering", "touched": True}}})
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        registry.async_remove(motor)
        self.hass.states.async_remove(motor)
        new = registry.async_get_or_create("switch", "fixture", "recovery_pump", suggested_object_id="fixture_p")
        self.assertEqual(new.entity_id, motor)
        self.assertNotEqual(old.id, new.id)
        self.hass.states.async_set(motor, "off")
        with self.assertLogs(f"custom_components.{native.DOMAIN}", level="ERROR"):
            self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        flow, fid = await self.open_zones(entry)
        form = await flow.async_configure(fid, {"action": "old-a"})
        markers = {str(key): key.description or {} for key in form["data_schema"].schema}
        self.assertNotIn("suggested_value", markers["motor"])
        row = {"name": "East", "valve": "switch.fixture_e", "interval": 234, "duration": 23, "position": 2}
        for _ in range(2):
            echoed = await flow.async_configure(fid, row | {"motor": motor})
            self.assertEqual(echoed.get("errors"), {"base": "selection_changed"})
        self.assertIn("replacement_motor", markers)
        accepted = await flow.async_configure(fid, row | {"replacement_motor": motor})
        self.assertEqual(accepted.get("step_id"), "zones", accepted)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("reason"), "replacement_saved_restart", result)
        self.assertEqual(entry.data["output_identities"][motor][0], new.id)
        self.assertEqual(commands, [])
        hass = await self.fresh_core({}, commands)
        restored = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(restored.state, ConfigEntryState.LOADED)
        self.assertEqual(restored.runtime_data._proofs[motor][0], new.id)
        flow, fid = await self.open_zones(restored)
        form = await flow.async_configure(fid, {"action": "old-a"})
        markers = {str(key): key.description or {} for key in form["data_schema"].schema}
        self.assertEqual(markers["motor"]["suggested_value"], motor)
        self.assertNotIn("replacement_motor", markers)
        self.assertFalse(restored.runtime_data.zone_snapshot("old-a")["enabled"])
        self.assertEqual(commands, [])

    async def test_fresh_registry_row_does_not_inherit_independent_sharing(self):
        motor = "switch.fixture_p"
        commands = self.record_fixture_outputs()
        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        zones = [zone | {"motor": motor} for zone in native.ZONES]
        self.hass.config_entries.async_update_entry(entry, data=dict(entry.data) | {"zones": zones})
        saved = dict(entry.data)
        await Store(self.hass, 1, f"{native.DOMAIN}.legacy", atomic_writes=True).async_save(
            {"zones": {"old-a": {"phase": "watering", "touched": True}}})
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        registry = er.async_get(self.hass)
        registry.async_remove(motor)
        self.hass.states.async_remove(motor)
        new = registry.async_get_or_create("switch", "fixture", "new_shared_pump", suggested_object_id="fixture_p")
        self.assertEqual(new.entity_id, motor)
        self.assertNotEqual(new.id, saved["output_identities"][motor][0])
        self.hass.states.async_set(motor, "off")
        with self.assertLogs(f"custom_components.{native.DOMAIN}", level="ERROR"):
            self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        flow, fid = await self.open_zones(entry)
        for i, zone in enumerate(zones, 1):
            form = await flow.async_configure(fid, {"action": zone["id"]})
            self.assertEqual(form.get("step_id"), "zone", form)
            result = await flow.async_configure(fid, {
                **{key: zone[key] for key in ("name", "valve", "interval", "duration")},
                "replacement_motor": motor, "position": i,
            })
            self.assertEqual(result.get("step_id"), "zones", result)
        refused = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(refused.get("reason"), "replacement_not_safe", refused)
        self.assertEqual(dict(entry.data), saved)
        self.assertEqual(commands, [])

    async def test_keep_old_missing_binding_is_explicit_and_preserves_saved_proof(self):
        valve = "switch.fixture_w"
        commands = self.record_fixture_outputs()
        entry = await self.seed()
        proof = entry.data["output_identities"][valve]
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        store = Store(self.hass, 1, f"{native.DOMAIN}.legacy", atomic_writes=True)
        await store.async_save({"zones": {"old-b": {"phase": "watering", "touched": True}}})
        registry = er.async_get(self.hass)
        registry.async_update_entity(valve, new_entity_id="switch.old_w_renamed")
        self.hass.states.async_remove(valve)
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        with self.assertLogs(f"custom_components.{native.DOMAIN}", level="ERROR"):
            self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        before = Path(store.path).read_bytes()
        flow, fid = await self.open_zones(entry)
        form = await flow.async_configure(fid, {"action": "old-b"})
        markers = {str(key): key.description or {} for key in form["data_schema"].schema}
        self.assertNotIn("suggested_value", markers["valve"])
        self.assertIn("keep_old_valve", markers)
        row = {"name": "West renamed", "interval": 123, "duration": 12, "position": 1}
        for attempted in ({"valve": valve}, {"valve": valve, "keep_old_valve": True}):
            form = await flow.async_configure(fid, row | attempted)
            self.assertEqual(form.get("errors"), {"base": "selection_changed"}, form)
        form = await flow.async_configure(fid, row | {"keep_old_valve": True})
        self.assertEqual(form.get("step_id"), "zones", form)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "save_quarantined_settings", form)
        self.assertEqual((await flow.async_configure(fid, {"confirm": True})).get("reason"),
                         "partial_replacement_saved_restart")
        self.assertEqual(entry.data["unresolved_outputs"], {valve: proof})
        self.assertEqual(entry.data["zones"][0]["name"], "West renamed")
        self.assertEqual(Path(store.path).read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_carried_reservation_ignores_foreign_occupant_but_new_admission_checks_it(self):
        survivor, other_output = "switch.fixture_w", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({survivor: "on"}, ("old-b",))
        before = checkpoint.read_bytes()
        baseline = dict(entry.data)
        rival = ConfigEntry(version=1, minor_version=1, domain=native.DOMAIN, title="Rival", source="user",
                            data={"field_id": "rival", "name": "Rival", "mode": "independent", "zones": []},
                            options={}, unique_id="rival", discovery_keys={}, subentries_data=[])
        await self.hass.config_entries.async_add(rival)
        await self.hass.services.async_call(native.DOMAIN, "sync_field", {
            "entry_id": rival.entry_id, "name": "Rival", "mode": "independent",
            "zones": [{"id": "rival-zone", "name": "Rival", "valve": other_output, "interval": 100, "duration": 10}],
        }, blocking=True)
        registry = er.async_get(self.hass)
        registry.async_update_entity(survivor, new_entity_id="switch.original_west")
        self.hass.states.async_remove(survivor)
        registry.async_update_entity(other_output, new_entity_id=survivor)
        self.hass.states.async_set(survivor, "off")

        row = {"name": "West renamed", "interval": 123, "duration": 12, "position": 1}
        flow, fid = await self.open_zones(entry)
        await flow.async_configure(fid, {"action": "old-b"})
        await flow.async_configure(fid, row | {"replacement_valve": survivor})
        refused = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(refused.get("reason"), "replacement_not_safe", refused)
        self.assertEqual(dict(entry.data), baseline)

        flow, fid = await self.open_zones(entry)
        await flow.async_configure(fid, {"action": "old-b"})
        await flow.async_configure(fid, row | {"keep_old_valve": True})
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "save_quarantined_settings", form)
        self.assertEqual((await flow.async_configure(fid, {"confirm": True})).get("reason"),
                         "partial_replacement_saved_restart")
        self.assertEqual(entry.data["unresolved_outputs"], {survivor: baseline["output_identities"][survivor]})
        self.assertEqual(Path(checkpoint).read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_provider_refusing_motor_off_keeps_valve_owned_through_partial_repair(self):
        motor, valve, replacement = "switch.fixture_p", "switch.fixture_e", "switch.fixture_new"
        entry = await self.seed()
        commands = []
        running = asyncio.Event()

        async def provider(call):
            target = call.data["entity_id"]
            commands.append((call.service, target))
            if call.service == "turn_on":
                self.hass.states.async_set(target, "on")
                if target == motor:
                    running.set()
            elif target == motor:
                raise HomeAssistantError("simulated provider refuses OFF")
            else:
                self.hass.states.async_set(target, "off")

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, provider)
        runtime = entry.runtime_data
        await runtime.enable_zone("old-a")
        await asyncio.wait_for(running.wait(), 4)
        flow, fid = await self.open_zones(entry)
        self.assertEqual((await self.edit_motor(flow, fid, replacement)).get("step_id"), "zones")
        with self.assertLogs(f"custom_components.{native.DOMAIN}", level="ERROR") as logs:
            form = await flow.async_configure(fid, {"action": "save"})
        self.assertTrue(any("simulated provider refuses OFF" in line for line in logs.output))
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        self.assertEqual(form["description_placeholders"], {"outputs": motor, "unresolved": valve})
        self.assertEqual(runtime._owned["old-a"], {valve, motor})
        self.assertEqual(commands[:2], [("turn_on", valve), ("turn_on", motor)])
        self.assertTrue(commands[2:])
        self.assertEqual(set(commands[2:]), {("turn_off", motor)})
        after_failure = list(commands)
        checkpoint = Path(runtime.store.path).read_bytes()
        rejected = await flow.async_configure(fid, {"isolated": False})
        self.assertEqual(rejected.get("reason"), "isolation_not_confirmed")
        self.assertEqual(entry.data["zones"][1]["motor"], motor)
        # A state update is not completion of the still-owned live Stop.
        self.hass.states.async_set(valve, "off")
        flow, fid = await self.open_zones(entry)
        await self.edit_motor(flow, fid, replacement)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        self.assertEqual(form["description_placeholders"]["unresolved"], valve)
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
        self.assertEqual(commands, after_failure)
        self.assertEqual(Path(runtime.store.path).read_bytes(), checkpoint)
        self.assertEqual(runtime._owned["old-a"], {valve, motor})


    async def fresh_core(self, states, commands):
        root = self.hass.config.config_dir
        await self.hass.async_stop()
        hass = HomeAssistant(root)
        self.addAsyncCleanup(hass.async_stop)
        native.frame.async_setup(hass)
        native.loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        native.dr.async_setup(hass)
        await native.dr.async_load(hass)
        await er.async_load(hass)
        hass.auth = await native.auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
        translation.async_setup(hass)
        hass.data[LOVELACE_DATA] = SimpleNamespace(resource_mode=MODE_YAML)
        hass.config.skip_pip = True
        hass.config.components.update(("frontend", "http"))

        async def record(call):
            commands.append((call.service, call.data["entity_id"]))

        for service in ("turn_on", "turn_off"):
            hass.services.async_register("switch", service, record)
        for target in ("switch.fixture_e", "switch.fixture_p", "switch.fixture_w", "switch.fixture_new"):
            hass.states.async_set(target, states.get(target, "off"))
        self.assertTrue(await native.async_setup_component(hass, native.DOMAIN, {}))
        await hass.async_start()
        self.hass = hass
        return hass

    async def test_confirmed_isolation_blocks_old_switch_stop_during_durable_write(self):
        motor, replacement = "switch.fixture_p", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({motor: "unavailable"})
        runtime = entry.runtime_data
        switch = runtime._entity_for("old-a")
        self.assertIsNotNone(switch)
        before = checkpoint.read_bytes()
        flow, fid = await self.open_zones(entry)
        await self.edit_motor(flow, fid, replacement)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)

        store = self.hass.config_entries._store
        write = store._write_prepared_data
        entered = asyncio.Event()
        release = threading.Event()

        def hold_candidate(mode, payload):
            if replacement in payload.decode():
                self.hass.loop.call_soon_threadsafe(entered.set)
                if not release.wait(10):
                    raise TimeoutError("test did not release candidate writer")
            return write(mode, payload)

        with patch.object(store, "_write_prepared_data", hold_candidate):
            confirmation = asyncio.create_task(flow.async_configure(fid, {"isolated": True}))
            try:
                await asyncio.wait_for(entered.wait(), 6)
                # A new OFF report under the old proof must not let a virtual
                # Stop overwrite the retained checkpoint while the save settles.
                self.hass.states.async_set(motor, "off")
                with self.assertRaises(HomeAssistantError):
                    await switch.async_turn_off()
                self.assertEqual(checkpoint.read_bytes(), before)
                self.assertEqual(commands, [])
            finally:
                release.set()
                result = await asyncio.wait_for(confirmation, 8)
        self.assertEqual(result.get("reason"), "replacement_saved_restart", result)

    async def test_partial_unlink_shared_failed_motor_while_replacing_valve(self):
        await self.check_partial_unlink_shared_failed_motor(replace_valve=True)

    async def test_partial_unlink_shared_failed_motor_without_retiring_any_output(self):
        await self.check_partial_unlink_shared_failed_motor(replace_valve=False)

    async def check_partial_unlink_shared_failed_motor(self, *, replace_valve):
        a, b, motor, new = ('switch.fixture_e', 'switch.fixture_w', 'switch.fixture_p', 'switch.fixture_new')
        commands = self.record_fixture_outputs()
        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        zones = [zone | {'motor': motor} for zone in native.ZONES]
        self.hass.config_entries.async_update_entry(entry, data=dict(entry.data) | {'mode': 'linked', 'zones': zones})
        failed = {a: 'unavailable', b: 'unavailable', motor: 'unknown'}
        await Store(self.hass, 1, f'{native.DOMAIN}.legacy', atomic_writes=True).async_save(
            {'field': {'phase': 'watering', 'touched': True}})
        for entity, state in failed.items():
            self.hass.states.async_set(entity, state)
        self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
        with self.assertLogs(f'custom_components.{native.DOMAIN}', level='ERROR'):
            self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        flow = self.hass.config_entries.flow
        form = await flow.async_init(native.DOMAIN, context={'source': 'reconfigure', 'entry_id': entry.entry_id})
        fid = form['flow_id']
        await flow.async_configure(fid, {'name': 'Legacy', 'mode': 'linked', 'shared_interval': 222, 'shared_duration': 22})
        await flow.async_configure(fid, {'action': 'old-a'})
        valve = new if replace_valve else a
        form = await flow.async_configure(fid, {'name': 'East', 'valve': valve, 'interval': 234, 'duration': 23, 'position': 2})
        self.assertEqual(form.get('step_id'), 'zones', form)
        form = await flow.async_configure(fid, {'action': 'save'})
        if replace_valve:
            self.assertEqual(form.get('step_id'), 'replace_isolated_outputs', form)
            self.assertEqual(form['description_placeholders']['outputs'], a)
        else:
            self.assertEqual(form.get('step_id'), 'save_quarantined_settings', form)
        self.assertEqual(set(form['description_placeholders']['unresolved'].split(', ')),
                         {b, motor} if replace_valve else {a, b, motor})
        result = await flow.async_configure(fid, {'isolated' if replace_valve else 'confirm': True})
        self.assertEqual(result.get('reason'), 'partial_replacement_saved_restart', result)
        saved_proof = entry.data['output_identities'][motor]
        restarted = await self.fresh_core(failed, commands)
        loaded = restarted.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(loaded.state, ConfigEntryState.LOADED)
        self.assertEqual(loaded.data['unresolved_outputs'][motor], saved_proof)
        self.assertEqual([(z['id'], z['valve'], z['motor']) for z in loaded.data['zones']],
                         [('old-b', b, motor), ('old-a', valve, None)])
        self.assertFalse(loaded.runtime_data.ready)
        self.assertEqual(commands, [])

    async def test_partial_recovery_persists_old_proof_and_fences_every_control_after_restart(self):
        motor, survivor, replacement = "switch.fixture_p", "switch.fixture_w", "switch.fixture_new"
        failed = {motor: "unavailable", survivor: "on"}
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint(failed, ("old-a", "old-b"))
        old_proof = list(self.module._output_identity(self.hass, survivor))
        before = checkpoint.read_bytes()
        flow, fid = await self.open_zones(entry)
        self.assertEqual((await self.edit_motor(flow, fid, replacement)).get("step_id"), "zones")
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        self.assertEqual(form["description_placeholders"]["outputs"], motor)
        self.assertEqual(form["description_placeholders"]["unresolved"], survivor)
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
        disk = Path(self.hass.config_entries._store.path)
        row, = [row for row in json.loads(disk.read_bytes())["data"]["entries"] if row["entry_id"] == entry.entry_id]
        self.assertEqual(row["data"]["unresolved_outputs"], {survivor: old_proof})
        self.assertEqual(row["data"]["zones"][1]["motor"], replacement)
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertFalse(entry.runtime_data.ready)

        # A rival field must not be able to claim the old Registry row by its renamed address.
        hass = await self.fresh_core(failed, commands)
        restored = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(restored.state, ConfigEntryState.LOADED)
        self.assertEqual(restored.data["unresolved_outputs"], {survivor: old_proof})
        self.assertFalse(restored.runtime_data.ready)
        for zone in ("old-a", "old-b"):
            switch = restored.runtime_data.zone_snapshot(zone)["switch_entity_id"]
            self.assertIsNotNone(switch)
            self.assertFalse(restored.runtime_data.zone_snapshot(zone)["enabled"])
            for service in ("turn_on", "turn_off"):
                with self.assertRaises(HomeAssistantError):
                    await hass.services.async_call("switch", service, {"entity_id": switch}, blocking=True)
        renamed = "switch.renamed_unresolved"
        er.async_get(hass).async_update_entity(survivor, new_entity_id=renamed)
        hass.states.async_set(renamed, "off")
        rival = ConfigEntry(version=1, minor_version=1, domain=native.DOMAIN, title="Rival", source="user",
                            data={"field_id": "rival", "name": "Rival", "mode": "independent", "zones": []},
                            options={}, unique_id="rival", discovery_keys={}, subentries_data=[])
        await hass.config_entries.async_add(rival)
        with self.assertRaisesRegex(HomeAssistantError, "invalid_binding"):
            await hass.services.async_call(native.DOMAIN, "sync_field", {
                "entry_id": rival.entry_id, "name": "Rival", "mode": "independent",
                "zones": [{"id": "rival-zone", "name": "Rival", "valve": renamed, "interval": 100, "duration": 10}],
            }, blocking=True)
        # Complete the remaining isolation via explicit removal, still restart-only.
        flow, fid = await self.open_zones(restored)
        await flow.async_configure(fid, {"action": "old-b"})
        await flow.async_configure(fid, {"name": "West", "valve": survivor, "interval": 123,
                                        "duration": 12, "position": 1, "remove": True})
        await flow.async_configure(fid, {"confirm": True})
        confirm = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(confirm.get("step_id"), "replace_isolated_outputs", confirm)
        self.assertEqual(confirm["description_placeholders"]["outputs"], survivor)
        self.assertEqual((await flow.async_configure(fid, {"isolated": True})).get("reason"), "replacement_saved_restart")
        self.assertFalse(restored.runtime_data.ready)
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertEqual(commands, [])
        hass = await self.fresh_core(failed, commands)
        final = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(final.state, ConfigEntryState.LOADED)
        self.assertNotIn("unresolved_outputs", final.data)
        self.assertTrue(final.runtime_data.ready)
        self.assertFalse(final.runtime_data.zone_snapshot("old-a")["enabled"])
        self.assertEqual(commands, [])


    async def test_two_missing_legacy_rows_can_be_repaired_independently(self):
        motor, survivor, replacement = "switch.fixture_p", "switch.fixture_w", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({}, ("old-a", "old-b"), missing=(motor, survivor))
        before = checkpoint.read_bytes()
        flow, fid = await self.open_zones(entry)
        await self.edit_motor(flow, fid, replacement)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        self.assertEqual(form["description_placeholders"], {"outputs": motor, "unresolved": survivor})
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("step_id"), "commission_legacy_outputs", result)
        self.assertEqual(result["description_placeholders"]["outputs"], replacement)
        result = await flow.async_configure(fid, {"commissioned": True})
        self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
        self.assertEqual(entry.data["unresolved_outputs"], {survivor: {"address_only": True}})
        self.assertIn(survivor, entry.data["output_identities"])
        self.assertIsNone(entry.data["output_identities"][survivor])
        self.assertEqual(checkpoint.read_bytes(), before)

        registry = er.async_get(self.hass)
        reused = registry.async_get_or_create("switch", "fixture", "foreign", suggested_object_id="fixture_w")
        self.assertEqual(reused.entity_id, survivor)
        hass = await self.fresh_core({}, commands)
        restored = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(restored.state, ConfigEntryState.LOADED)
        self.assertFalse(restored.runtime_data.ready)
        self.assertFalse(restored.runtime_data._binding_matches(survivor))
        flow, fid = await self.open_zones(restored)
        form = await flow.async_configure(fid, {"action": "old-b"})
        self.assertNotIn("replacement_valve", {str(key) for key in form["data_schema"].schema})
        row = {"name": "West", "valve": survivor, "interval": 123, "duration": 12, "position": 1}
        result = await flow.async_configure(fid, row)
        self.assertEqual(result.get("errors"), {"base": "selection_changed"})
        await flow.async_configure(fid, row | {"remove": True})
        await flow.async_configure(fid, {"confirm": True})
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        self.assertEqual((await flow.async_configure(fid, {"isolated": True})).get("reason"),
                         "replacement_saved_restart")
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_staged_partial_replacement_can_be_edited_further_without_restart(self):
        # The restart-only fence must block activation, not further editing.
        # After a partial save the operator has to be able to reopen Reconfigure
        # and fix the remaining outputs in the same Core process.
        motor, survivor, replacement = "switch.fixture_p", "switch.fixture_w", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({}, ("old-a", "old-b"), missing=(motor, survivor))
        before = checkpoint.read_bytes()
        flow, fid = await self.open_zones(entry)
        await self.edit_motor(flow, fid, replacement)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("step_id"), "commission_legacy_outputs", result)
        result = await flow.async_configure(fid, {"commissioned": True})
        self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
        self.assertTrue(entry.runtime_data.replacement_staged)
        # Reopening must not replay the receipt; it opens the editable form.
        reopened = await self.hass.config_entries.flow.async_init(
            native.DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        self.assertNotEqual(reopened.get("reason"), "partial_replacement_saved_restart", reopened)
        self.assertEqual(reopened.get("step_id"), "reconfigure", reopened)
        # The saved partial mapping is the draft baseline; a further edit is accepted.
        form = await self.hass.config_entries.flow.async_configure(reopened["flow_id"], {
            "name": "Legacy", "mode": "independent", "shared_interval": 222, "shared_duration": 22})
        self.assertEqual(form.get("step_id"), "zones", form)
        self.assertEqual(entry.data["zones"][1]["motor"], replacement)
        self.assertEqual(commands, [])


    async def test_setup_error_retaining_committed_closure_can_reconfigure(self):
        motor, replacement = "switch.fixture_p", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry = await self.seed()
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        store = Store(self.hass, 1, f"{native.DOMAIN}.legacy", atomic_writes=True)
        await store.async_save({"zones": {"old-a": {"phase": "watering", "touched": True}}})
        self.hass.states.async_set(motor, "unavailable")
        resume = self.module.EntryRuntime.resume_after_restart

        async def fail_after_resume(runtime):
            await resume(runtime)
            raise HomeAssistantError("simulated late platform setup error")

        with patch.object(self.module.EntryRuntime, "resume_after_restart", fail_after_resume):
            with self.assertLogs(level="ERROR"):
                self.assertFalse(await self.hass.config_entries.async_setup(entry.entry_id))
        self.assertEqual(entry.state, ConfigEntryState.SETUP_ERROR)
        owner = entry.runtime_data
        self.assertTrue(owner.checkpoint_loaded)
        self.assertTrue(owner._retired)
        before = Path(store.path).read_bytes()
        flow, fid = await self.open_zones(entry)
        await self.edit_motor(flow, fid, replacement)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("reason"), "replacement_saved_restart", result)
        self.assertIs(entry.runtime_data, owner)
        self.assertFalse(owner.ready)
        self.assertEqual(Path(store.path).read_bytes(), before)
        self.assertEqual(commands, [])
        hass = await self.fresh_core({}, commands)
        restored = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(restored.state, ConfigEntryState.LOADED)
        self.assertEqual(restored.runtime_data.config.zones[1].motor, replacement)
        self.assertEqual(commands, [])


    async def test_mixed_settlement_and_retirement_requires_both_consents(self):
        motor, survivor, replacement = "switch.fixture_p", "switch.fixture_w", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({motor: "unavailable", survivor: "on"},
                                                              ("old-a", "old-b"))
        before = checkpoint.read_bytes()
        baseline = dict(entry.data)
        self.hass.states.async_set(survivor, "off")
        for isolated in (False, True):
            flow, fid = await self.open_zones(entry)
            await self.edit_motor(flow, fid, replacement)
            form = await flow.async_configure(fid, {"action": "save"})
            self.assertEqual(form.get("step_id"), "settle_recovered_outputs", form)
            self.assertEqual(form["description_placeholders"], {"outputs": survivor, "unresolved": "—"})
            form = await flow.async_configure(fid, {"settled": True})
            self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
            self.assertEqual(form["description_placeholders"], {"outputs": motor, "unresolved": "—"})
            self.assertEqual(dict(entry.data), baseline)
            result = await flow.async_configure(fid, {"isolated": isolated})
            self.assertEqual(result.get("reason"), "replacement_saved_restart" if isolated else "isolation_not_confirmed")
        self.assertNotIn("unresolved_outputs", entry.data)
        self.assertEqual(entry.data["output_identities"][survivor], baseline["output_identities"][survivor])
        self.assertEqual(entry.data["zones"][1]["motor"], replacement)
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_retirement_keeps_reviewed_scope_when_old_output_recovers(self):
        await self.check_retirement_scope(fail_new=False)

    async def test_retirement_rejects_a_failure_outside_reviewed_scope(self):
        await self.check_retirement_scope(fail_new=True)

    async def check_retirement_scope(self, *, fail_new):
        motor, late, other = "switch.fixture_p", "switch.fixture_w", "switch.fixture_e"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({motor: "unavailable"})
        baseline, before = dict(entry.data), checkpoint.read_bytes()
        self.hass.states.async_set(late, "unavailable")
        flow, fid = await self.open_zones(entry)
        await flow.async_configure(fid, {"action": "old-b"})
        await flow.async_configure(fid, {"name": "West", "valve": late, "interval": 123,
                                        "duration": 12, "position": 1, "remove": True})
        await flow.async_configure(fid, {"confirm": True})
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        self.assertEqual(form["description_placeholders"], {"outputs": late, "unresolved": motor})
        self.hass.states.async_set(late, "off")
        if fail_new:
            self.hass.states.async_set(other, "unavailable")
        result = await flow.async_configure(fid, {"isolated": True})
        if fail_new:
            self.assertEqual(result.get("reason"), "config_changed", result)
            self.assertEqual(dict(entry.data), baseline)
        else:
            self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
            self.assertEqual(set(entry.data["unresolved_outputs"]), {motor})
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_review_does_not_authorize_a_replaced_current_selection(self):
        motor, replacement = "switch.fixture_p", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({motor: "unavailable"})
        baseline, before = dict(entry.data), checkpoint.read_bytes()
        flow, fid = await self.open_zones(entry)
        await self.edit_motor(flow, fid, replacement)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
        registry = er.async_get(self.hass)
        selected = registry.async_get(replacement).id
        registry.async_remove(replacement)
        self.hass.states.async_remove(replacement)
        foreign = registry.async_get_or_create("switch", "fixture", "after_review", suggested_object_id="fixture_new")
        self.assertEqual(foreign.entity_id, replacement)
        self.assertNotEqual(foreign.id, selected)
        self.hass.states.async_set(replacement, "off")
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("reason"), "replacement_not_safe", result)
        self.assertEqual(dict(entry.data), baseline)
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_exact_off_settles_one_output_and_carries_other_through_mode_change(self):
        motor, survivor = "switch.fixture_p", "switch.fixture_w"
        failed = {motor: "unavailable", survivor: "on"}
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint(failed, ("old-a", "old-b"))
        before = checkpoint.read_bytes()
        flow, fid = await self.open_zones(entry)
        await flow.async_configure(fid, {"action": "old-a"})
        await flow.async_configure(fid, {"name": "Renamed East", "valve": "switch.fixture_e", "motor": motor,
                                       "interval": 234, "duration": 23, "position": 2})
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "save_quarantined_settings", form)
        result = await flow.async_configure(fid, {"confirm": True})
        self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
        self.assertEqual(set(entry.data["unresolved_outputs"]), {motor, survivor})

        hass = await self.fresh_core({survivor: "on"}, commands)
        restored = hass.config_entries.async_get_entry(entry.entry_id)
        flow = hass.config_entries.flow
        form = await flow.async_init(native.DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        fid = form["flow_id"]
        await flow.async_configure(fid, {"name": "Revised", "mode": "linked",
                                       "shared_interval": 777, "shared_duration": 33})
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "settle_recovered_outputs", form)
        self.assertEqual(form["description_placeholders"], {"outputs": motor, "unresolved": survivor})
        result = await flow.async_configure(fid, {"settled": True})
        self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
        self.assertEqual(restored.data["unresolved_outputs"], {survivor: entry.data["output_identities"][survivor]})
        self.assertEqual(checkpoint.read_bytes(), before)
        hass = await self.fresh_core({survivor: "on"}, commands)
        loaded = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual((loaded.title, loaded.data["mode"], loaded.data["shared_interval"]), ("Revised", "linked", 777))
        self.assertFalse(loaded.runtime_data.ready)
        self.assertEqual(set(loaded.runtime_data.unresolved_outputs), {survivor})

        # Linked variants reuse the same checkpoint format; switching back
        # to independent must also preserve the same output-level quarantine.
        for mode in ("linked_independent", "independent"):
            flow = hass.config_entries.flow
            form = await flow.async_init(native.DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
            fid = form["flow_id"]
            await flow.async_configure(fid, {"name": "Revised", "mode": mode,
                                            "shared_interval": 777, "shared_duration": 33})
            form = await flow.async_configure(fid, {"action": "save"})
            self.assertEqual(form.get("step_id"), "save_quarantined_settings", form)
            result = await flow.async_configure(fid, {"confirm": True})
            self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
            hass = await self.fresh_core({survivor: "on"}, commands)
            loaded = hass.config_entries.async_get_entry(entry.entry_id)
            self.assertEqual(loaded.data["mode"], mode)
            self.assertFalse(loaded.runtime_data.ready)
            self.assertEqual(loaded.data["unresolved_outputs"], {survivor: entry.data["output_identities"][survivor]})
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertEqual(commands, [])

    async def test_recovered_exact_off_can_settle_unchanged_and_is_rechecked_after_write(self):
        motor, survivor, replacement = "switch.fixture_p", "switch.fixture_w", "switch.fixture_new"
        commands = self.record_fixture_outputs()
        entry, checkpoint = await self.seed_failed_checkpoint({motor: "unavailable", survivor: "on"},
                                                              ("old-a", "old-b"))
        flow, fid = await self.open_zones(entry)
        await self.edit_motor(flow, fid, replacement)
        await flow.async_configure(fid, {"action": "save"})
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("reason"), "partial_replacement_saved_restart", result)
        hass = await self.fresh_core({}, commands)
        restored = hass.config_entries.async_get_entry(entry.entry_id)
        baseline = dict(restored.data)
        before = checkpoint.read_bytes()

        flow, fid = await self.open_zones(restored)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "settle_recovered_outputs", form)
        self.assertEqual(form["description_placeholders"], {"outputs": survivor, "unresolved": "—"})
        store = hass.config_entries._store
        write = store._write_prepared_data
        entered = asyncio.Event()
        release = threading.Event()

        def hold_candidate(mode, payload):
            if b'"unresolved_outputs"' not in payload:
                hass.loop.call_soon_threadsafe(entered.set)
                if not release.wait(10):
                    raise TimeoutError("test did not release the settlement writer")
            return write(mode, payload)

        with patch.object(store, "_write_prepared_data", hold_candidate):
            confirmation = asyncio.create_task(flow.async_configure(fid, {"settled": True}))
            try:
                await asyncio.wait_for(entered.wait(), 6)
                hass.states.async_set(survivor, "on")
                self.assertEqual(commands, [])
            finally:
                release.set()
                result = await asyncio.wait_for(confirmation, 8)
        self.assertEqual(result.get("reason"), "replacement_not_safe", result)
        self.assertEqual(dict(restored.data), baseline)
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertFalse(restored.runtime_data.ready)
        self.assertEqual(commands, [])

        hass.states.async_set(survivor, "off")
        flow, fid = await self.open_zones(restored)
        form = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(form.get("step_id"), "settle_recovered_outputs", form)
        result = await flow.async_configure(fid, {"settled": True})
        self.assertEqual(result.get("reason"), "recovery_settled_restart", result)
        self.assertNotIn("unresolved_outputs", restored.data)
        self.assertEqual(restored.data["zones"], baseline["zones"])
        self.assertEqual(restored.data["output_identities"], baseline["output_identities"])
        self.assertEqual(checkpoint.read_bytes(), before)
        self.assertFalse(restored.runtime_data.ready)
        hass = await self.fresh_core({}, commands)
        final = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertTrue(final.runtime_data.ready)
        self.assertEqual(commands, [])


    async def test_setup_error_does_not_admit_a_retained_uncommitted_candidate(self):
        commands = self.record_fixture_outputs()
        entry = await self.seed()
        baseline = dict(entry.data)
        flow, fid = await self.open_zones(entry)
        await self.edit_motor(flow, fid, "switch.fixture_new")
        resume = self.module.EntryRuntime.resume_after_restart
        unload = self.module.async_unload_entry

        async def fail_candidate(runtime):
            await resume(runtime)
            if runtime.activation_pending:
                raise HomeAssistantError("simulated late candidate setup error")

        async def retain_candidate(hass, current):
            if current.runtime_data.activation_pending:
                return False
            return await unload(hass, current)

        with (patch.object(self.module.EntryRuntime, "resume_after_restart", fail_candidate),
              patch.object(self.module, "async_unload_entry", retain_candidate), self.assertLogs(level="ERROR")):
            result = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(result.get("reason"), "reload_failed", result)
        self.assertEqual(entry.state, ConfigEntryState.SETUP_ERROR)
        candidate = entry.runtime_data
        self.assertTrue(candidate.activation_pending)
        self.assertTrue(candidate._checkpoint_loaded)
        self.assertFalse(candidate.checkpoint_loaded)
        self.assertFalse(candidate.ready)
        reopened = await flow.async_init(native.DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        self.assertEqual(reopened.get("reason"), "entry_not_loaded", reopened)
        self.assertEqual(dict(entry.data), baseline)
        self.assertEqual(commands, [])


    async def test_foreign_row_already_present_at_legacy_cold_boot_cannot_receive_commands(self):
        motor = "switch.fixture_p"
        registry = er.async_get(self.hass)
        original = registry.async_get(motor)
        registry.async_remove(motor)
        self.hass.states.async_remove(motor)
        foreign = registry.async_get_or_create("switch", "fixture", "cold_foreign", suggested_object_id="fixture_p")
        self.assertEqual(foreign.entity_id, motor)
        self.assertNotEqual(foreign.id, original.id)
        # Persist a name-only entry without instantiating a runtime for it.
        entry = ConfigEntry(version=1, minor_version=1, domain=native.DOMAIN, title="Legacy", source="user",
                            data={"field_id": "legacy", "name": "Legacy", "mode": "independent",
                                  "zones": native.ZONES, "shared_interval": 222, "shared_duration": 22},
                            options={}, unique_id="legacy", discovery_keys={}, subentries_data=[])

        with patch.object(self.module, "async_setup_entry", return_value=False):
            await self.hass.config_entries.async_add(entry)
        commands = []
        hass = await self.fresh_core({}, commands)
        restored = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(restored.state, ConfigEntryState.LOADED)
        self.assertEqual(er.async_get(hass).async_get(motor).id, foreign.id)
        switch = restored.runtime_data.zone_snapshot("old-a")["switch_entity_id"]
        # The native virtual switch and simulated provider share a domain.
        # Wrap the real Core dispatch so commands to the output are observable.
        native_dispatch = hass.services.async_call

        async def observed_dispatch(_services, domain, service, data=None, *args, **kwargs):
            if domain == "switch" and data and data.get("entity_id") != switch:
                target = data["entity_id"]
                commands.append((service, target))
                hass.states.async_set(target, "on" if service == "turn_on" else "off")
                return None
            return await native_dispatch(domain, service, data, *args, **kwargs)

        with patch.object(type(hass.services), "async_call", observed_dispatch):
            try:
                await native_dispatch("switch", "turn_on", {"entity_id": switch}, blocking=True)
            except HomeAssistantError:
                pass
            else:
                async with asyncio.timeout(4):
                    while ("turn_on", motor) not in commands:
                        await asyncio.sleep(0.01)
            try:
                await native_dispatch("switch", "turn_off", {"entity_id": switch}, blocking=True)
            except HomeAssistantError:
                pass
        self.assertEqual(commands, [])
        self.assertNotIn("output_identities", restored.data)

    async def test_missing_legacy_output_cannot_acquire_a_late_row_at_the_same_address(self):
        motor = "switch.fixture_p"
        registry = er.async_get(self.hass)
        registry.async_remove(motor)
        self.hass.states.async_remove(motor)
        entry = await self.seed(unproven=(motor,))
        baseline = dict(entry.data)
        self.assertIsNone(entry.runtime_data._proofs[motor])
        replacement = registry.async_get_or_create("switch", "fixture", "late_foreign", suggested_object_id="fixture_p")
        self.assertEqual(replacement.entity_id, motor)
        self.hass.states.async_set(motor, "off")
        commands = self.record_fixture_outputs()
        control = entry.runtime_data._entity_for("old-a")
        start_rejected = False
        try:
            await control.async_turn_on()
        except HomeAssistantError:
            start_rejected = True
        else:
            try:
                async with asyncio.timeout(4):
                    while ("turn_on", motor) not in commands:
                        await asyncio.sleep(0.01)
            finally:
                await control.async_turn_off()
        self.assertTrue(start_rejected, commands)
        flow, fid = await self.open_zones(entry)
        saved = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(saved.get("reason"), "unverified_legacy_binding", saved)
        self.assertEqual(dict(entry.data), baseline)
        self.assertEqual(commands, [])


    async def test_unproven_address_needs_separate_new_commission_and_old_isolation(self):
        motor = "switch.fixture_p"
        current = er.async_get(self.hass).async_get(motor)
        proofs = {target: list(self.module._output_identity(self.hass, target))
                  for target in ("switch.fixture_e", "switch.fixture_w")}
        entry = ConfigEntry(version=1, minor_version=1, domain=native.DOMAIN, title="Legacy", source="user",
                            data={"field_id": "legacy", "name": "Legacy", "mode": "independent",
                                  "zones": native.ZONES, "shared_interval": 222, "shared_duration": 22,
                                  "output_identities": proofs},
                            options={}, unique_id="legacy", discovery_keys={}, subentries_data=[])
        baseline = dict(entry.data)
        commands = self.record_fixture_outputs()
        await self.hass.config_entries.async_add(entry)
        with self.assertRaisesRegex(HomeAssistantError, "replacement_not_safe"):
            await self.hass.services.async_call(native.DOMAIN, "sync_field", {
                "entry_id": entry.entry_id, "name": "Legacy", "mode": "independent", "zones": native.ZONES,
            }, blocking=True)

        async def choose():
            flow, fid = await self.open_zones(entry)
            form = await flow.async_configure(fid, {"action": "old-a"})
            markers = {str(key): key.description or {} for key in form["data_schema"].schema}
            self.assertIn("commission_motor", markers)
            self.assertNotIn("suggested_value", markers["commission_motor"])
            self.assertNotIn("suggested_value", markers["motor"])
            row = {"name": "East", "valve": "switch.fixture_e", "interval": 234, "duration": 23, "position": 2}
            echo = await flow.async_configure(fid, row | {"motor": motor})
            self.assertEqual(echo.get("errors"), {"base": "selection_changed"}, echo)
            result = await flow.async_configure(fid, row | {"commission_motor": motor})
            self.assertEqual(result.get("step_id"), "zones", result)
            return flow, fid

        flow, fid = await choose()
        self.hass.states.async_set(motor, "on")
        result = await flow.async_configure(fid, {"action": "save"})
        self.assertEqual(result.get("reason"), "replacement_not_safe", result)
        self.assertEqual(dict(entry.data), baseline)
        self.hass.states.async_set(motor, "off")
        flow, fid = await choose()
        await flow.async_configure(fid, {"action": "save"})
        result = await flow.async_configure(fid, {"isolated": True})
        self.assertEqual(result.get("step_id"), "commission_legacy_outputs", result)
        self.hass.states.async_set(motor, "on")
        result = await flow.async_configure(fid, {"commissioned": True})
        self.assertEqual(result.get("reason"), "replacement_not_safe", result)
        self.assertEqual(dict(entry.data), baseline)
        self.assertEqual(commands, [])
        self.hass.states.async_set(motor, "off")
        for isolated, commissioned in ((False, False), (True, False), (True, True)):
            flow, fid = await choose()
            form = await flow.async_configure(fid, {"action": "save"})
            self.assertEqual(form.get("step_id"), "replace_isolated_outputs", form)
            self.assertEqual(form["description_placeholders"]["outputs"], motor)
            result = await flow.async_configure(fid, {"isolated": isolated})
            self.assertEqual(dict(entry.data), baseline)
            self.assertEqual(commands, [])
            if not isolated:
                self.assertEqual(result.get("reason"), "isolation_not_confirmed", result)
                continue
            self.assertEqual(result.get("step_id"), "commission_legacy_outputs", result)
            self.assertEqual(result["description_placeholders"]["outputs"], motor)
            result = await flow.async_configure(fid, {"commissioned": commissioned})
            if not commissioned:
                self.assertEqual(result.get("reason"), "commissioning_not_confirmed", result)
                self.assertEqual(dict(entry.data), baseline)
        self.assertEqual(result.get("reason"), "replacement_saved_restart", result)
        self.assertEqual(entry.data["output_identities"][motor][0], current.id)
        self.assertFalse(entry.runtime_data.ready)
        self.assertEqual(commands, [])
        hass = await self.fresh_core({}, commands)
        restored = hass.config_entries.async_get_entry(entry.entry_id)
        self.assertTrue(restored.runtime_data.ready)
        self.assertEqual(restored.runtime_data._proofs[motor][0], current.id)
        self.assertFalse(restored.runtime_data.zone_snapshot("old-a")["enabled"])
        self.assertEqual(commands, [])
        commissioned_calls = self.record_fixture_outputs()
        control = restored.runtime_data._entity_for("old-a")
        await control.async_turn_on()
        try:
            async with asyncio.timeout(4):
                while ("turn_on", motor) not in commissioned_calls:
                    await asyncio.sleep(0.01)
            self.assertEqual(commissioned_calls[:2], [("turn_on", "switch.fixture_e"), ("turn_on", motor)])
        finally:
            await control.async_turn_off()


if __name__ == "__main__":
    print(f"Native recovery against Home Assistant {native.CORE_VERSION}", flush=True)
    unittest.main()
