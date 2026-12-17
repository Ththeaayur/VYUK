import asyncio
import socket
import threading
import time
import unittest
from unittest import mock

import core.mcp_client_bus as bus_module
import core.voice_agent as va
from core.browser import bridge_host as bh
from core.browser import extension_route as er
from core.browser.browser_host_channel import BrowserHostChannel


TRUNK = {"user": "u", "pass": "p", "host": "127.0.0.1", "port": 5060}


class FakeSipSocket:
    def __init__(self, gate=None):
        self.sent = []
        self.inbound = []
        self.closed = False
        self.gate = gate
        self.entered = threading.Event()
        self._lock = threading.Lock()

    def getsockname(self):
        return ("127.0.0.1", 5099)

    def bind(self, addr):
        pass

    def settimeout(self, value):
        pass

    def connect(self, peer):
        pass

    def send(self, data):
        with self._lock:
            self.sent.append(data)
            request = va.parse_sip(data)
            if request is not None and not request.is_response:
                self.inbound.append(
                    va.build_sip_response(200, "OK", request, []))

    def recvfrom(self, size):
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(timeout=10)
        with self._lock:
            if self.inbound:
                return self.inbound.pop(0), ("127.0.0.1", 5060)
        raise socket.timeout()

    def close(self):
        self.closed = True


class SipMatchingTests(unittest.TestCase):
    def test_register_ignores_wrong_call_id_and_cseq(self):
        sock = FakeSipSocket()
        ua = va.SIPUA(sock_factory=lambda: sock)
        real_send = sock.send

        def send(data):
            request = va.parse_sip(data)
            wrong_id = va.SIPMessage(
                "SIP/2.0 200 OK",
                {"call-id": "stale@127.0.0.1",
                 "cseq": request.header("cseq"),
                 "expires": "7"})
            wrong_cseq = va.SIPMessage(
                "SIP/2.0 200 OK",
                {"call-id": request.header("call-id"),
                 "cseq": "999 REGISTER", "expires": "9"})
            right = va.SIPMessage(
                "SIP/2.0 200 OK",
                {"call-id": request.header("call-id"),
                 "cseq": request.header("cseq"),
                 "expires": "3600"})
            with sock._lock:
                sock.sent.append(data)
                for msg in (wrong_id, wrong_cseq, right):
                    sock.inbound.append(
                        va.build_sip_response(
                            200, "OK", msg, [("Expires", msg.header("expires"))]))

        sock.send = send
        ok, reason = ua.register(TRUNK, timeout_s=2.0)
        self.assertTrue(ok, reason)
        self.assertEqual(ua.registered_expires_s, 3600)

    def test_refer_ignores_response_for_another_dialog(self):
        sock = FakeSipSocket()
        ua = va.SIPUA(sock_factory=lambda: sock)
        dialog = {
            "call_id": "call-1@127.0.0.1", "uri": "sip:x@127.0.0.1",
            "peer": ("127.0.0.1", 5060),
            "from": "<sip:u@127.0.0.1>;tag=a",
            "to": "<sip:x@127.0.0.1>;tag=b", "trunk": TRUNK,
        }
        real_send = sock.send

        def send(data):
            request = va.parse_sip(data)
            stale = va.SIPMessage(
                "SIP/2.0 404 Not Found",
                {"call-id": "other@127.0.0.1",
                 "cseq": request.header("cseq")})
            sock.inbound.append(va.build_sip_response(404, "Not Found", stale, []))
            real_send(data)

        sock.send = send
        ok, reason = ua.refer(dialog, "123")
        self.assertTrue(ok, reason)
        self.assertEqual(len(sock.sent), 1)


class SipListenerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.saved = dict(va._LISTENER)

    def tearDown(self):
        va._LISTENER.clear()
        va._LISTENER.update(self.saved)

    def test_double_start_registers_once(self):
        gate = threading.Event()
        made = []
        entered = threading.Event()

        def factory():
            sock = FakeSipSocket(gate=gate)
            made.append(sock)
            entered.set()
            return sock

        results = {}
        t1 = threading.Thread(
            target=lambda: results.__setitem__(
                "one", va.start_listener(TRUNK, 1, None,
                                         _sock_factory=factory)))
        t1.start()
        self.assertTrue(entered.wait(timeout=5))
        t2 = threading.Thread(
            target=lambda: results.__setitem__(
                "two", va.start_listener(TRUNK, 1, None,
                                         _sock_factory=factory)))
        t2.start()
        deadline = time.monotonic() + 0.7
        while time.monotonic() < deadline and len(made) < 2:
            time.sleep(0.01)
        gate.set()
        t1.join(timeout=10)
        t2.join(timeout=10)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())
        try:
            self.assertEqual(len(made), 1)
            outcomes = sorted(ok for ok, _reason in results.values())
            self.assertEqual(outcomes, [False, True])
        finally:
            va.stop_listener()

    def test_stop_refuses_while_call_thread_alive(self):
        release = threading.Event()
        thread = threading.Thread(target=lambda: release.wait(timeout=10))
        thread.start()
        ua = mock.Mock()
        ua.deregister.return_value = (True, "")
        va._LISTENER.update({
            "thread": thread, "stop": threading.Event(), "ua": ua,
            "trunk": TRUNK, "agent_id": 1, "busy": True,
            "started": time.time(), "calls": 0,
            "next_refresh_at": None, "last_refresh_error": "",
        })
        ok, reason = va.stop_listener()
        self.assertFalse(ok)
        self.assertIn("call", reason.lower())
        ua.close.assert_not_called()
        ua.deregister.assert_not_called()
        self.assertIs(va._LISTENER.get("ua"), ua)
        self.assertTrue(va._LISTENER.get("busy"))
        ok2, reason2 = va.start_listener(TRUNK, 1, None)
        self.assertFalse(ok2)
        release.set()
        thread.join(timeout=5)
        ok3, _reason3 = va.stop_listener()
        self.assertTrue(ok3)
        ua.close.assert_called_once()
        self.assertIsNone(va._LISTENER.get("ua"))


class ChannelActCancelTests(unittest.TestCase):
    def test_timed_out_act_is_cancelled_before_dispatch(self):
        channel = BrowserHostChannel()
        with mock.patch.object(er, "ensure_channel",
                               return_value=(channel, True, "")), \
                mock.patch.object(er, "begin_browser_goal",
                                  return_value={}):
            result = er.send_act_command(
                {"action": "click", "command_id": "act-1"}, timeout=0.05)
        self.assertFalse(result["ok"])
        self.assertIn("nothing was done", result["error"])
        self.assertIsNone(channel._take_command(timeout=0))

    def test_dispatched_act_timeout_does_not_claim_nothing_done(self):
        channel = BrowserHostChannel()
        queued = threading.Event()
        real_queue = channel.queue_act_command

        def queue(cmd):
            out = real_queue(cmd)
            queued.set()
            return out

        channel.queue_act_command = queue
        results = {}
        with mock.patch.object(er, "ensure_channel",
                               return_value=(channel, True, "")), \
                mock.patch.object(er, "begin_browser_goal",
                                  return_value={}):
            worker = threading.Thread(target=lambda: results.__setitem__(
                "r", er.send_act_command(
                    {"action": "click", "command_id": "act-2"},
                    timeout=0.6)))
            worker.start()
            self.assertTrue(queued.wait(timeout=5))
            taken = channel._take_command(timeout=0)
            self.assertIsNotNone(taken)
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(results["r"]["ok"])
        self.assertNotIn("nothing was done", results["r"]["error"])
        self.assertIn("may", results["r"]["error"])

    def test_cancel_reports_dispatched_state(self):
        channel = BrowserHostChannel()
        channel.queue_act_command({"kind": "act", "command_id": "a"})
        channel.queue_act_command({"kind": "act", "command_id": "b"})
        self.assertTrue(channel.cancel_act_command("a"))
        taken = channel._take_command(timeout=0)
        self.assertEqual(taken["command_id"], "b")
        self.assertFalse(channel.cancel_act_command("b"))
        self.assertIsNone(channel._take_command(timeout=0))

    def test_timed_out_observe_is_cancelled_before_dispatch(self):
        channel = BrowserHostChannel()
        with mock.patch.object(er, "ensure_channel",
                               return_value=(channel, True, "")), \
                mock.patch.object(er, "begin_browser_goal",
                                  return_value={}):
            observation, error = er.request_observation(timeout=0.05)
        self.assertIsNone(observation)
        self.assertIsNotNone(error)
        self.assertIsNone(channel._take_command(timeout=0))


class ChannelStopWakeTests(unittest.TestCase):
    def test_stop_wakes_act_observation_and_poll_waiters(self):
        channel = BrowserHostChannel()
        done = {}

        def wait_act():
            done["act"] = channel.wait_for_act_result("x", timeout=30)

        def wait_obs():
            done["obs"] = channel.wait_for_observation(
                pass_id="p", timeout=30)

        def wait_poll():
            done["poll"] = channel._take_command(timeout=30)

        threads = [threading.Thread(target=fn)
                   for fn in (wait_act, wait_obs, wait_poll)]
        for thread in threads:
            thread.start()
        time.sleep(0.2)
        channel.stop()
        for thread in threads:
            thread.join(timeout=2)
        try:
            for thread in threads:
                self.assertFalse(thread.is_alive())
            self.assertEqual(done, {"act": None, "obs": None, "poll": None})
        finally:
            channel.store_act_result("x", {"ok": True})
            channel.store_observation({"observation_pass_id": "p"})
            channel.queue_command({"v": 1, "kind": "goal-end"})
            for thread in threads:
                thread.join(timeout=2)

    def test_queue_after_stop_is_refused(self):
        channel = BrowserHostChannel()
        channel.stop()
        self.assertFalse(
            channel.queue_act_command({"kind": "act", "command_id": "z"}))
        self.assertFalse(channel.queue_command({"v": 1, "kind": "act"}))
        self.assertEqual(channel._commands, [])


class ExtensionRouteLifecycleTests(unittest.TestCase):
    def test_ensure_waits_for_session_end_and_starts_fresh(self):
        release = threading.Event()
        old = mock.Mock()
        old.server = object()
        old.port = 49152
        old.get_goal.return_value = None

        def stop_old():
            release.wait(timeout=10)
            old.server = None

        old.stop.side_effect = stop_old
        new = mock.Mock()
        new.server = object()
        new.port = 49153
        new.start.return_value = (True, "listening")
        saved = er._CHANNEL
        er._CHANNEL = old
        results = {}
        try:
            with mock.patch(
                    "core.browser.browser_host_channel.BrowserHostChannel",
                    return_value=new):
                ender = threading.Thread(
                    target=lambda: results.__setitem__(
                        "end", er.end_browser_session()))
                ender.start()
                time.sleep(0.2)
                ensurer = threading.Thread(
                    target=lambda: results.__setitem__(
                        "ensure", er.ensure_channel()))
                ensurer.start()
                ensurer.join(timeout=0.5)
                release.set()
                ender.join(timeout=5)
                ensurer.join(timeout=5)
            self.assertFalse(ender.is_alive())
            self.assertFalse(ensurer.is_alive())
            self.assertIs(results["ensure"][0], new)
        finally:
            release.set()
            er._CHANNEL = saved


def make_bus():
    config = {"server": {"name": "server", "command": "cmd",
                         "args": [], "enabled": True,
                         "transport": "stdio"}}
    with mock.patch.object(bus_module, "load_config",
                           return_value=(config, {})), \
            mock.patch.object(bus_module, "_load_hashes", return_value={}):
        return bus_module.MCPBus()


class FakeMcpClient:
    def __init__(self):
        self.calls = []
        self.release = threading.Event()
        self.entered = threading.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def list_tools(self):
        return []

    async def call_tool(self, tool, args):
        self.calls.append(tool)
        self.entered.set()
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        result = mock.Mock()
        result.content = []
        result.isError = False
        return result


class McpStaleCallTests(unittest.TestCase):
    def test_queued_call_never_executes_after_caller_timeout(self):
        bus = make_bus()
        st = bus._states["server"]
        st.status = "ready"
        bus.start = lambda: True
        client = FakeMcpClient()
        bus._build_client = lambda state: client
        serve = threading.Thread(
            target=lambda: asyncio.run(bus._run_server_task(st)),
            daemon=True)
        serve.start()
        first = {}
        t1 = threading.Thread(target=lambda: first.__setitem__(
            "r", bus.call_tool_sync("server", "first", {}, timeout=10)))
        t1.start()
        self.assertTrue(client.entered.wait(timeout=5))
        second = {}
        t2 = threading.Thread(target=lambda: second.__setitem__(
            "r", bus.call_tool_sync("server", "second", {}, timeout=0.3)))
        t2.start()
        t2.join(timeout=3)
        try:
            self.assertFalse(t2.is_alive())
            self.assertFalse(second["r"][0])
            self.assertEqual(second["r"][2], "timeout")
        finally:
            client.release.set()
            t1.join(timeout=5)
            st.queue.put({"kind": "__shutdown__"})
            serve.join(timeout=5)
        self.assertEqual(client.calls, ["first"])

    def test_disable_drains_queued_call_and_wakes_waiter(self):
        bus = make_bus()
        st = bus._states["server"]
        st.status = "ready"
        req = {"kind": "call", "tool": "x", "args": {}, "timeout": 5,
               "event": threading.Event(), "result": None}
        st.queue.put(req)
        disabled = {"server": {"name": "server", "command": "cmd",
                               "args": [], "enabled": False,
                               "transport": "stdio"}}
        with mock.patch.object(bus_module, "load_config",
                               return_value=(disabled, {})):
            bus.reload_config()
        self.assertTrue(req["event"].is_set())
        self.assertFalse(req["result"][0])
        self.assertEqual(st.status, "disabled")
        queued = []
        while not st.queue.empty():
            queued.append(st.queue.get_nowait())
        self.assertEqual([q.get("kind") for q in queued], [])

    def test_call_enqueued_after_disable_is_refused(self):
        bus = make_bus()
        st = bus._states["server"]
        st.status = "ready"
        disabled = {"server": {"name": "server", "command": "cmd",
                               "args": [], "enabled": False,
                               "transport": "stdio"}}

        def ensure_then_disable(name, timeout=15):
            with mock.patch.object(bus_module, "load_config",
                                   return_value=(disabled, {})):
                bus.reload_config()
            return True, ""

        bus.ensure_server = ensure_then_disable
        ok, _text, kind = bus.call_tool_sync("server", "x", {}, timeout=0.2)
        self.assertFalse(ok)
        self.assertEqual(kind, "unavailable")
        kinds = []
        while not st.queue.empty():
            kinds.append(st.queue.get_nowait().get("kind"))
        self.assertNotIn("call", kinds)

    def test_shutdown_drains_queue_and_clears_zombie_ready(self):
        bus = make_bus()
        st = bus._states["server"]
        st.status = "ready"
        st.tools = [{"server": "server", "tool": "x",
                     "composed": "server__x"}]
        bus._table["server__x"] = dict(st.tools[0])
        req = {"kind": "call", "tool": "x", "args": {}, "timeout": 5,
               "event": threading.Event(), "result": None}
        st.queue.put(req)
        bus.shutdown()
        self.assertTrue(req["event"].is_set())
        self.assertFalse(req["result"][0])
        self.assertNotEqual(st.status, "ready")
        self.assertEqual(bus.list_tools(), [])
        rows = {row["name"]: row for row in bus.servers()}
        self.assertNotEqual(rows["server"]["status"], "ready")

    def test_servers_never_reports_ready_while_shutting_down(self):
        bus = make_bus()
        bus._states["server"].status = "ready"
        bus._shutdown.set()
        rows = {row["name"]: row for row in bus.servers()}
        self.assertNotEqual(rows["server"]["status"], "ready")


class McpSingletonAndSnapshotTests(unittest.TestCase):
    def test_get_bus_creates_one_instance(self):
        made = []
        gate = threading.Event()
        entered = threading.Event()

        class SlowBus:
            def __init__(self):
                made.append(self)
                entered.set()
                gate.wait(timeout=10)

        saved = bus_module._BUS
        bus_module._BUS = None
        results = []
        try:
            with mock.patch.object(bus_module, "MCPBus", SlowBus):
                t1 = threading.Thread(
                    target=lambda: results.append(bus_module.get_bus()))
                t1.start()
                self.assertTrue(entered.wait(timeout=5))
                t2 = threading.Thread(
                    target=lambda: results.append(bus_module.get_bus()))
                t2.start()
                deadline = time.monotonic() + 0.7
                while time.monotonic() < deadline and len(made) < 2:
                    time.sleep(0.01)
                gate.set()
                t1.join(timeout=5)
                t2.join(timeout=5)
            self.assertEqual(len(made), 1)
            self.assertEqual(len(results), 2)
            self.assertIs(results[0], results[1])
        finally:
            gate.set()
            bus_module._BUS = saved

    def test_servers_snapshot_survives_concurrent_reload(self):
        bus = make_bus()
        real_states = bus._states
        entered = threading.Event()
        release = threading.Event()

        class SlowDict(dict):
            def items(self):
                view = super().items()
                iterator = iter(view)
                yield next(iterator)
                entered.set()
                release.wait(timeout=10)
                yield from iterator

        bus._states = SlowDict(real_states)
        errors = []
        rows = {}

        def read_servers():
            try:
                rows["r"] = bus.servers()
            except Exception as exc:
                errors.append(exc)

        reader = threading.Thread(target=read_servers)
        reader.start()
        self.assertTrue(entered.wait(timeout=5))
        grown = {
            "server": {"name": "server", "command": "cmd", "args": [],
                       "enabled": True, "transport": "stdio"},
            "extra": {"name": "extra", "command": "cmd", "args": [],
                      "enabled": True, "transport": "stdio"},
        }
        def reload_grown():
            with mock.patch.object(bus_module, "load_config",
                                   return_value=(grown, {})):
                bus.reload_config()

        reloader = threading.Thread(target=reload_grown)
        reloader.start()
        time.sleep(0.3)
        release.set()
        reader.join(timeout=5)
        reloader.join(timeout=5)
        self.assertFalse(reader.is_alive())
        self.assertFalse(reloader.is_alive())
        self.assertEqual(errors, [])
        self.assertIn("server", {row["name"] for row in rows["r"]})


class FakeChannelClient:
    def __init__(self, name):
        self.name = name
        self.disconnects = 0
        self.act_results = []
        self.observations = []

    def handshake(self, host_id, extension_id, dpi):
        return 200, {"latest_pass_id": None}

    def get_events(self):
        return 403, {}

    def post_disconnect(self, host_id=None):
        self.disconnects += 1
        return 200, {}

    def post_act_result(self, payload):
        self.act_results.append(payload)
        return 200, {}

    def post_observation(self, payload):
        self.observations.append(payload)
        return 200, {"latest_pass_id": None}

    def get_goal(self):
        return 200, {"goal": None, "latest_pass_id": None}


class BridgeIdentityTests(unittest.TestCase):
    def test_rotation_finish_disconnects_old_client_not_new(self):
        host = bh.BridgeHost()
        old = FakeChannelClient("old")
        new = FakeChannelClient("new")
        host.client = old
        release_stdin = threading.Event()

        class BlockingStdin:
            def read(self, count):
                release_stdin.wait(timeout=10)
                return b""

        def fake_connect():
            host.client = old
            return {}

        def fake_rotate(expected=None):
            host.client = new
            return {"rotated": True, "pause_and_regate": True}

        host.connect = fake_connect
        host.rotate = fake_rotate
        out = mock.Mock()
        try:
            status = host.run(stdin=BlockingStdin(), stdout=out)
        finally:
            release_stdin.set()
        self.assertTrue(status.get("rotated"))
        self.assertEqual(new.disconnects, 0)
        self.assertEqual(old.disconnects, 1)

    def test_concurrent_rotate_handshakes_once(self):
        host = bh.BridgeHost()
        old = FakeChannelClient("old")
        host.client = old
        made = []
        gate = threading.Event()
        entered = threading.Event()

        class SlowClient(FakeChannelClient):
            def __init__(self, rendezvous):
                super().__init__("new")
                made.append(self)

            def handshake(self, host_id, extension_id, dpi):
                entered.set()
                gate.wait(timeout=10)
                return 200, {"latest_pass_id": None}

        results = []
        with mock.patch.object(bh, "read_rendezvous",
                               return_value={"port": 1, "token": "t"}), \
                mock.patch.object(bh, "ChannelClient", SlowClient):
            t1 = threading.Thread(
                target=lambda: results.append(host.rotate(expected=old)))
            t1.start()
            self.assertTrue(entered.wait(timeout=5))
            t2 = threading.Thread(
                target=lambda: results.append(host.rotate(expected=old)))
            t2.start()
            deadline = time.monotonic() + 0.7
            while time.monotonic() < deadline and len(made) < 2:
                time.sleep(0.01)
            gate.set()
            t1.join(timeout=5)
            t2.join(timeout=5)
        self.assertEqual(len(made), 1)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.get("rotated") for r in results))
        self.assertIs(host.client, made[0])

    def test_403_after_peer_rotation_does_not_rotate_again(self):
        host = bh.BridgeHost()
        old = FakeChannelClient("old")
        new = FakeChannelClient("new")
        host.client = old

        def post_observation(payload):
            host.client = new
            return 403, {}

        old.post_observation = post_observation
        handshakes = []

        class CountingClient(FakeChannelClient):
            def __init__(self, rendezvous):
                super().__init__("third")
                handshakes.append(self)

        with mock.patch.object(bh, "read_rendezvous",
                               return_value={"port": 1, "token": "t"}), \
                mock.patch.object(bh, "ChannelClient", CountingClient):
            reply = host.handle_native_message(
                {"v": 1, "kind": "observation",
                 "observation_pass_id": "p1", "observations": []})
        self.assertEqual(handshakes, [])
        self.assertIs(host.client, new)
        self.assertEqual(reply["kind"], "rotation")
        self.assertTrue(reply["status"].get("rotated"))

    def test_dispatch_over_cap_result_goes_to_origin_client(self):
        host = bh.BridgeHost()
        old = FakeChannelClient("old")
        new = FakeChannelClient("new")
        host.client = new
        host._stdout = mock.Mock()
        cmd = {"v": 1, "kind": "act", "command_id": "c1",
               "blob": "x" * (bh.HOST_TO_BROWSER_CAP + 10)}
        host._dispatch_command(cmd, client=old)
        self.assertEqual(len(old.act_results), 1)
        self.assertEqual(new.act_results, [])


if __name__ == "__main__":
    unittest.main()
