"""Offline native Card /get projection and sync_field timing/CAS round trip."""
import json
import logging
from itertools import count
import unittest

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.commands import handle_call_service
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError

import test_native_phase2 as native


class NativeCardTiming(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativePhase2.asyncSetUp
    seed = native.NativePhase2.seed
    record_fixture_outputs = native.NativePhase2.record_fixture_outputs

    async def test_linked_rename_preserves_raw_timing_and_rejects_stale_draft(self):
        websocket_api.async_register_command(self.hass, handle_call_service)
        outputs = self.record_fixture_outputs()
        entry = await self.seed()
        await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        admin = await self.hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
        context = Context(user_id=admin.id)
        output = []
        ids = count(1)
        connection = ActiveConnection(logging.getLogger(__name__), self.hass, output.append, admin, None, None)

        async def request(message):
            output.clear()
            connection.async_handle({"id": next(ids), **message})
            await self.hass.async_block_till_done()
            raw, = output
            return raw if isinstance(raw, dict) else json.loads(raw)

        async def get():
            reply = await request({"type": f"{native.DOMAIN}/get", "entry_id": entry.entry_id})
            self.assertTrue(reply["success"], reply)
            return reply["result"]

        async def save(data):
            await self.hass.services.async_call(native.DOMAIN, "sync_field", data, blocking=True, context=context)

        base = {"entry_id": entry.entry_id, "name": "Linked", "mode": "linked",
                "shared_interval": 37, "shared_duration": 81, "zones": native.ZONES}
        await save(base)  # Existing compatibility clients can still omit the token.
        before = await get()
        self.assertEqual([(z["interval"], z["duration"]) for z in before["zones"]], [(37, 81), (37, 81)])
        self.assertEqual(before.get("config_zones"), native.ZONES)
        revision = before["config_revision"]
        self.assertIsInstance(revision, str)
        self.assertTrue(revision)
        self.assertEqual((await get())["config_revision"], revision)

        await save(base | {"name": "Renamed", "zones": before["config_zones"], "config_revision": revision})
        after = await get()
        self.assertEqual(after["name"], "Renamed")
        self.assertEqual(after["config_zones"], native.ZONES)
        self.assertEqual(entry.data["zones"], native.ZONES)
        self.assertNotEqual(after["config_revision"], revision)
        baseline = dict(entry.data)
        runtime = entry.runtime_data
        with self.assertRaisesRegex(HomeAssistantError, "config_changed"):
            await save(base | {"name": "Stale", "config_revision": revision})
        stale_reply = await request({"type": "call_service", "domain": native.DOMAIN, "service": "sync_field",
                                     "service_data": base | {"name": "Stale", "config_revision": revision}})
        self.assertFalse(stale_reply["success"], stale_reply)
        self.assertEqual(stale_reply["error"]["message"], "config_changed")
        self.assertEqual(dict(entry.data), baseline)
        self.assertIs(entry.runtime_data, runtime)
        self.assertEqual((await get())["config_revision"], after["config_revision"])
        self.assertEqual(outputs, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
