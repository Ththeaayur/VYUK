"""Phase 16, item 16a — smart home control.

The hub client exists and is deliberately asleep; the work is
waking it through the HM-1 gate with three funnel tools. The hub
here is a fake: the REAL HomeAssistantClient with a canned
_request, so the real gate (LAN + allowlist + Assist-exposed +
action set) and the real read-back run. No network is ever made.
"""

import time
import unittest
from unittest import mock

import core.confirm_gate as confirm_gate
from core import homeassistant as ha
from core import reach
from core import tool_receipts
from core.funnel.tool_classification import classify_call, tool_tier
from core.funnel.tools_gate import _confirmation_args, _needs_confirmation
from core.funnel.tools_registry import tools


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


def _states():
    return [
        {"entity_id": "light.bedroom_main", "state": "on",
         "attributes": {"friendly_name": "Bedroom main light"}},
        {"entity_id": "light.bedroom_lamp", "state": "on",
         "attributes": {"friendly_name": "Bedroom lamp"}},
        {"entity_id": "light.kitchen_main", "state": "on",
         "attributes": {"friendly_name": "Kitchen main light"}},
        {"entity_id": "climate.living_ac", "state": "cool",
         "attributes": {"friendly_name": "Living room AC",
                        "temperature": 22}},
        {"entity_id": "lock.front_door", "state": "locked",
         "attributes": {"friendly_name": "Front door lock"}},
        {"entity_id": "switch.bedroom_fan", "state": "off",
         "attributes": {"friendly_name": "Bedroom fan switch"}},
    ]


class _FakeHubClient(ha.HomeAssistantClient):
    """The real client, canned transport. ``stuck`` entity ids
    accept the service call but never change state (the read-back
    failure leg); ``auth_fail`` makes every request a 401."""

    def __init__(self, *, stuck=(), auth_fail=False):
        scope = reach.HomeAssistantScope(
            expose_new=False,
            allowlist={
                "light.bedroom_main": "bedroom",
                "light.bedroom_lamp": "bedroom",
                "climate.living_ac": "living room",
                "lock.front_door": "hallway",
                "switch.bedroom_fan": "bedroom",
            },
            assist_exposed={
                "light.bedroom_main", "light.bedroom_lamp",
                "climate.living_ac", "lock.front_door",
                "switch.bedroom_fan",
            })
        config = ha.HomeAssistantConfig(
            host="http://192.168.1.10:8123", token="fake-long-lived-token")
        super().__init__(config, scope=scope)
        self._live = {s["entity_id"]: dict(s) for s in _states()}
        self.calls = []
        self.stuck = set(stuck)
        self.auth_fail = auth_fail

    def _request(self, method, path, data=None):
        if self.auth_fail:
            raise ha.HomeAssistantError(
                "auth", "the hub refused the token (401)")
        if method == "GET" and path == "/api/":
            return {"message": "API running."}
        if method == "GET" and path == "/api/states":
            return list(self._live.values())
        if method == "GET" and path.startswith("/api/states/"):
            entity_id = path.split("/api/states/", 1)[1]
            if entity_id not in self._live:
                raise ha.HomeAssistantError(
                    "not_found", "no such entity")
            return dict(self._live[entity_id])
        if method == "POST" and path.startswith("/api/services/"):
            domain, service = path.split("/api/services/")[1].split("/")
            entity_id = (data or {}).get("entity_id")
            self.calls.append((domain, service, entity_id))
            if entity_id in self.stuck:
                return [dict(self._live[entity_id])]
            if service == "turn_on":
                self._live[entity_id]["state"] = "on"
            elif service == "turn_off":
                self._live[entity_id]["state"] = "off"
            elif service == "toggle":
                current = self._live[entity_id]["state"]
                self._live[entity_id]["state"] = (
                    "off" if current == "on" else "on")
            return [dict(self._live[entity_id])]
        raise ha.HomeAssistantError("server", "unexpected " + path)

    def get_registry(self):
        if self.auth_fail:
            raise ha.HomeAssistantError(
                "auth", "the hub refused the token (401)")
        areas = [
            {"area_id": "bedroom", "name": "Bedroom", "aliases": [],
             "floor_id": None, "icon": None, "labels": [],
             "picture": None},
            {"area_id": "kitchen", "name": "Kitchen", "aliases": [],
             "floor_id": None, "icon": None, "labels": [],
             "picture": None},
            {"area_id": "living", "name": "Living room",
             "aliases": [], "floor_id": None, "icon": None,
             "labels": [], "picture": None},
        ]
        devices = [
            {"id": "dev-bedroom", "area_id": "bedroom",
             "name": "Bedroom lights", "name_by_user": None,
             "manufacturer": "Acme", "model": "Bulb",
             "identifiers": [["acme", "dev-bedroom"]],
             "config_entries": ["entry1"], "disabled_by": None},
            {"id": "dev-kitchen", "area_id": "kitchen",
             "name": "Kitchen lights", "name_by_user": None,
             "manufacturer": "Acme", "model": "Bulb",
             "identifiers": [["acme", "dev-kitchen"]],
             "config_entries": ["entry1"], "disabled_by": None},
        ]
        entities = [
            {"entity_id": "light.bedroom_main",
             "device_id": "dev-bedroom", "area_id": None,
             "name": None, "original_name": "Bedroom main light",
             "platform": "acme", "disabled_by": None,
             "hidden_by": None},
            {"entity_id": "light.bedroom_lamp",
             "device_id": "dev-bedroom", "area_id": None,
             "name": None, "original_name": "Bedroom lamp",
             "platform": "acme", "disabled_by": None,
             "hidden_by": None},
            {"entity_id": "light.kitchen_main",
             "device_id": "dev-kitchen", "area_id": None,
             "name": None, "original_name": "Kitchen main light",
             "platform": "acme", "disabled_by": None,
             "hidden_by": None},
        ]
        return {"areas": areas,
                "devices": self._enrich_devices(devices, entities),
                "entities": entities}


class TestHomeList(unittest.TestCase):
    """D-16A-1 — woken, gated: the list names rooms and the
    allowlist line."""

    def setUp(self):
        self.client = _FakeHubClient()

    def test_list_names_rooms_and_allowlist_line(self):
        started = time.monotonic()
        speech = ha.home_list(self.client)
        elapsed_ms = (time.monotonic() - started) * 1000.0
        print("\n[phase16-16a] home_list MEASURED (headless Linux, "
              "fake hub): %.2f ms" % elapsed_ms)
        self.assertIn("Bedroom", speech)
        self.assertIn("Bedroom main light (on, can control)", speech)
        self.assertIn("Kitchen main light (on, visible, not "
                      "allowlisted)", speech)

    def test_list_counts_devices_and_occupied_rooms_only(self):
        class _Stub:
            scope = type("S", (), {"allowlist": {}})()

            def get_registry(self):
                return {
                    "areas": [{"area_id": "bed", "name": "Bedroom"},
                              {"area_id": "empty", "name": "Empty"}],
                    "devices": [{"id": "d1", "name": "Hub",
                                 "area_id": "bed"}],
                    "entities": [
                        {"entity_id": "light.a", "device_id": "d1"},
                        {"entity_id": "switch.b", "device_id": "d1"}],
                }

            def get_states(self):
                return [
                    {"entity_id": "light.a", "state": "on",
                     "attributes": {"friendly_name": "Light A"}},
                    {"entity_id": "switch.b", "state": "off",
                     "attributes": {"friendly_name": "Switch B"}}]

        speech = ha.home_list(_Stub())
        self.assertIn("I can see 1 device in 1 room.", speech)

    def test_list_without_a_hub_is_the_setup_line(self):
        with mock.patch.object(ha, "_get_ha_client",
                               return_value=(None, "no Home "
                                             "Assistant instance "
                                             "configured")):
            speech = ha.home_list(None)
        self.assertIn("no Home Assistant instance configured", speech)
        self.assertIn("Settings", speech)


class TestHomeState(unittest.TestCase):
    def setUp(self):
        self.client = _FakeHubClient()

    def test_state_reports_both_bedroom_lights(self):
        speech = ha.home_state(self.client, "bedroom lights")
        self.assertIn("Bedroom main light is on", speech)
        self.assertIn("Bedroom lamp is on", speech)

    def test_state_miss_lists_what_exists(self):
        speech = ha.home_state(self.client, "bedroom chandelier")
        self.assertIn("don't see a device called", speech)
        self.assertIn("Bedroom main light", speech)


class TestHomeControl(unittest.TestCase):
    """D-16A-1/2/3 — gate, climate refusal, read-back."""

    def setUp(self):
        self.client = _FakeHubClient()

    def test_turn_off_bedroom_lights_verified_by_readback(self):
        started = time.monotonic()
        speech = ha.home_control(self.client, "bedroom lights", "off")
        elapsed_ms = (time.monotonic() - started) * 1000.0
        print("[phase16-16a] home_control+readback MEASURED "
              "(headless Linux, fake hub): %.2f ms" % elapsed_ms)
        self.assertIn("Bedroom main light is off", speech)
        self.assertIn("Bedroom lamp is off", speech)
        self.assertEqual(
            sorted(self.client.calls),
            [("light", "turn_off", "light.bedroom_lamp"),
             ("light", "turn_off", "light.bedroom_main")])
        # The kitchen light was never touched.
        self.assertNotIn(
            ("light", "turn_off", "light.kitchen_main"),
            self.client.calls)

    def test_kitchen_not_allowlisted_refuses(self):
        speech = ha.home_control(self.client, "kitchen lights", "off")
        self.assertIn("don't see a device called", speech)
        self.assertEqual(self.client.calls, [])

    def test_climate_set_refuses_honestly(self):
        # R-16-1 (plan default): no set_temperature in the gate.
        speech = ha.home_control(self.client, "living room AC", "set",
                                 temperature=24)
        self.assertIn("can't set a temperature", speech)
        self.assertIn("turn_on, turn_off and toggle only", speech)
        self.assertEqual(self.client.calls, [])

    def test_lock_refuses_as_out_of_scope(self):
        speech = ha.home_control(self.client, "front door lock", "off")
        self.assertIn("out of scope", speech)
        self.assertEqual(self.client.calls, [])

    def test_stuck_bulb_reports_the_hub_truth(self):
        client = _FakeHubClient(stuck=("light.bedroom_main",))
        speech = ha.home_control(client, "bedroom main light", "off")
        self.assertIn("still shows on", speech)
        self.assertIn("check the bulb or the hub", speech)
        self.assertNotIn("Bedroom main light is off", speech)

    def test_hub_down_names_the_layer(self):
        client = _FakeHubClient(auth_fail=True)
        speech = ha.home_control(client, "bedroom lights", "off")
        self.assertIn("refused my token", speech)
        self.assertIn("Settings", speech)

    def test_permission_denied_refuses_before_the_hub(self):
        with mock.patch(
                "core.permission_grants.get_state",
                return_value="denied"):
            speech = ha.home_control(self.client, "bedroom lights",
                                     "off")
        self.assertIn("home_devices permission is denied", speech)
        self.assertEqual(self.client.calls, [])


class TestVoiceHome(unittest.TestCase):
    """The voice path: reads run free, control asks once."""

    def setUp(self):
        self.client = _FakeHubClient()
        self._get = mock.patch.object(
            ha, "_get_ha_client",
            return_value=(self.client, ""))
        self._get.start()
        tool_receipts.reset_default()

    def tearDown(self):
        self._get.stop()
        tool_receipts.reset_default()

    def test_voice_list_is_a_read(self):
        self.assertFalse(_needs_confirmation("home_list", {}))
        speech = _result(_call("home_list", {}))
        self.assertIn("Bedroom main light", speech)

    def test_voice_state_is_a_read(self):
        self.assertFalse(_needs_confirmation(
            "home_state", {"device": "bedroom lights"}))
        speech = _result(_call(
            "home_state", {"device": "bedroom lights"}))
        self.assertIn("Bedroom main light is on", speech)

    def test_voice_control_asks_once_then_switches(self):
        self.assertTrue(_needs_confirmation(
            "home_control",
            {"device": "bedroom lights", "action": "off"}))
        view = _confirmation_args(
            "home_control",
            {"device": "bedroom lights", "action": "off"})
        self.assertEqual(view, {"device": "bedroom lights",
                                "action": "off"})
        payload = _call("home_control", {"device": "bedroom lights",
                                         "action": "off"})
        self.assertEqual(payload.get("kind"), "not_confirmed")
        self.assertEqual(self.client.calls, [])
        speech = _result(_call(
            "home_control",
            {"device": "bedroom lights", "action": "off"},
            approve=True))
        self.assertIn("Bedroom main light is off", speech)

    def test_voice_control_refusal_names_the_allowlist(self):
        speech = _result(_call(
            "home_control",
            {"device": "kitchen lights", "action": "off"},
            approve=True))
        self.assertIn("don't see a device called", speech)

    def test_classification(self):
        for name in ("home_list", "home_state"):
            kind = classify_call(name, {})
            self.assertTrue(kind.is_read, name)
            self.assertFalse(kind.needs_confirmation, name)
        kind = classify_call(
            "home_control",
            {"device": "bedroom lights", "action": "off"})
        self.assertTrue(kind.needs_confirmation)
        self.assertEqual(tool_tier(
            "home_control",
            {"device": "bedroom lights", "action": "off"})[0], "T2")


if __name__ == "__main__":
    unittest.main()
