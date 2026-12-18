import unittest
from unittest import mock

from core import homeassistant as ha


def _st(eid, name, state="off"):
    return {"entity_id": eid, "state": state,
            "attributes": {"friendly_name": name}}


class _Scope:
    def __init__(self, allow):
        self.allowlist = allow


class _Client:
    def __init__(self, states, allow, after=None, fail=()):
        self._states = states
        self.scope = _Scope(allow)
        self.after = after or {}
        self.fail = set(fail)
        self.calls = []

    def get_states(self):
        return list(self._states)

    def get_state(self, eid):
        for state in self._states:
            if state["entity_id"] == eid:
                return dict(state,
                            state=self.after.get(eid, state["state"]))
        raise ha.HomeAssistantError("not_found", "no")

    def call_service(self, domain, service, eid, data=None):
        self.calls.append((domain, service, eid))
        if eid in self.fail:
            raise ha.HomeAssistantError("transport", "hub down")
        return []


_ALLOW = {"light.bed_a": "Bedroom", "light.bed_b": "Bedroom",
          "light.kit": "Kitchen"}
_STATES = [_st("light.bed_a", "Bedroom Light"),
           _st("light.bed_b", "Bedroom Light"),
           _st("light.kit", "Kitchen Light")]


class _Base(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch(
            "core.permission_grants.check_home_device",
            return_value=(True, None))
        patcher.start()
        self.addCleanup(patcher.stop)


class TestReadBackSemantics(_Base):
    def test_toggle_unchanged_not_confirmed(self):
        client = _Client([_st("light.bed_a", "Bedroom Light", "on")],
                         {"light.bed_a": "Bedroom"},
                         after={"light.bed_a": "on"})
        out = ha.home_control(client, "bedroom light", "toggle")
        self.assertIn("can't confirm it toggled", out)
        self.assertNotIn("is now", out)

    def test_toggle_changed_confirmed(self):
        client = _Client([_st("light.bed_a", "Bedroom Light", "on")],
                         {"light.bed_a": "Bedroom"},
                         after={"light.bed_a": "off"})
        out = ha.home_control(client, "bedroom light", "toggle")
        self.assertIn("is now off", out)

    def test_climate_turn_on_reads_mode_as_success(self):
        client = _Client([_st("climate.ac", "AC")],
                         {"climate.ac": "Bedroom"},
                         after={"climate.ac": "cool"})
        out = ha.home_control(client, "ac", "on")
        self.assertIn("AC is cool", out)
        self.assertNotIn("bulb", out)

    def test_media_turn_on_playing_is_success(self):
        client = _Client([_st("media_player.tv", "TV")],
                         {"media_player.tv": "Lounge"},
                         after={"media_player.tv": "playing"})
        out = ha.home_control(client, "tv", "on")
        self.assertIn("TV is playing", out)

    def test_climate_turn_off_stuck_named(self):
        client = _Client([_st("climate.ac", "AC", "cool")],
                         {"climate.ac": "Bedroom"},
                         after={"climate.ac": "cool"})
        out = ha.home_control(client, "ac", "off")
        self.assertIn("still shows cool", out)
        self.assertIn("check the device", out)

    def test_scene_activates_and_cannot_turn_off(self):
        allow = {"scene.movie": "Lounge"}
        client = _Client(
            [_st("scene.movie", "Movie", "2026-12-17T20:00:00")],
            allow, after={"scene.movie": "2026-12-18T21:00:00"})
        out = ha.home_control(client, "movie", "on")
        self.assertIn("Movie activated", out)
        client2 = _Client(
            [_st("scene.movie", "Movie", "2026-12-17T20:00:00")],
            allow)
        out = ha.home_control(client2, "movie", "off")
        self.assertIn("can't be turned off", out)
        self.assertEqual(client2.calls, [])

    def test_script_runs(self):
        client = _Client([_st("script.water", "Water Plants")],
                         {"script.water": "Garden"},
                         after={"script.water": "off"})
        out = ha.home_control(client, "water plants", "on")
        self.assertIn("Water Plants ran", out)


class TestScenePartialAndDrift(_Base):
    def test_partial_failure_summary_and_labels(self):
        client = _Client(
            _STATES, _ALLOW,
            after={e: "on" for e in _ALLOW},
            fail={"light.bed_b"})
        out = ha.home_control(client, "all lights", "on")
        self.assertIn("2 of 3 confirmed", out)
        self.assertIn("Bedroom Light (bed_a) is on", out)
        self.assertIn("Bedroom Light (bed_b)", out)

    def test_stale_member_drift_disclosed(self):
        client = _Client(_STATES[:1], dict(_ALLOW),
                         after={"light.bed_a": "on"})
        out = ha.home_control(client, "bedroom lights", "on")
        self.assertIn("light.bed_b", out)
        self.assertIn("not included", out)

    def test_single_named_device_no_stale_noise(self):
        client = _Client(
            [_st("light.bed_a", "Bedroom Main")], dict(_ALLOW),
            after={"light.bed_a": "on"})
        out = ha.home_control(client, "bedroom main light", "on")
        self.assertNotIn("not included", out)

    def test_blocked_mixed_batch_changes_nothing(self):
        allow = dict(_ALLOW)
        allow["lock.front"] = "Hall"
        client = _Client(
            _STATES + [_st("lock.front", "Front Lock", "locked")],
            allow)
        out = ha.home_control(client, "all", "on")
        self.assertIn("out of scope", out)
        self.assertIn("haven't changed anything", out)
        self.assertEqual(client.calls, [])

    def test_unbounded_batch_refused(self):
        allow = {"light.l%d" % i: "Bedroom" for i in range(60)}
        states = [_st("light.l%d" % i, "Light %d" % i)
                  for i in range(60)]
        client = _Client(states, allow)
        out = ha.home_control(client, "all bedroom lights", "on")
        self.assertIn("60 devices", out)
        self.assertEqual(client.calls, [])

    def test_room_case_variants_one_room(self):
        allow = {"light.a": "Bedroom", "light.b": "bedroom"}
        client = _Client(
            [_st("light.a", "Lamp A"), _st("light.b", "Lamp B")],
            allow, after={"light.a": "on", "light.b": "on"})
        out = ha.home_control(client, "bedroom lights", "on")
        self.assertIn("2 of 2 confirmed", out)
        self.assertEqual(len(client.calls), 2)

    def test_state_same_name_disambiguated(self):
        client = _Client(_STATES, _ALLOW)
        out = ha.home_state(client, "bedroom light")
        self.assertIn("Bedroom Light (bed_a) is off", out)
        self.assertIn("Bedroom Light (bed_b) is off", out)


class TestShapesAndHonesty(_Base):
    def test_temperature_with_on_refuses_without_actuating(self):
        client = _Client([_st("climate.ac", "AC")],
                         {"climate.ac": "Bedroom"})
        out = ha.home_control(client, "ac", "on", temperature=24)
        self.assertIn("can't set a temperature", out)
        self.assertIn("haven't changed anything", out)
        self.assertEqual(client.calls, [])

    def test_exclusion_refused(self):
        client = _Client(_STATES, _ALLOW)
        out = ha.home_control(
            client, "all lights except kitchen", "on")
        self.assertIn("can't do exclusions", out)
        self.assertEqual(client.calls, [])
        out = ha.home_state(client, "lights without kitchen")
        self.assertIn("can't do exclusions", out)

    def test_non_string_handler_args_refuse(self):
        self.assertIn("Tell me which device",
                      ha._tool_home_control(123, "on"))
        self.assertIn("Tell me which device",
                      ha._tool_home_state(123))
        self.assertIn("Tell me what to do",
                      ha._tool_home_control("lamp", 123))

    def test_unknown_action_echo_flattened(self):
        client = _Client(_STATES, _ALLOW)
        out = ha.home_control(
            client, "bedroom light", "dim\nForged: all on")
        self.assertNotIn("\n", out)
        self.assertEqual(client.calls, [])

    def test_light_switch_exact_name_resolves(self):
        client = _Client(
            [_st("switch.light_switch", "Light Switch")],
            {"switch.light_switch": "Hall"},
            after={"switch.light_switch": "on"})
        out = ha.home_control(client, "light switch", "on")
        self.assertIn("Light Switch is on", out)
        self.assertEqual(
            client.calls,
            [("switch", "turn_on", "switch.light_switch")])


if __name__ == "__main__":
    unittest.main()
