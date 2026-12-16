import json
import random
import time
import unittest
from unittest import mock

from core import homeassistant as ha
from core import reach


def _cfg():
    return ha.HomeAssistantConfig(host="192.168.1.10", token="t",
                                 scheme="http")


def _scope():
    return reach.HomeAssistantScope(
        allowlist={"light.lamp": "bedroom"},
        assist_exposed={"light.lamp"})


class _Resp:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def read(self, size):
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk


class _Conn:
    def __init__(self, resp):
        self._resp = resp
        self.requests = []

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path, body))

    def getresponse(self):
        return self._resp

    def close(self):
        pass


def _client_with(status, body, scope=None):
    client = ha.HomeAssistantClient(_cfg(), scope)
    conn = _Conn(_Resp(status, body))
    client._connection = lambda: conn
    return client, conn


class TestGateCannotBeBypassedByData(unittest.TestCase):
    def test_data_entity_override_refused_no_request(self):
        for evil in ("lock.front_door", ["light.lamp", "lock.front"],
                     None, 42):
            client, conn = _client_with(200, b"[]", _scope())
            with self.assertRaises(ha.HomeAssistantError) as ctx:
                client.call_service("light", "turn_on", "light.lamp",
                                    data={"entity_id": evil})
            self.assertEqual(ctx.exception.kind, "refused")
            self.assertEqual(conn.requests, [])

    def test_data_same_entity_and_extras_still_work(self):
        client, conn = _client_with(200, b"[]", _scope())
        out = client.call_service(
            "light", "turn_on", "light.lamp",
            data={"entity_id": "light.lamp", "brightness": 10})
        self.assertEqual(out, [])
        sent = json.loads(conn.requests[0][2])
        self.assertEqual(sent["entity_id"], "light.lamp")
        self.assertEqual(sent["brightness"], 10)

    def test_non_dict_data_refused(self):
        client, conn = _client_with(200, b"[]", _scope())
        with self.assertRaises(ha.HomeAssistantError):
            client.call_service("light", "turn_on", "light.lamp",
                                data=["entity_id", "lock.front"])
        self.assertEqual(conn.requests, [])


class TestRestFuzz(unittest.TestCase):
    BODIES = [
        b"", b"null", b"true", b"42", b'"ok"', b"[]", b"{}",
        b"[1,2,3]", b'[{"entity_id": 42, "state": "on"}]',
        b'[{"entity_id": null}]', b'[{"entity_id": ["light.a"]}]',
        b'[{"entity_id": "light.a", "state": {"x": 1}}]',
        b'{"entity_id": "light.a", "state": "on"}',
        b'{"a": NaN}', b'{"a": Infinity}', b'{"a": 1e999}',
        b'{"a": 1} trailing', b"\xff\xfe{}", b"[" * 3000 + b"]" * 3000,
        b'{"message": "API running."}',
        b'[{"entity_id": "light.a", "attributes": [1]}]',
    ]

    def test_every_body_shape_is_value_or_ha_error(self):
        for body in self.BODIES:
            for status in (200, 201, 204, 301, 302, 400, 401, 403,
                           404, 500, 503):
                client, _conn = _client_with(status, body, _scope())
                for call in (client.health, client.get_config,
                             client.get_states, client.get_services,
                             lambda: client.get_states(domain="light"),
                             lambda: client.get_state("light.a"),
                             lambda: client.call_service(
                                 "light", "turn_on", "light.lamp")):
                    try:
                        call()
                    except ha.HomeAssistantError:
                        pass

    def test_redirect_is_never_success(self):
        client, _conn = _client_with(302, b'{"message": "moved"}')
        with self.assertRaises(ha.HomeAssistantError) as ctx:
            client.health()
        self.assertEqual(ctx.exception.kind, "server")

    def test_domain_filter_survives_wrong_typed_ids(self):
        body = json.dumps([
            {"entity_id": 42}, {"entity_id": None},
            {"entity_id": ["light.a"]}, {"state": "on"},
            {"entity_id": "light.real", "state": "on"}]).encode()
        client, _conn = _client_with(200, body)
        out = client.get_states(domain="light")
        self.assertEqual([s["entity_id"] for s in out], ["light.real"])

    def test_seeded_random_bodies_never_crash(self):
        rng = random.Random(20261216)
        alphabet = b'{}[]",:0123456789truefalsn.eE+- \xff'
        for _ in range(300):
            body = bytes(rng.choice(alphabet)
                         for _ in range(rng.randrange(0, 200)))
            client, _conn = _client_with(rng.choice((200, 500)), body,
                                         _scope())
            for call in (client.health, client.get_states,
                         lambda: client.call_service(
                             "light", "turn_on", "light.lamp")):
                try:
                    call()
                except ha.HomeAssistantError:
                    pass


class TestConfigFuzz(unittest.TestCase):
    def test_bad_timeouts_and_hosts_refused(self):
        for kw in ({"timeout": float("nan")}, {"timeout": float("inf")},
                   {"timeout": True}, {"timeout": 0}, {"timeout": -1},
                   {"timeout": "10"}):
            with self.assertRaises(ha.HomeAssistantError):
                ha.HomeAssistantConfig(host="192.168.1.10", token="t",
                                       scheme="http", **kw)
        for host in ("", "   "):
            with self.assertRaises(ha.HomeAssistantError):
                ha.HomeAssistantConfig(host=host, token="t")


class _FakeSock:
    def __init__(self, data):
        self.data = data
        self.sent = []

    def settimeout(self, _t):
        pass

    def recv(self, size):
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk

    def sendall(self, payload):
        self.sent.append(payload)

    def close(self):
        pass


def _frame(opcode, payload, fin=0x80, mask=None):
    head = bytes([fin | opcode])
    length = len(payload)
    mbit = 0x80 if mask else 0
    if length < 126:
        head += bytes([mbit | length])
    elif length < 65536:
        head += bytes([mbit | 126]) + length.to_bytes(2, "big")
    else:
        head += bytes([mbit | 127]) + length.to_bytes(8, "big")
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return head + mask + payload
    return head + payload


class TestWebSocketFuzz(unittest.TestCase):
    def _ws(self, data):
        ws = ha.HomeAssistantWebSocket(_cfg())
        ws._sock = _FakeSock(data)
        return ws

    def test_seeded_random_frames_never_crash(self):
        rng = random.Random(711)
        for _ in range(300):
            data = bytes(rng.randrange(256)
                         for _ in range(rng.randrange(0, 120)))
            ws = self._ws(data)
            try:
                ws.receive(timeout=0.05)
            except ha.HomeAssistantError:
                pass

    def test_ping_flood_refused(self):
        ws = self._ws(_frame(9, b"") * 500
                      + _frame(1, b'{"type": "auth_ok"}'))
        with self.assertRaises(ha.HomeAssistantError):
            ws.receive(timeout=5)

    def test_close_sends_close_frame(self):
        ws = self._ws(b"")
        sock = ws._sock
        ws.close()
        self.assertTrue(sock.sent)
        self.assertEqual(sock.sent[0][0] & 0x0F, 8)
        self.assertIsNone(ws._sock)

    def _command_ws(self, messages):
        ws = ha.HomeAssistantWebSocket(_cfg())
        ws._sock = object()
        ws.send = lambda envelope, timeout=None: 7
        queue = list(messages)

        def receive(timeout=None):
            if not queue:
                raise ha.HomeAssistantError("timeout", "dry")
            return queue.pop(0)

        ws.receive = receive
        return ws

    def test_success_must_be_exactly_true(self):
        for flag in ("false", "true", 1, None, [], {}):
            ws = self._command_ws([{"id": 7, "type": "result",
                                    "success": flag, "result": ["x"]}])
            with self.assertRaises(ha.HomeAssistantError):
                ws.command("config/area_registry/list")

    def test_error_shapes_never_claim_success(self):
        for error in (None, "boom", 42, [], {"code": 42},
                      {"code": "unauthorized", "message": "no"},
                      {"message": ["x"]}):
            ws = self._command_ws([{"id": 7, "type": "result",
                                    "success": False, "error": error}])
            with self.assertRaises(ha.HomeAssistantError):
                ws.command("config/area_registry/list")

    def test_auth_expiry_mid_command_is_auth_error(self):
        ws = self._command_ws([{"type": "event"},
                               {"type": "auth_invalid",
                                "message": "expired"}])
        with self.assertRaises(ha.HomeAssistantError) as ctx:
            ws.command("config/area_registry/list")
        self.assertEqual(ctx.exception.kind, "auth")

    def test_junk_flood_is_bounded(self):
        ws = ha.HomeAssistantWebSocket(_cfg())
        ws._sock = object()
        ws.send = lambda envelope, timeout=None: 7
        ws.receive = lambda timeout=None: {"id": 99, "type": "event"}
        with self.assertRaises(ha.HomeAssistantError):
            ws.command("config/area_registry/list", timeout=30)

    def test_wrong_typed_id_never_matches(self):
        for bad_id in ("7", True, 7.0, None):
            ws = self._command_ws([
                {"id": bad_id, "type": "result", "success": True,
                 "result": ["wrong"]},
                {"id": 7, "type": "result", "success": True,
                 "result": ["right"]}])
            self.assertEqual(ws.command("x"), ["right"])

    def test_repeated_connect_failure_leaves_no_socket(self):
        ws = ha.HomeAssistantWebSocket(_cfg())
        with mock.patch.object(
                ha, "_pinned_lan_socket",
                side_effect=OSError("refused")):
            for _ in range(20):
                with self.assertRaises(ha.HomeAssistantError):
                    ws.connect(timeout=0.1)
                self.assertIsNone(ws._sock)


class _FakeClient:
    def __init__(self, states, fresh=None, registry=None):
        self.scope = _scope()
        self._states = states
        self._fresh = fresh
        self._registry = registry or {"areas": [], "devices": [],
                                      "entities": []}
        self.calls = []
        self.state = "off"

    def get_states(self):
        return list(self._states)

    def get_registry(self):
        return self._registry

    def call_service(self, domain, service, entity_id, data=None):
        self.calls.append((domain, service, entity_id))
        self.state = "on" if self.state == "off" else "off"
        return []

    def get_state(self, entity_id):
        if isinstance(self._fresh, Exception):
            raise self._fresh
        return dict(self._fresh or {"entity_id": entity_id},
                    state=self.state)


_LAMP = {"entity_id": "light.lamp", "state": "off",
         "attributes": {"friendly_name": "Lamp"}}


class TestVoiceSurfaceFuzz(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch(
            "core.permission_grants.check_home_device",
            return_value=(True, None))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_duplicate_entities_toggle_exactly_once(self):
        client = _FakeClient([dict(_LAMP)] * 5)
        out = ha.home_control(client, "bedroom lamp", "toggle")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.state, "on")
        self.assertIn("is now on", out)

    def test_wrong_entity_readback_never_claims_success(self):
        client = _FakeClient([dict(_LAMP)],
                             fresh={"entity_id": "light.other",
                                    "attributes": {}})
        out = ha.home_control(client, "bedroom lamp", "on")
        self.assertIn("different device", out)
        self.assertNotIn("is on", out)
        out = ha.home_state(client, "bedroom lamp")
        self.assertIn("different device", out)

    def test_generic_readback_failure_is_a_sentence(self):
        client = _FakeClient([dict(_LAMP)], fresh=RuntimeError("boom"))
        self.assertIn("couldn't read", ha.home_control(
            client, "bedroom lamp", "on"))
        self.assertIn("couldn't reach", ha.home_state(
            client, "bedroom lamp"))

    def test_entity_churn_gone_at_call_time(self):
        client = _FakeClient([dict(_LAMP)])
        client.call_service = mock.Mock(side_effect=ha.HomeAssistantError(
            "not_found", "gone"))
        out = ha.home_control(client, "bedroom lamp", "on")
        self.assertIn("no such device", out)
        self.assertNotIn("is on", out)

    def test_seeded_junk_states_never_crash_surfaces(self):
        rng = random.Random(99)
        junk = [None, 42, "x", [], {}, {"entity_id": 1},
                {"entity_id": "light.lamp", "state": ["on"],
                 "attributes": "junk"},
                {"entity_id": "light.lamp", "state": None,
                 "attributes": {"friendly_name": 42}},
                dict(_LAMP)]
        for _ in range(60):
            states = [rng.choice(junk) for _ in range(rng.randrange(6))]
            states = [s for s in states if isinstance(s, dict)]
            client = _FakeClient(states)
            self.assertIsInstance(ha.home_state(client, "bedroom lamp"),
                                  str)
            self.assertIsInstance(
                ha.home_control(client, "bedroom lamp", "toggle"), str)
            self.assertIsInstance(ha.home_list(client), str)
            self.assertLessEqual(len(client.calls), 60)


class TestJoinSnapshotFuzz(unittest.TestCase):
    def test_duplicate_areas_and_devices_shown_once(self):
        out = ha.join_snapshot(
            [{"area_id": "bed", "name": "Bedroom"},
             {"area_id": "bed", "name": "Bedroom again"}],
            [{"id": "d1", "name": "LampDev", "area_id": "bed"},
             {"id": "d1", "name": "LampDev copy", "area_id": "bed"}],
            [dict(_LAMP)],
            [{"entity_id": "light.lamp", "device_id": "d1"}])
        self.assertEqual(len(out["rooms"]), 1)
        self.assertEqual(len(out["rooms"][0]["devices"]), 1)
        self.assertEqual(out["rooms"][0]["name"], "Bedroom")

    def test_state_for_unknown_area_is_unassigned_not_lost(self):
        out = ha.join_snapshot(
            [{"area_id": "bed", "name": "Bedroom"}], [],
            [dict(_LAMP)],
            [{"entity_id": "light.lamp", "area_id": "ghost"}])
        self.assertEqual(
            [s["entity_id"] for s in out["unassigned_states"]],
            ["light.lamp"])

    def test_seeded_junk_registries_never_crash(self):
        rng = random.Random(4242)
        atoms = [None, 42, "x", [], {}, {"area_id": 1}, {"id": ["d"]},
                 {"entity_id": "light.lamp", "device_id": {"x": 1}},
                 {"id": "d1", "entities": [{"x": 1}, None, 42,
                                           "light.lamp"]},
                 {"area_id": "bed", "name": 42}]
        for _ in range(200):
            pick = lambda: [rng.choice(atoms)
                            for _ in range(rng.randrange(5))]
            out = ha.join_snapshot(pick(), pick(), pick(), pick())
            self.assertIn("rooms", out)
            self.assertIn("unassigned_devices", out)
            self.assertIn("unassigned_states", out)

    def test_large_snapshot_joins_fast(self):
        n = 4000
        areas = [{"area_id": "a%d" % i, "name": "Room %d" % i}
                 for i in range(50)]
        devices = [{"id": "d%d" % i, "name": "Dev %d" % i,
                    "area_id": "a%d" % (i % 50)} for i in range(n)]
        states = [{"entity_id": "light.e%d" % i, "state": "on",
                   "attributes": {}} for i in range(n)]
        entities = [{"entity_id": "light.e%d" % i,
                     "device_id": "d%d" % i} for i in range(n)]
        start = time.monotonic()
        out = ha.join_snapshot(areas, devices, states, entities)
        self.assertLess(time.monotonic() - start, 5.0)
        self.assertEqual(len(out["rooms"]), 50)
        self.assertEqual(
            sum(len(r["devices"]) for r in out["rooms"]), n)


if __name__ == "__main__":
    unittest.main()
