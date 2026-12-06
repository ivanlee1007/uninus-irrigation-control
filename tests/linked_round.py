"""Linked sequence projection regression; no relays or Home Assistant server."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from custom_components.uninus_irrigation_control.field_runtime import FieldRuntime
from custom_components.uninus_irrigation_control.zone import parse_field_config


class LinkedRoundTest(unittest.IsolatedAsyncioTestCase):
    async def test_round_counts_only_successful_steps_and_resets(self):
        config = parse_field_config({
            'field_id':'projection', 'name':'場域', 'mode':'linked',
            'shared_interval':3, 'shared_duration':11,
            'zones':[{'id':f'z{i}','name':f'區{i}','valve':f'switch.zone{i}',
                      'interval':3,'duration':11} for i in range(3)],
        })
        states = {f'switch.zone{i}':SimpleNamespace(state='off') for i in range(3)}
        with patch('custom_components.uninus_irrigation_control.field_runtime.Store'):
            runtime = FieldRuntime(SimpleNamespace(states=states), config)
        seen = {}
        runs = 0

        def capture(label):
            seen[label] = [z['status'] for z in runtime.snapshot()['zones']]

        async def run_step(zone, duration):
            nonlocal runs
            runs += 1
            runtime.current_zone_id = zone.id
            runtime.phase = 'watering'
            if runs == 4:
                capture('new_round')
                raise asyncio.CancelledError
            capture('started_'+zone.id)
            if zone.id == 'z1':
                runtime.phase = 'error'
                return False
            if zone.id == 'z2':
                states[zone.valve] = SimpleNamespace(state='unavailable')
            return True

        async def pause(zone, interval):
            runtime.phase = 'pause'
            capture('paused_'+zone.id)

        async def fault_wait(seconds):
            capture('fault')

        with (patch.object(runtime, '_run_zone_cycle', side_effect=run_step),
              patch.object(runtime, '_pause_loop', side_effect=pause),
              patch('custom_components.uninus_irrigation_control.field_runtime.asyncio.sleep', fault_wait)):
            await runtime._run_linked()

        self.assertEqual(seen['started_z0'], ['active','pending','pending'])
        self.assertEqual(seen['paused_z0'], ['done','pending','pending'])
        self.assertEqual(seen['fault'], ['done','failed','pending'])
        self.assertEqual(seen['started_z2'], ['done','failed','active'])
        self.assertEqual(seen['paused_z2'], ['done','failed','failed'])
        self.assertEqual(seen['new_round'], ['active','pending','pending'])
        self.assertEqual([z['status'] for z in runtime.snapshot()['zones']], ['pending']*3)


if __name__ == '__main__':
    unittest.main(verbosity=2)
