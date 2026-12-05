"""Offline native Card /get projection and sync_field timing/CAS round trip."""
import json
import logging
from itertools import count
import unittest

from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.commands import handle_call_service
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError

import test_native_phase2 as native


class NativeCardTiming(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativePhase2.asyncSetUp
    seed = native.NativePhase2.seed
    record_fixture_outputs = native.NativePhase2.record_fixture_outputs

    def client(self, user):
        output = []
        ids = count(1)
        connection = ActiveConnection(logging.getLogger(__name__), self.hass, output.append, user, None, None)

        async def request(message):
            output.clear()
            connection.async_handle({"id": next(ids), **message})
            await self.hass.async_block_till_done()
            raw, = output
            return raw if isinstance(raw, dict) else json.loads(raw)

        return request

    async def test_quarantined_get_points_only_admin_to_native_reconfigure(self):
        outputs = self.record_fixture_outputs()
        private_output = "switch.fixture_p"
        entry = await self.seed(unproven=(private_output,))
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        self.assertTrue(entry.runtime_data.recovery_quarantined)
        self.assertFalse(entry.runtime_data.ready)
        await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        admin = self.client(await self.hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN]))
        member = self.client(await self.hass.auth.async_create_user("Member", group_ids=[GROUP_ID_USER]))
        get = {"type": f"{native.DOMAIN}/get", "entry_id": entry.entry_id}
        listing = {"type": f"{native.DOMAIN}/list"}
        reply = await admin(get)
        self.assertFalse(reply["success"], reply)
        self.assertEqual(reply["error"]["code"], "recovery_required")
        self.assertIn("重新設定", reply["error"]["message"])
        self.assertNotIn(private_output, json.dumps(reply))
        self.assertEqual((await admin(listing))["result"], [
            {"entry_id": entry.entry_id, "name": entry.title, "loaded": False},
        ])
        for message in (get, listing):
            denied = await member(message)
            self.assertFalse(denied["success"], denied)
            self.assertEqual(denied["error"]["code"], "unauthorized")
            for private in (entry.entry_id, entry.title, private_output, "recovery_required"):
                self.assertNotIn(private, json.dumps(denied))
        self.assertEqual(outputs, [])

    async def test_shared_timing_config_is_available_in_every_mode_and_round_trips_with_cas(self):
        outputs = self.record_fixture_outputs()
        entry = await self.seed()
        await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        admin = await self.hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
        websocket_api.async_register_command(self.hass, handle_call_service)
        request = self.client(admin)
        get = {"type": f"{native.DOMAIN}/get", "entry_id": entry.entry_id}

        for next_mode in ("linked", "linked_independent", "independent", "linked"):
            before = (await request(get))["result"]
            effective = (222, 22) if before["mode"] == "linked" else (None, None)
            self.assertEqual((before.get("shared_interval"), before.get("shared_duration")), effective)
            self.assertEqual((before.get("config_shared_interval"), before.get("config_shared_duration")), (222, 22))
            call = {"type": "call_service", "domain": native.DOMAIN, "service": "sync_field", "service_data": {
                "entry_id": entry.entry_id, "config_revision": before["config_revision"],
                "name": "Retained timing", "mode": next_mode, "zones": before["config_zones"],
                "shared_interval": before["config_shared_interval"], "shared_duration": before["config_shared_duration"],
            }}
            result = await request(call)
            self.assertTrue(result["success"], result)
            after = (await request(get))["result"]
            self.assertEqual(after["mode"], next_mode)
            self.assertEqual((after["config_shared_interval"], after["config_shared_duration"]), (222, 22))
            self.assertNotEqual(after["config_revision"], before["config_revision"])
            stale = await request(call)
            self.assertFalse(stale["success"], stale)
            self.assertEqual(stale["error"]["message"], "config_changed")
        self.assertEqual((entry.data["shared_interval"], entry.data["shared_duration"]), (222, 22))
        self.assertEqual(outputs, [])

    async def test_linked_rename_preserves_raw_timing_and_rejects_stale_draft(self):
        websocket_api.async_register_command(self.hass, handle_call_service)
        outputs = self.record_fixture_outputs()
        entry = await self.seed()
        await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        admin = await self.hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
        context = Context(user_id=admin.id)
        request = self.client(admin)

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
