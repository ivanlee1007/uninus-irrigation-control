"""Offline P0 tests: run the real FSM with independently controlled HA reports."""
from __future__ import annotations

import asyncio
import importlib
import time
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


class Store:
    def __init__(self, hass, version, key, *, atomic_writes=False):
        self.path = hass.store_directory / key
        self.version = version
        self.key = key

    @property
    def data(self):
        if self.path.exists():
            return json.loads(self.path.read_text(encoding='utf-8'))['data']
        return None

    @data.setter
    def data(self, data):
        pending = self.path.with_suffix('.pending')
        pending.write_text(json.dumps({'version': self.version, 'key': self.key, 'data': data}),
                           encoding='utf-8')
        pending.replace(self.path)

    async def async_load(self):
        return self.data

    async def async_save(self, data):
        self.data = data


def load_runtime():
    package = '_irrigation_safety_fixture'
    modules = {name: ModuleType(name) for name in (
        package, 'homeassistant', 'homeassistant.core', 'homeassistant.helpers',
        'homeassistant.helpers.storage', 'homeassistant.exceptions',
    )}
    modules[package].__path__ = [str(Path(__file__).resolve().parents[1] /
                                    'custom_components/uninus_irrigation_control')]
    modules['homeassistant.core'].HomeAssistant = object
    modules['homeassistant.helpers.storage'].Store = Store
    modules['homeassistant.exceptions'].HomeAssistantError = type('HomeAssistantError', (Exception,), {})
    with patch.dict(sys.modules, modules):
        runtime = importlib.import_module(f'{package}.field_runtime')
        zone = importlib.import_module(f'{package}.zone')
    return runtime, zone


runtime_module, zone_module = load_runtime()


class ExistingSharedMotorPolicy(unittest.TestCase):
    def test_unrelated_changes_and_shrink_are_allowed_but_expansion_is_not(self):
        def config(members, *, unrelated=False, mode='independent'):
            return zone_module.parse_field_config({
                'field_id': 'f', 'name': 'Field', 'mode': mode,
                'shared_interval': 5, 'shared_duration': 5,
                'zones': [{'id': key, 'name': key, 'valve': f'switch.valve_{key}',
                           'motor': 'switch.shared' if key in members else None,
                           'interval': 5, 'duration': 5}
                          for key in ('a', 'b', 'c', 'd')[:4 if unrelated else 3]],
            }, legacy=True)

        old = config({'a', 'b', 'c'})
        zone_module.validate_roles(config({'a', 'b', 'c'}, unrelated=True), previous=old)
        zone_module.validate_roles(config({'a', 'b'}, unrelated=True), previous=old)
        with self.assertRaises(zone_module.ZoneDefinitionError):
            zone_module.validate_roles(config({'a', 'b', 'c', 'd'}, unrelated=True), previous=old)
        with self.assertRaises(zone_module.ZoneDefinitionError):
            zone_module.validate_roles(old, previous=config({'a', 'b', 'c'}, mode='linked'))
VALVE = 'switch.valve'
MOTOR = 'switch.motor'
OTHER_VALVE = 'switch.other_valve'
OTHER_MOTOR = 'switch.other_motor'
V_ON = ('on', VALVE)
V_OFF = ('off', VALVE)
M_ON = ('on', MOTOR)
M_OFF = ('off', MOTOR)


class Relays:
    def __init__(self):
        self.states = {}
        self.calls = []
        self.completed = []
        self.handlers = {}
        self.entered = {}
        self.serial = 0
        for entity in (VALVE, MOTOR, OTHER_VALVE, OTHER_MOTOR):
            self.report(entity, 'off')

    def report(self, entity, state):
        self.serial += 1
        previous = self.states.get(entity)
        if previous is not None and previous.state == state:
            previous.last_reported = self.serial  # HA can update same-state reports in place.
        else:
            self.states[entity] = SimpleNamespace(state=state, last_reported=self.serial)

    def entered_event(self, command):
        return self.entered.setdefault(command, asyncio.Event())

    async def async_call(self, domain, service, data, *, blocking):
        assert domain == 'switch' and blocking
        state, entity = service.removeprefix('turn_'), data['entity_id']
        command = (state, entity)
        self.calls.append(command)
        self.entered_event(command).set()
        handler = self.handlers.get(command)
        if handler is None:
            self.report(entity, state)
        else:
            await handler()
        self.completed.append(command)


async def no_report():
    """Service completes successfully without reporting a new output state."""


class RuntimeSafetyTests(unittest.IsolatedAsyncioTestCase):
    def make_runtime(self, mode='independent', duration=1, interval=600, *,
                     shared_motor=False, same_relay=False):
        relays = Relays()
        zone = zone_module.Zone('z', 'zone', VALVE, VALVE if same_relay else MOTOR, interval, duration)
        other = zone_module.Zone('other', 'other', OTHER_VALVE,
                                 MOTOR if shared_motor else OTHER_MOTOR, interval, duration)
        config = zone_module.FieldConfig('fake', 'test', mode, (zone, other), interval, duration)
        hass = SimpleNamespace(data={}, states=relays.states, services=relays, async_create_task=asyncio.create_task,
                               async_add_executor_job=asyncio.to_thread,
                               store_directory=Path(self.enterContext(tempfile.TemporaryDirectory(
                                   dir=os.environ.get('TMPDIR')))))
        return runtime_module.FieldRuntime(hass, config), relays, zone

    def setUp(self):
        for name in ('MOTOR_WAIT_TIMEOUT', 'MOTOR_OFF_TIMEOUT', 'VALVE_WAIT_TIMEOUT', 'VALVE_OFF_TIMEOUT'):
            self.enterContext(patch.object(runtime_module, name, 0.03))

    async def test_timing_bounds_and_zero_interval_policy(self):
        runtime, _, _ = self.make_runtime(mode='linked', duration=1, interval=0)
        valid = runtime.config.as_dict()
        self.assertEqual(zone_module.parse_field_config(valid).shared_interval, 0)
        for bad in (False, 0, 0.5, float('nan'), float('inf'), -1, 2147483648):
            with self.subTest(bad=bad), self.assertRaises(zone_module.ZoneDefinitionError):
                zone_module.parse_field_config(valid | {'shared_duration': bad})
        for mode in ('independent', 'linked_independent'):
            zones = [z | {'duration': 0} for z in valid['zones']]
            with self.subTest(mode=mode), self.assertRaises(zone_module.ZoneDefinitionError):
                zone_module.parse_field_config(valid | {'mode': mode, 'zones': zones})
        self.assertEqual(zone_module.parse_field_config(valid | {'zones': [], 'shared_duration': 0}).zones, ())

    async def test_empty_linked_draft_cannot_enable_or_restore(self):
        runtime, relays, _ = self.make_runtime(mode='linked')
        runtime.config = zone_module.FieldConfig('fake', 'draft', 'linked', (), 0, 0)
        runtime.store.data = {'field': {'enabled': True, 'phase': 'pause'}}
        # Stop the old implementation from entering a non-yielding empty loop.
        with patch.object(runtime, '_start_linked_task') as spawn:
            await runtime.resume_after_restart()
            spawn.assert_not_called()
            with self.assertRaises(runtime_module.HomeAssistantError):
                await runtime.enable_field()
        self.assertEqual(relays.calls, [])

    async def test_cross_field_claim_survives_failed_unload_until_retry(self):
        first, relays, _ = self.make_runtime(duration=600)
        second_config = zone_module.FieldConfig('second', 'second', 'independent', first.config.zones, 0, 0)
        second = runtime_module.FieldRuntime(first.hass, second_config)
        await first.enable_zone('z')
        await asyncio.wait_for(relays.entered_event(M_ON).wait(), 1)
        try:
            relays.handlers[M_OFF] = no_report
            with self.assertRaises(runtime_module.HomeAssistantError):
                await first.shutdown()
            with self.assertRaises(runtime_module.HomeAssistantError):
                await second.enable_zone('z')
            self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF])
            del relays.handlers[M_OFF]
            await first.shutdown()
            await second.enable_zone('z')
        finally:
            relays.handlers.pop(M_OFF, None)
            await first.shutdown()
            await second.shutdown()

    async def test_watering_deadline_closes_outputs_while_checkpoint_is_held(self):
        runtime, relays, _ = self.make_runtime(duration=1)
        held, release = asyncio.Event(), asyncio.Event()
        save = runtime.store.async_save

        async def hold_watering(data):
            if data['zones']['z']['phase'] == 'watering':
                held.set()
                await release.wait()
            await save(data)

        with patch.object(runtime.store, 'async_save', hold_watering):
            await runtime.enable_zone('z')
            try:
                await asyncio.wait_for(held.wait(), 1)
                self.assertEqual(relays.calls, [V_ON, M_ON])
                await asyncio.wait_for(relays.entered_event(V_OFF).wait(), 1.6)
                self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
                self.assertFalse(runtime._zone_task['z'].done())
            finally:
                release.set()
                await runtime.disable_zone('z')

    async def test_linked_handoff_rechecks_off_after_joining_watering_checkpoint(self):
        runtime, relays, _ = self.make_runtime(mode='linked', duration=1, interval=0)
        held, release = asyncio.Event(), asyncio.Event()
        save = runtime.store.async_save

        closure_returned = asyncio.Event()
        close = runtime._close_zone

        async def observe_closure(zone):
            result = await close(zone)
            closure_returned.set()
            return result

        async def hold_first_watering(data):
            if data['field']['phase'] == 'watering' and not held.is_set():
                held.set()
                await release.wait()
            await save(data)

        with (patch.object(runtime.store, 'async_save', hold_first_watering),
              patch.object(runtime, '_close_zone', observe_closure)):
            await runtime.enable_field()
            try:
                await asyncio.wait_for(held.wait(), 1)
                await asyncio.wait_for(closure_returned.wait(), 2)
                self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
                relays.report(MOTOR, 'unavailable')
                release.set()
                await asyncio.wait_for(asyncio.shield(runtime._linked_task), 0.5)
                self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
                self.assertTrue(runtime.snapshot()['closure_unconfirmed'])
                self.assertEqual(runtime.snapshot()['phase'], 'error')
            finally:
                release.set()
                relays.report(MOTOR, 'off')
                await runtime.disable_field()

    @staticmethod
    async def run_claimed_cycle(runtime, zone):
        key = runtime._key(zone)
        runtime._claim_outputs(key, (zone,))
        return await runtime._run_zone_cycle(zone, 1)


    async def test_linked_shared_mode_pauses_once_per_round(self):
        """Shared-timing linked mode: zones serve back-to-back inside a round;
        the shared interval follows the whole round (not each zone)."""
        runtime, relays, _ = self.make_runtime(mode='linked', duration=1, interval=3)
        await runtime.enable_field()
        try:
            # Zone 2's valve is dispatched right after zone 1 finishes (~1s),
            # not after a 3s per-zone pause (~4s).
            started = time.monotonic()
            await asyncio.wait_for(relays.entered_event(('on', OTHER_VALVE)).wait(), 5)
            self.assertLess(time.monotonic() - started, 2.0)

            # After the last zone completes, the single shared interval begins
            # with both zones marked done.
            deadline = time.monotonic() + 5
            while runtime.phase != 'pause' and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            self.assertEqual(runtime.phase, 'pause')
            snap = runtime.snapshot()
            self.assertEqual([z['status'] for z in snap['zones']], ['done', 'done'])
            self.assertGreater(snap['remaining'], 0)

            # After the interval the round restarts at the first zone.
            deadline = time.monotonic() + 5
            while relays.calls.count(('on', VALVE)) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            self.assertEqual(relays.calls.count(('on', VALVE)), 2)
        finally:
            await runtime.disable_field()

    async def test_linked_zero_interval_reuses_pump_only_after_confirmed_closure(self):
        for mode in ('linked', 'linked_independent'):
            with self.subTest(mode=mode):
                runtime, relays, _ = self.make_runtime(mode=mode, duration=1, interval=0, shared_motor=True)
                motor_twice = asyncio.Event()

                async def report_motor_on():
                    relays.report(MOTOR, 'on')
                    if relays.calls.count(M_ON) == 2:
                        motor_twice.set()

                relays.handlers[M_ON] = report_motor_on
                await runtime.enable_field()
                try:
                    await asyncio.wait_for(motor_twice.wait(), 2)
                    self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF, ('on', OTHER_VALVE), M_ON])
                    self.assertIn(V_OFF, relays.completed)
                finally:
                    await runtime.disable_field()
                self.assertEqual(relays.calls[-2:], [M_OFF, ('off', OTHER_VALVE)])

    async def test_boot_recovery_with_unknown_active_zone_requires_all_outputs_off(self):
        runtime, relays, _ = self.make_runtime(mode='linked')
        runtime.store.data = {'field': {'enabled': True, 'phase': 'watering', 'touched': True}}
        relays.report(MOTOR, 'on')
        relays.report(OTHER_MOTOR, 'unavailable')
        await runtime.resume_after_restart()
        self.assertEqual(runtime.snapshot()['phase'], 'error')
        self.assertEqual(relays.calls, [])
        relays.report(MOTOR, 'off')
        with self.assertRaises(runtime_module.HomeAssistantError):
            await runtime.disable_field()
        self.assertTrue(runtime.store.data['field']['touched'])
        relays.report(OTHER_MOTOR, 'off')
        await runtime.disable_field()
        self.assertEqual(relays.calls, [])

    async def test_cross_field_lease_waits_for_stop_checkpoint(self):
        first, relays, _ = self.make_runtime(duration=600)
        second_config = zone_module.FieldConfig('second', 'second', 'independent', first.config.zones, 0, 0)
        second = runtime_module.FieldRuntime(first.hass, second_config)
        await first.enable_zone('z')
        await asyncio.wait_for(relays.entered_event(M_ON).wait(), 1)
        held, release = asyncio.Event(), asyncio.Event()
        save = first.store.async_save

        async def hold_idle(data):
            if data['zones']['z']['phase'] == 'idle':
                held.set()
                await release.wait()
            await save(data)

        with patch.object(first.store, 'async_save', hold_idle):
            stop = asyncio.create_task(first.disable_zone('z'))
            try:
                await asyncio.wait_for(held.wait(), 1)
                with self.assertRaises(runtime_module.HomeAssistantError):
                    await second.enable_zone('z')
                self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
            finally:
                release.set()
                await asyncio.wait_for(stop, 1)
                await second.shutdown()

    async def test_cycle_holds_valve_open_when_motor_off_is_unconfirmed(self):
        runtime, relays, zone = self.make_runtime()
        relays.handlers[M_OFF] = no_report
        self.assertFalse(await self.run_claimed_cycle(runtime, zone))
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF])
        self.assertIn(M_OFF, relays.completed)  # Service success is not OFF feedback.
        self.assertEqual(relays.states[VALVE].state, 'on')
        self.assertEqual(runtime.zone_snapshot('z')['phase'], 'error')

    async def test_linked_closure_fault_halts_following_zones_and_retries_only_owned(self):
        runtime, relays, _ = self.make_runtime(mode='linked', interval=0)
        relays.handlers[V_OFF] = no_report
        await runtime.enable_field()
        await asyncio.wait_for(relays.entered_event(V_OFF).wait(), 2)
        await asyncio.wait_for(asyncio.shield(runtime._linked_task), 0.5)
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
        self.assertFalse(runtime.snapshot()['enabled'])
        self.assertEqual(runtime.snapshot()['phase'], 'error')
        self.assertTrue(runtime.snapshot()['closure_unconfirmed'])
        self.assertEqual(runtime.snapshot()['zones'][0]['status'], 'failed')
        self.assertEqual(runtime.store.data['field']['phase'], 'error')
        with self.assertRaises(runtime_module.HomeAssistantError):
            await runtime.enable_field()
        with self.assertRaises(runtime_module.HomeAssistantError):
            await runtime.disable_field()
        self.assertEqual(relays.calls[-1], V_OFF)
        del relays.handlers[V_OFF]
        await runtime.disable_field()
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF, V_OFF, V_OFF])
        self.assertFalse(runtime.snapshot()['closure_unconfirmed'])
        self.assertEqual(runtime.snapshot()['phase'], 'idle')

    async def check_motor_feedback_loss_during_valve_closure(self, mode):
        runtime, relays, _ = self.make_runtime(mode=mode, interval=0)
        linked = mode == 'linked'
        enable = runtime.enable_field if linked else lambda: runtime.enable_zone('z')
        stop = runtime.disable_field if linked else lambda: runtime.disable_zone('z')
        snapshot = runtime.snapshot if linked else lambda: runtime.zone_snapshot('z')
        release = asyncio.Event()
        forbidden_on = asyncio.Event()

        async def valve_off_then_motor_feedback_lost():
            self.assertIn(M_OFF, relays.completed)
            self.assertEqual(relays.states[MOTOR].state, 'off')
            relays.report(VALVE, 'off')
            relays.report(MOTOR, 'unavailable')

        async def hold_forbidden_on():
            forbidden_on.set()
            await release.wait()
            relays.report(OTHER_VALVE if linked else VALVE, 'on')

        async def first_valve_on_only():
            if relays.calls.count(V_ON) == 1:
                relays.report(VALVE, 'on')
            else:
                await hold_forbidden_on()

        relays.handlers[V_OFF] = valve_off_then_motor_feedback_lost
        relays.handlers[('on', OTHER_VALVE) if linked else V_ON] = (
            hold_forbidden_on if linked else first_valve_on_only)
        await enable()
        worker = runtime._linked_task if linked else runtime._zone_task['z']
        unexpected = asyncio.create_task(forbidden_on.wait())
        try:
            done, _ = await asyncio.wait((worker, unexpected), timeout=2,
                                         return_when=asyncio.FIRST_COMPLETED)
            self.assertTrue(done, 'neither a safety halt nor an unsafe ON was observed')
            self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF],
                             'issued ON with unresolved closure')
            await worker
        finally:
            unexpected.cancel()
            await asyncio.gather(unexpected, return_exceptions=True)
            if not worker.done():
                stopping = asyncio.create_task(stop())
                await asyncio.sleep(0)
                relays.handlers.pop(V_OFF)
                relays.report(MOTOR, 'off')
                release.set()
                await asyncio.wait_for(stopping, 1)

        state = snapshot()
        self.assertFalse(state['enabled'])
        self.assertEqual(state['phase'], 'error')
        self.assertTrue(state['closure_unconfirmed'])
        if linked:
            self.assertEqual(state['current_zone_id'], 'z')
            self.assertEqual([z['status'] for z in state['zones']], ['failed', 'pending'])
        saved = runtime.store.data['field'] if linked else runtime.store.data['zones']['z']
        self.assertFalse(saved['enabled'])
        self.assertEqual(saved['phase'], 'error')
        with self.assertRaises(runtime_module.HomeAssistantError):
            await enable()

        # Neither a cached OFF nor successful service completion confirms the retry.
        relays.report(MOTOR, 'off')
        relays.handlers[M_OFF] = no_report
        with self.assertRaises(runtime_module.HomeAssistantError):
            await stop()
        self.assertTrue(snapshot()['closure_unconfirmed'])
        self.assertEqual(snapshot()['phase'], 'error')
        del relays.handlers[M_OFF]
        await stop()
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF, M_OFF, M_OFF])
        self.assertEqual(relays.states[VALVE].state, 'off')
        self.assertFalse(snapshot()['closure_unconfirmed'])
        self.assertEqual(snapshot()['phase'], 'idle')

    async def test_linked_handoff_halts_if_motor_off_feedback_is_lost_during_valve_close(self):
        await self.check_motor_feedback_loss_during_valve_closure('linked')

    async def test_independent_repeat_halts_if_motor_off_feedback_is_lost_during_valve_close(self):
        await self.check_motor_feedback_loss_during_valve_closure('independent')

    async def check_drain_while_opening(self, mode, shutdown):
        runtime, relays, _ = self.make_runtime(mode=mode, duration=600)
        release = asyncio.Event()

        async def late_valve_on():
            await release.wait()
            relays.report(VALVE, 'on')

        relays.handlers[V_ON] = late_valve_on
        enable = runtime.enable_field if mode == 'linked' else lambda: runtime.enable_zone('z')
        stop = runtime.shutdown if shutdown else (
            runtime.disable_field if mode == 'linked' else lambda: runtime.disable_zone('z'))
        await enable()
        worker = runtime._linked_task if mode == 'linked' else runtime._zone_task['z']
        await asyncio.wait_for(relays.entered_event(V_ON).wait(), 0.5)
        stopping = asyncio.create_task(stop())
        try:
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertFalse(stopping.done(), 'stop returned while HA valve ON service was held')
            self.assertEqual(relays.calls, [V_ON])
        finally:
            release.set()
            await asyncio.wait_for(stopping, 0.5)
            await asyncio.wait_for(asyncio.shield(worker), 0.5)
        self.assertEqual(relays.calls, [V_ON, V_OFF])
        if shutdown:
            with self.assertRaises(runtime_module.HomeAssistantError):
                await enable()
            self.assertEqual(relays.calls, [V_ON, V_OFF])

    async def test_zone_stop_drains_late_valve_opening_before_return(self):
        await self.check_drain_while_opening('independent', False)

    async def test_linked_stop_drains_late_valve_opening_before_return(self):
        await self.check_drain_while_opening('linked', False)

    async def test_shutdown_drains_late_valve_opening_and_retires_runtime(self):
        await self.check_drain_while_opening('linked', True)

    async def test_stop_wakes_long_watering_without_touching_idle_outputs(self):
        runtime, relays, _ = self.make_runtime(duration=600)
        relays.report(OTHER_VALVE, 'on')
        relays.report(OTHER_MOTOR, 'on')
        await runtime.enable_zone('z')
        worker = runtime._zone_task['z']
        await asyncio.wait_for(relays.entered_event(M_ON).wait(), 0.5)
        await asyncio.wait_for(runtime.disable_zone('z'), 0.3)
        self.assertTrue(worker.done())
        await runtime.shutdown()
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
        self.assertEqual(runtime.zone_snapshot('z')['phase'], 'idle')

    async def test_concurrent_enable_waits_for_stop_and_duplicate_on_preserves_phase(self):
        runtime, relays, _ = self.make_runtime(mode='linked', duration=600)
        release = asyncio.Event()
        self.addCleanup(release.set)

        async def held_off():
            await release.wait()
            relays.report(MOTOR, 'off')

        relays.handlers[M_OFF] = held_off
        watering = asyncio.Event()

        def publish():
            if runtime.snapshot()['phase'] == 'watering':
                watering.set()

        runtime.add_entity('__field__', SimpleNamespace(async_write_ha_state=publish))
        await runtime.enable_field()
        await asyncio.wait_for(watering.wait(), 0.5)
        old_worker = runtime._linked_task
        await runtime.enable_field()
        self.assertEqual(runtime.snapshot()['phase'], 'watering')
        self.assertEqual(runtime.snapshot()['current_zone_id'], 'z')
        stopping = asyncio.create_task(runtime.disable_field())
        await asyncio.wait_for(relays.entered_event(M_OFF).wait(), 0.5)
        starting = asyncio.create_task(runtime.enable_field())
        try:
            await asyncio.sleep(0)
            self.assertFalse(starting.done())
            self.assertFalse(runtime.enabled)
            self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF])
        finally:
            release.set()
            await asyncio.wait_for(stopping, 0.5)
            await asyncio.wait_for(starting, 0.5)
            await runtime.shutdown()
        self.assertTrue(old_worker.done())
        self.assertIsNot(runtime._linked_task, old_worker)
        self.assertEqual(relays.calls[:4], [V_ON, M_ON, M_OFF, V_OFF])

    async def test_missing_motor_on_report_does_not_accept_cached_motor_off(self):
        runtime, relays, zone = self.make_runtime()
        relays.handlers[M_ON] = no_report
        relays.handlers[M_OFF] = no_report
        self.assertFalse(await self.run_claimed_cycle(runtime, zone))
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF])
        self.assertIn(M_OFF, relays.completed)
        self.assertTrue(runtime.zone_snapshot('z')['closure_unconfirmed'])
        del relays.handlers[M_OFF]
        await runtime.disable_zone('z')  # same-value fresh OFF report permits closure
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, M_OFF, V_OFF])
        self.assertFalse(runtime.zone_snapshot('z')['closure_unconfirmed'])

    async def test_failed_valve_on_with_late_effect_cleans_only_the_valve(self):
        runtime, relays, zone = self.make_runtime()

        async def failed_on():
            relays.report(VALVE, 'on')
            raise RuntimeError('fake service failed after the relay changed')

        relays.handlers[V_ON] = failed_on
        self.assertFalse(await self.run_claimed_cycle(runtime, zone))
        self.assertEqual(relays.calls, [V_ON, V_OFF])
        self.assertFalse(runtime.zone_snapshot('z')['closure_unconfirmed'])

    async def test_normal_cycle_waits_for_motor_off_report_before_valve_off(self):
        runtime, relays, zone = self.make_runtime()
        relays.handlers[M_OFF] = no_report
        self.enterContext(patch.object(runtime_module, 'MOTOR_OFF_TIMEOUT', 1))
        cycle = asyncio.create_task(self.run_claimed_cycle(runtime, zone))
        await asyncio.wait_for(relays.entered_event(M_OFF).wait(), 2)
        try:
            self.assertIn(M_OFF, relays.completed)
            self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF])
        finally:
            relays.report(MOTOR, 'off')
            self.assertTrue(await asyncio.wait_for(cycle, 1))
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
        self.assertFalse(runtime.zone_snapshot('z')['closure_unconfirmed'])

    async def test_shutdown_refuses_unconfirmed_motor_off_and_allows_stop_retry(self):
        runtime, relays, _ = self.make_runtime(duration=600)
        relays.handlers[M_OFF] = no_report
        await runtime.enable_zone('z')
        await asyncio.wait_for(relays.entered_event(M_ON).wait(), 0.5)
        with self.assertRaises(runtime_module.HomeAssistantError):
            await runtime.shutdown()
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF])
        self.assertEqual(runtime.zone_snapshot('z')['phase'], 'error')
        self.assertTrue(runtime.zone_snapshot('z')['closure_unconfirmed'])
        del relays.handlers[M_OFF]
        await runtime.shutdown()
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, M_OFF, V_OFF])

    async def test_worker_cancellation_cannot_retract_inflight_valve_service(self):
        runtime, relays, _ = self.make_runtime(duration=600)
        release = asyncio.Event()
        provider_cancelled = asyncio.Event()

        async def held_on():
            try:
                await release.wait()
            except asyncio.CancelledError:
                provider_cancelled.set()
                raise
            relays.report(VALVE, 'on')

        relays.handlers[V_ON] = held_on
        await runtime.enable_zone('z')
        await asyncio.wait_for(relays.entered_event(V_ON).wait(), 0.5)
        worker = runtime._zone_task['z']
        worker.cancel()
        try:
            await asyncio.sleep(0)
            self.assertFalse(provider_cancelled.is_set())
            self.assertEqual(relays.calls, [V_ON])
        finally:
            release.set()
            await asyncio.wait_for(runtime.disable_zone('z'), 0.5)
        self.assertTrue(worker.done())
        self.assertEqual(relays.calls, [V_ON, V_OFF])

    async def test_stop_fences_motor_service_that_has_not_entered(self):
        runtime, relays, _ = self.make_runtime(duration=600)
        stop_tasks = []

        turn_on = runtime._turn_on

        async def queue_stop_before_dispatch(zone, entity, wait, **kwargs):
            if entity == MOTOR:
                stop_tasks.append(asyncio.create_task(runtime.disable_zone('z')))
            return await turn_on(zone, entity, wait, **kwargs)

        runtime._turn_on = queue_stop_before_dispatch
        await runtime.enable_zone('z')
        worker = runtime._zone_task['z']
        await asyncio.wait_for(asyncio.shield(worker), 0.5)
        self.assertEqual(len(stop_tasks), 1)
        await asyncio.wait_for(stop_tasks[0], 0.5)
        # Motor admission either enters synchronously before the stop intent, or is fenced.
        # Schedule Stop just before the real queued motor ON dispatch.
        self.assertEqual(relays.calls, [V_ON, V_OFF])

    async def test_concurrent_independent_zones_cannot_use_same_motor(self):
        runtime, relays, _ = self.make_runtime(duration=600, shared_motor=True)
        await runtime.enable_zone('z')
        await asyncio.wait_for(relays.entered_event(M_ON).wait(), 0.5)
        try:
            with self.assertRaises(runtime_module.HomeAssistantError):
                await runtime.enable_zone('other')
        finally:
            await runtime.shutdown()
        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])

    async def test_one_relay_cannot_be_both_valve_and_motor(self):
        runtime, relays, _ = self.make_runtime(same_relay=True)
        try:
            with self.assertRaises(runtime_module.HomeAssistantError):
                await runtime.enable_zone('z')
        finally:
            await runtime.shutdown()
        self.assertEqual(relays.calls, [])

    async def test_linked_run_advances_after_confirmed_closure(self):
        runtime, relays, _ = self.make_runtime(mode='linked', interval=0)
        second_opening = ('on', OTHER_VALVE)
        release = asyncio.Event()

        async def held_second_valve():
            await release.wait()
            relays.report(OTHER_VALVE, 'on')

        relays.handlers[second_opening] = held_second_valve
        await runtime.enable_field()
        await asyncio.wait_for(relays.entered_event(second_opening).wait(), 2)
        stopping = asyncio.create_task(runtime.disable_field())
        try:
            self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF, second_opening])
            self.assertEqual([z['status'] for z in runtime.snapshot()['zones']], ['done', 'active'])
        finally:
            await asyncio.sleep(0)
            release.set()
            await asyncio.wait_for(stopping, 0.5)
        self.assertEqual(relays.calls[-1], ('off', OTHER_VALVE))
        self.assertEqual(runtime.snapshot()['phase'], 'idle')

    async def test_cancelled_stop_waiter_does_not_cancel_owned_cleanup(self):
        runtime, relays, _ = self.make_runtime(duration=600)
        release = asyncio.Event()
        self.addCleanup(release.set)

        async def held_on():
            await release.wait()
            relays.report(VALVE, 'on')

        relays.handlers[V_ON] = held_on
        await runtime.enable_zone('z')
        await asyncio.wait_for(relays.entered_event(V_ON).wait(), 0.5)
        worker = runtime._zone_task['z']
        stopping = asyncio.create_task(runtime.disable_zone('z'))
        await asyncio.sleep(0)
        stopping.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await stopping
        self.assertFalse(worker.done())
        release.set()
        # A second caller joins the same cleanup, not a second motor/valve service.
        await asyncio.wait_for(runtime.disable_zone('z'), 0.5)
        self.assertEqual(relays.calls, [V_ON, V_OFF])
        self.assertEqual(runtime.zone_snapshot('z')['phase'], 'idle')

    async def test_conflicting_persisted_zone_permissions_do_not_start_outputs(self):
        runtime, relays, _ = self.make_runtime(shared_motor=True)
        runtime.store.data = {'zones': {'z': {'enabled': True}, 'other': {'enabled': True}}}
        await runtime.resume_after_restart()
        self.assertEqual(relays.calls, [])
        for zid in ('z', 'other'):
            self.assertFalse(runtime.zone_snapshot(zid)['enabled'])
            self.assertEqual(runtime.zone_snapshot(zid)['phase'], 'error')
        await runtime.shutdown()
        self.assertEqual(relays.calls, [])

    @staticmethod
    def control(runtime, mode):
        if mode == 'linked':
            return runtime.enable_field, runtime.disable_field, runtime.snapshot, lambda: runtime._linked_task
        return (lambda: runtime.enable_zone('z'), lambda: runtime.disable_zone('z'),
                lambda: runtime.zone_snapshot('z'), lambda: runtime._zone_task.get('z'))

    @staticmethod
    def saved_control(data, mode):
        return data['field'] if mode == 'linked' else data['zones']['z']

    async def test_watering_write_failure_closes_and_requires_explicit_recovery(self):
        for mode in ('linked', 'independent'):
            with self.subTest(mode=mode):
                runtime, relays, _ = self.make_runtime(mode, duration=600, interval=0)
                start, stop, status, worker = self.control(runtime, mode)
                real_save = runtime.store.async_save
                attempted = []

                async def fail_watering(data):
                    phase = self.saved_control(data, mode)['phase']
                    attempted.append(phase)
                    if phase == 'watering':
                        self.assertEqual(relays.calls, [V_ON, M_ON])
                        raise OSError('injected watering write failure')
                    await real_save(data)

                with patch.object(runtime.store, 'async_save', fail_watering):
                    await start()
                    failure = (await asyncio.wait_for(asyncio.gather(worker(), return_exceptions=True), 1))[0]
                self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
                self.assertFalse(status()['enabled'], 'worker exited but control still reports enabled')
                self.assertEqual(status()['phase'], 'error')
                self.assertIsNone(failure, 'write failure must be owned by the runtime')
                self.assertFalse(status()['closure_unconfirmed'])
                self.assertFalse(status()['persistence_unconfirmed'])
                saved = self.saved_control(runtime.store.data, mode)
                self.assertEqual((saved['enabled'], saved['phase']), (False, 'error'))
                self.assertEqual(attempted.count('error'), 1)
                with self.assertRaises(runtime_module.HomeAssistantError):
                    await start()
                self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
                await stop()
                self.assertEqual(status()['phase'], 'idle')
                relays.entered_event(M_ON).clear()
                await start()
                try:
                    await asyncio.wait_for(relays.entered_event(M_ON).wait(), 1)
                    self.assertEqual(relays.calls.count(M_ON), 2)
                finally:
                    await stop()

    async def test_unconfirmed_writes_leave_active_breadcrumb_and_restart_never_energizes(self):
        for mode in ('linked', 'independent'):
            for fault in ('raised', 'silent', 'closing'):
                with self.subTest(mode=mode, fault=fault):
                    runtime, relays, _ = self.make_runtime(mode, duration=600)
                    start, stop, status, worker = self.control(runtime, mode)
                    real_save = runtime.store.async_save
                    active = asyncio.Event()
                    rejected = []

                    async def fail_from_active(data):
                        phase = self.saved_control(data, mode)['phase']
                        if phase == 'watering' and fault == 'closing':
                            await real_save(data)
                            active.set()
                        elif phase in ('watering', 'error') or (fault == 'closing' and active.is_set()):
                            rejected.append(phase)
                            if fault != 'silent':
                                raise OSError('injected persistent write failure')
                        else:
                            await real_save(data)

                    with patch.object(runtime.store, 'async_save', fail_from_active):
                        await start()
                        if fault == 'closing':
                            await asyncio.wait_for(active.wait(), 1)
                            stopped = (await asyncio.gather(stop(), return_exceptions=True))[0]
                        failure = (await asyncio.wait_for(asyncio.gather(worker(), return_exceptions=True), 1))[0]
                        self.assertEqual(relays.calls, [V_ON, M_ON, M_OFF, V_OFF])
                        self.assertFalse(status()['enabled'], 'active Store fault left stale enable')
                        self.assertEqual(status()['phase'], 'error')
                        self.assertIsNone(failure)
                        self.assertFalse(status()['closure_unconfirmed'])
                        self.assertTrue(status()['persistence_unconfirmed'])
                        self.assertEqual(rejected, ['idle'] if fault == 'closing' else ['watering', 'error'])
                        if fault == 'closing':
                            self.assertIsInstance(stopped, runtime_module.HomeAssistantError)
                        before = runtime.store.path.read_bytes()
                        with self.assertRaises(runtime_module.HomeAssistantError):
                            await start()
                        self.assertEqual(runtime.store.path.read_bytes(), before)

                    reboot, fresh, _ = self.make_runtime(mode, duration=600)
                    reboot.store.path = runtime.store.path  # Fresh Store instance, same persisted bytes.
                    self.assertEqual(reboot.store.path.read_bytes(), before)
                    self.assertEqual(self.saved_control(reboot.store.data, mode)['phase'],
                                     'watering' if fault == 'closing' else 'valve_opening')
                    _, _, reboot_state, reboot_worker = self.control(reboot, mode)
                    await reboot.resume_after_restart()
                    try:
                        await asyncio.sleep(0.02)
                        self.assertEqual(fresh.calls, [], 'stale active snapshot auto-energized on reboot')
                        self.assertIsNone(reboot_worker())
                        self.assertFalse(reboot_state()['enabled'])
                        self.assertEqual(reboot_state()['phase'], 'error')
                    finally:
                        if reboot_worker() is not None:
                            await reboot.shutdown()

    async def test_legacy_enabled_error_requires_checked_stop_then_explicit_start(self):
        for mode in ('linked', 'independent'):
            with self.subTest(mode=mode):
                runtime, relays, _ = self.make_runtime(mode, duration=600)
                start, stop, status, worker = self.control(runtime, mode)
                fault = {'enabled': True, 'phase': 'error', 'remaining': 10, 'current_zone_id': 'z'}
                runtime.store.data = {'field': fault} if mode == 'linked' else {'zones': {'z': fault}}
                relays.report(MOTOR, 'unavailable')
                await runtime.resume_after_restart()
                try:
                    await asyncio.sleep(0.02)
                    self.assertEqual(relays.calls, [], 'legacy enabled/error snapshot auto-energized')
                    self.assertIsNone(worker())
                    self.assertFalse(status()['enabled'])
                    self.assertEqual(status()['phase'], 'error')
                    self.assertEqual(status()['remaining'], 0)
                    with self.assertRaises(runtime_module.HomeAssistantError):
                        await start()
                    with self.assertRaises(runtime_module.HomeAssistantError):
                        await stop()
                    self.assertEqual(relays.calls, [])
                    relays.report(MOTOR, 'off')
                    await stop()
                    self.assertEqual(relays.calls, [])
                    await start()
                    await asyncio.wait_for(relays.entered_event(M_ON).wait(), 1)
                finally:
                    relays.report(MOTOR, 'off')
                    if worker() is not None:
                        await stop()

    async def test_recovery_stop_rejects_feedback_regression_during_store(self):
        for mode in ('linked', 'independent'):
            for compensation in ('stable-on', 'returns-off', 'write-fails'):
                with self.subTest(mode=mode, compensation=compensation):
                    runtime, relays, _ = self.make_runtime(mode, duration=600)
                    start, stop, status, worker = self.control(runtime, mode)
                    fault = {'enabled': True, 'phase': 'error', 'current_zone_id': 'z'}
                    runtime.store.data = {'field': fault} if mode == 'linked' else {'zones': {'z': fault}}
                    await runtime.resume_after_restart()
                    entered, release = asyncio.Event(), asyncio.Event()
                    compensating, finish = asyncio.Event(), asyncio.Event()
                    real_save = runtime.store.async_save
                    phases = []

                    async def held_save(data):
                        phase = self.saved_control(data, mode)['phase']
                        phases.append(phase)
                        if phase == 'idle':
                            entered.set()
                            await release.wait()
                        elif phase == 'error':
                            compensating.set()
                            await finish.wait()
                            if compensation == 'write-fails':
                                raise OSError('injected recovery checkpoint failure')
                        await real_save(data)

                    with patch.object(runtime.store, 'async_save', held_save):
                        stopping = asyncio.create_task(stop())
                        waiting = asyncio.create_task(compensating.wait())
                        try:
                            await asyncio.wait_for(entered.wait(), 1)
                            relays.report(MOTOR, 'on')
                            release.set()
                            done, _ = await asyncio.wait((stopping, waiting), timeout=1,
                                                         return_when=asyncio.FIRST_COMPLETED)
                            self.assertTrue(done, 'neither compensation nor Stop completed')
                            if waiting in done and compensation == 'returns-off':
                                relays.report(MOTOR, 'off')
                        finally:
                            release.set()
                            finish.set()
                            waiting.cancel()
                            await asyncio.gather(waiting, return_exceptions=True)
                            result = (await asyncio.wait_for(
                                asyncio.gather(stopping, return_exceptions=True), 1))[0]
                    self.assertIsInstance(result, runtime_module.HomeAssistantError,
                                          'Stop confirmed using stale OFF feedback')
                    self.assertEqual(phases, ['idle', 'error'])
                    self.assertEqual((status()['enabled'], status()['phase']), (False, 'error'))
                    self.assertEqual(status()['persistence_unconfirmed'], compensation == 'write-fails')
                    with self.assertRaises(runtime_module.HomeAssistantError):
                        await start()
                    self.assertIsNone(worker())
                    self.assertEqual(relays.calls, [])
                    data = json.loads(runtime.store.path.read_bytes())['data']
                    saved = self.saved_control(data, mode)
                    self.assertFalse(saved['enabled'])
                    self.assertEqual(saved['phase'], 'idle' if compensation == 'write-fails' else 'error')
                    reboot, fresh, _ = self.make_runtime(mode)
                    reboot.store.path = runtime.store.path
                    await reboot.resume_after_restart()
                    reboot_start, _, _, reboot_worker = self.control(reboot, mode)
                    self.assertIsNone(reboot_worker())
                    self.assertEqual(fresh.calls, [])
                    if compensation != 'write-fails':
                        with self.assertRaises(runtime_module.HomeAssistantError):
                            await reboot_start()

    async def test_first_start_after_recovery_rechecks_feedback_after_store(self):
        for mode in ('linked', 'independent'):
            for blocked_phase in ('idle', 'valve_opening'):
                with self.subTest(mode=mode, blocked_phase=blocked_phase):
                    runtime, relays, _ = self.make_runtime(mode, duration=600)
                    start, stop, status, worker = self.control(runtime, mode)
                    fault = {'enabled': True, 'phase': 'error', 'current_zone_id': 'z'}
                    runtime.store.data = {'field': fault} if mode == 'linked' else {'zones': {'z': fault}}
                    await runtime.resume_after_restart()
                    await stop()
                    self.assertEqual(status()['phase'], 'idle')
                    self.assertEqual(relays.calls, [])
                    entered, release = asyncio.Event(), asyncio.Event()
                    real_save = runtime.store.async_save

                    async def held_save(data):
                        if self.saved_control(data, mode)['phase'] == blocked_phase:
                            entered.set()
                            await release.wait()
                        await real_save(data)

                    with patch.object(runtime.store, 'async_save', held_save):
                        starting = asyncio.create_task(start())
                        try:
                            await asyncio.wait_for(entered.wait(), 1)
                            relays.report(MOTOR, 'unavailable')
                        finally:
                            release.set()
                            result = (await asyncio.wait_for(
                                asyncio.gather(starting, return_exceptions=True), 1))[0]
                        if blocked_phase == 'idle':
                            if worker() is not None:
                                relays.report(MOTOR, 'off')
                                await stop()
                            self.assertIsInstance(result, runtime_module.HomeAssistantError)
                        else:
                            self.assertIsNone(result)
                            on = asyncio.create_task(relays.entered_event(V_ON).wait())
                            try:
                                done, _ = await asyncio.wait((on, worker()), timeout=1,
                                                             return_when=asyncio.FIRST_COMPLETED)
                                self.assertIn(worker(), done, 'worker admitted ON or failed to retire')
                                await worker()
                            finally:
                                on.cancel()
                                await asyncio.gather(on, return_exceptions=True)
                                if not worker().done():
                                    relays.report(MOTOR, 'off')
                                    await stop()
                    self.assertEqual(relays.calls, [])
                    self.assertEqual((status()['enabled'], status()['phase']), (False, 'error'))
                    saved = self.saved_control(runtime.store.data, mode)
                    self.assertEqual((saved['enabled'], saved['phase']), (False, 'error'))
                    with self.assertRaises(runtime_module.HomeAssistantError):
                        await start()
                    with self.assertRaises(runtime_module.HomeAssistantError):
                        await stop()
                    relays.report(MOTOR, 'off')
                    await stop()
                    await start()
                    try:
                        await asyncio.wait_for(relays.entered_event(M_ON).wait(), 1)
                    finally:
                        await stop()

    async def test_quarantined_zone_blocks_restart_of_other_zone_sharing_its_pump(self):
        runtime, relays, _ = self.make_runtime(shared_motor=True, duration=600)
        runtime.store.data = {'zones': {
            'z': {'enabled': True, 'phase': 'watering'},
            'other': {'enabled': True, 'phase': 'pause'},
        }}
        await runtime.resume_after_restart()
        try:
            await asyncio.sleep(0.03)
            self.assertEqual(relays.calls, [], 'a sibling resumed through the quarantined pump')
            self.assertFalse(runtime.zone_snapshot('other')['enabled'])
            with self.assertRaises(runtime_module.HomeAssistantError):
                await runtime.enable_zone('other')
            await runtime.disable_zone('z')
            # Phase 3: both legacy armed rows require independent acknowledgement.
            with self.assertRaises(runtime_module.HomeAssistantError):
                await runtime.enable_zone('other')
            await runtime.disable_zone('other')
            await runtime.enable_zone('other')
            await asyncio.wait_for(relays.entered_event(M_ON).wait(), 1)
            self.assertEqual(relays.calls[:2], [('on', OTHER_VALVE), M_ON])
        finally:
            await runtime.disable_zone('other')

    async def test_queued_sibling_save_does_not_restore_cleared_stop_breadcrumb(self):
        runtime, relays, _ = self.make_runtime(duration=600)
        await runtime.enable_zone('z')
        await asyncio.wait_for(relays.entered_event(M_ON).wait(), 1)
        store_entered, release_store = asyncio.Event(), asyncio.Event()
        real_save = runtime.store.async_save
        checkpoints = []

        async def hold_stop_checkpoint(data):
            checkpoints.append(self.saved_control(data, 'independent'))
            if self.saved_control(data, 'independent')['phase'] == 'idle' and not release_store.is_set():
                store_entered.set()
                await release_store.wait()
            await real_save(data)

        with patch.object(runtime.store, 'async_save', hold_stop_checkpoint):
            stopping = asyncio.create_task(runtime.disable_zone('z'))
            try:
                await asyncio.wait_for(store_entered.wait(), 1)
                sibling_start = asyncio.create_task(runtime.enable_zone('other'))
                await asyncio.sleep(0.02)
            finally:
                release_store.set()
                await stopping
            try:
                await sibling_start
                await asyncio.wait_for(relays.entered_event(('on', OTHER_MOTOR)).wait(), 1)
                cleared = [row for row in checkpoints if row['phase'] == 'idle' and not row['touched']]
                self.assertTrue(cleared)
                for saved in checkpoints[checkpoints.index(cleared[0]):]:
                    self.assertEqual((saved['enabled'], saved['phase'], saved['touched']), (False, 'idle', False))
            finally:
                await runtime.shutdown()


    async def test_pre_on_write_failure_leaves_no_boot_restorable_start_intent(self):
        for mode in ('linked', 'independent'):
            with self.subTest(mode=mode):
                runtime, relays, _ = self.make_runtime(mode, duration=600)
                start, _, status, worker = self.control(runtime, mode)
                real_save = runtime.store.async_save
                attempts = []

                async def fail_opening(data):
                    phase = self.saved_control(data, mode)['phase']
                    attempts.append(phase)
                    if phase != 'idle':
                        raise OSError('injected unavailable Store before valve admission')
                    await real_save(data)

                with patch.object(runtime.store, 'async_save', fail_opening):
                    await start()
                    result = (await asyncio.wait_for(asyncio.gather(worker(), return_exceptions=True), 1))[0]
                    self.assertEqual(relays.calls, [])
                    self.assertEqual(attempts, ['idle', 'valve_opening', 'error'])
                    saved = self.saved_control(runtime.store.data, mode)
                    self.assertFalse(saved['enabled'], 'failed opening left a replayable Start intent')
                    self.assertFalse(status()['enabled'])
                    self.assertTrue(status()['persistence_unconfirmed'])
                    self.assertIsNone(result)
                reboot, fresh, _ = self.make_runtime(mode, duration=600)
                reboot.store.path = runtime.store.path
                _, _, _, reboot_worker = self.control(reboot, mode)
                await reboot.resume_after_restart()
                try:
                    self.assertIsNone(reboot_worker())
                    self.assertEqual(fresh.calls, [])
                finally:
                    if reboot_worker() is not None:
                        await reboot.shutdown()


if __name__ == '__main__':
    unittest.main()
