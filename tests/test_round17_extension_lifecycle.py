import http.client
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TREE = pathlib.Path(__file__).resolve().parent.parent
if str(TREE) not in sys.path:
    sys.path.insert(0, str(TREE))

from core.browser import bridge_host as _host_mod
from core.browser import browser_host_channel as _channel_mod
from core.browser import extension_route as _route


class _ChannelMixin(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self._old_appdata = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self._tmp.name
        _route.reset_for_tests()
        self.channel = _channel_mod.BrowserHostChannel()
        ok, message = self.channel.start()
        self.assertTrue(ok, message)
        _route._CHANNEL = self.channel

    def tearDown(self):
        try:
            self.channel.stop()
        finally:
            _route.reset_for_tests()
            if self._old_appdata is None:
                os.environ.pop("APPDATA", None)
            else:
                os.environ["APPDATA"] = self._old_appdata
            self._tmp.cleanup()
        super().tearDown()

    def request(self, method, path, body=None, token=None, raw=None,
                headers=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.channel.port, timeout=10)
        try:
            hdrs = {"Content-Type": "application/json"}
            if token is not None:
                hdrs["X-VYUK-Browser-Token"] = token
            if headers:
                hdrs.update(headers)
            payload = raw if raw is not None else (
                json.dumps(body).encode() if body is not None else None)
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, json.loads(data) if data else {}
        finally:
            conn.close()


class TestHostIdentity(_ChannelMixin):
    def test_old_host_disconnect_keeps_new_host_live(self):
        self.channel._note_handshake("host-a")
        self.channel._note_handshake("host-b")
        remaining = self.channel.note_disconnect("host-a")
        self.assertEqual(remaining, 1)
        self.assertIsNotNone(self.channel.last_handshake_at)
        available, _reason = _route.extension_probe()
        self.assertTrue(available)
        self.assertEqual(self.channel.note_disconnect("host-b"), 0)
        self.assertIsNone(self.channel.last_handshake_at)
        available, _reason = _route.extension_probe()
        self.assertFalse(available)

    def test_disconnect_endpoint_names_the_host(self):
        token = self.channel.token
        status, _payload = self.request(
            "POST", "/handshake",
            {"v": 1, "host_id": "host-a", "extension_id": "ext", "dpi_awareness": "unknown"},
            token=token)
        self.assertEqual(status, 200)
        status, _payload = self.request(
            "POST", "/handshake",
            {"v": 1, "host_id": "host-b", "extension_id": "ext", "dpi_awareness": "unknown"},
            token=token)
        self.assertEqual(status, 200)
        status, _payload = self.request(
            "POST", "/disconnect", {"v": 1, "host_id": "host-a"},
            token=token)
        self.assertEqual(status, 200)
        self.assertEqual(self.channel.hosts_connected(), 1)
        self.assertIsNotNone(self.channel.last_handshake_at)

    def test_link_loss_wakes_act_waiter(self):
        self.channel._note_handshake("host-a")
        command_id = self.channel.queue_act_command({"kind": "act"})
        self.channel._take_command(timeout=1)
        outcome = []
        waiter = threading.Thread(
            target=lambda: outcome.append(
                self.channel.wait_for_act_result(command_id, timeout=30)),
            daemon=True)
        waiter.start()
        time.sleep(0.2)
        started = time.monotonic()
        self.channel.note_disconnect("host-a")
        waiter.join(3)
        self.assertFalse(waiter.is_alive())
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(outcome, [None])

    def test_send_act_reports_link_lost_not_timeout(self):
        self.channel._note_handshake("host-a")

        def fake_extension():
            command = self.channel._take_command(timeout=5)
            self.assertIsNotNone(command)
            time.sleep(0.2)
            self.channel.note_disconnect("host-a")

        threading.Thread(target=fake_extension, daemon=True).start()
        started = time.monotonic()
        result = _route.send_act_command(
            {"action": "click", "name": "Go"}, timeout=30)
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(result["ok"])
        self.assertIn("link was lost", result["error"])
        self.assertIn("may still have been carried out", result["error"])


class TestStaleTab(_ChannelMixin):
    def test_error_observation_is_failure_and_clears_pin(self):
        _route.set_pinned_tab_id(777)

        def fake_extension():
            command = self.channel._take_command(timeout=5)
            self.channel.store_observation({
                "v": 1, "kind": "observation",
                "observation_pass_id": command["observation_pass_id"],
                "tabId": 777, "tab_closed": True,
                "error": "the tab that was observed has closed",
            })

        threading.Thread(target=fake_extension, daemon=True).start()
        observation, error = _route.request_observation(timeout=5)
        self.assertIsNone(observation)
        self.assertIn("closed", error)
        self.assertIsNone(_route.get_pinned_tab_id())

    def test_pin_validation_never_raises_or_pins_wrong_tab(self):
        for bad in (True, 1.5, "abc", "5", -3, 0, None):
            _route.set_pinned_tab_id(bad)
            self.assertIsNone(_route.get_pinned_tab_id(), bad)
        _route.set_pinned_tab_id(42)
        self.assertEqual(_route.get_pinned_tab_id(), 42)

    def test_act_tab_closed_clears_pin(self):
        _route.set_pinned_tab_id(42)

        def fake_extension():
            command = self.channel._take_command(timeout=5)
            self.channel.store_act_result(command["command_id"], {
                "ok": False, "tab_closed": True,
                "error": "the tab that was observed has closed",
            })

        threading.Thread(target=fake_extension, daemon=True).start()
        result = _route.send_act_command(
            {"action": "click", "name": "Go"}, timeout=5)
        self.assertFalse(result["ok"])
        self.assertIsNone(_route.get_pinned_tab_id())


class TestGoalExpiry(_ChannelMixin):
    def test_broken_stamps_never_pin_goal_forever(self):
        now = time.time()
        self.assertIsNone(_channel_mod._parse_updated_at(float("nan")))
        self.assertIsNone(_channel_mod._parse_updated_at(float("inf")))
        self.assertIsNone(_channel_mod._parse_updated_at(True))
        self.channel.set_goal({
            "state": "running",
            "started_at": float("nan"),
            "last_activity_at": float("inf"),
            "updated_at": True,
        })
        goal = self.channel.get_goal()
        self.assertNotIn("started_at", goal)
        self.assertNotIn("last_activity_at", goal)
        self.assertNotIn("updated_at", goal)
        record = _route.begin_browser_goal({
            "state": "running",
            "started_at": float("nan"),
            "last_activity_at": float("nan"),
        })
        self.assertGreaterEqual(record["started_at"], now - 5)
        self.assertGreaterEqual(record["last_activity_at"], now - 5)

    def test_future_stamp_clamped_at_store(self):
        self.channel.set_goal({
            "state": "running",
            "started_at": time.time() + 100000,
            "last_activity_at": time.time() + 100000,
        })
        goal = self.channel.get_goal()
        self.assertLessEqual(goal["last_activity_at"], time.time() + 5)
        self.channel.set_goal({
            "state": "running",
            "last_activity_at": time.time() - 31 * 60,
        })
        self.assertIsNone(self.channel.get_goal())

    def test_begin_resumes_paused_goal(self):
        now = time.time()
        self.channel.set_goal({
            "state": "paused", "updated_at": now - 60,
            "started_at": now - 3600,
        })
        record = _route.begin_browser_goal()
        self.assertEqual(record["state"], "running")
        self.assertEqual(self.channel.get_goal()["state"], "running")
        command = self.channel._take_command(timeout=1)
        self.assertEqual(command["kind"], "goal-start")

    def test_goal_end_clears_stale_observation(self):
        self.channel.store_observation({
            "v": 1, "observation_pass_id": "old", "observations": []})
        self.assertIsNotNone(self.channel.get_latest_observation())
        self.channel.set_goal(None)
        self.assertIsNone(self.channel.get_latest_observation())


class TestChannelHardening(_ChannelMixin):
    def test_dispatched_act_never_reads_as_nothing_done(self):
        for index in range(1100):
            self.channel.queue_act_command(
                {"kind": "act", "command_id": "c%d" % index})
            self.channel._take_command(timeout=1)
        self.assertFalse(self.channel.cancel_act_command("c0"))
        self.assertFalse(self.channel.cancel_act_command("c1099"))

    def test_oversized_body_refused(self):
        status, _payload = self.request(
            "POST", "/observation", token=self.channel.token,
            raw=b"x" * (2 * 1024 * 1024 + 1))
        self.assertIn(status, (400, 413))

    def test_bad_token_403_and_non_ascii_token_safe(self):
        status, _payload = self.request(
            "POST", "/disconnect", {"v": 1}, token="wrong")
        self.assertEqual(status, 403)
        status, _payload = self.request(
            "POST", "/disconnect", {"v": 1}, token="caf\xe9")
        self.assertEqual(status, 403)

    def test_invalid_timeouts_refused_by_route(self):
        for bad in (float("nan"), float("inf"), 0, -1, True, "30"):
            result = _route.send_act_command(
                {"action": "click", "name": "Go"}, timeout=bad)
            self.assertFalse(result["ok"], bad)
            self.assertIn("nothing was done", result["error"])
            observation, error = _route.request_observation(timeout=bad)
            self.assertIsNone(observation)
            self.assertIn("nothing was observed", error)


class TestBridgeHostLifecycle(unittest.TestCase):
    def test_observation_rejection_not_acked(self):
        host = _host_mod.BridgeHost()

        class Client:
            def post_observation(self, obs):
                return 400, {"error": "bad observation"}

        host.client = Client()
        reply = host.handle_native_message({
            "v": 1, "kind": "observation",
            "observation_pass_id": "p1", "observations": []})
        self.assertEqual(reply["kind"], "error")
        self.assertIn("400", reply["error"])

    def test_dispatch_write_failure_fails_waiter(self):
        host = _host_mod.BridgeHost()
        posted = []

        class Client:
            def post_act_result(self, payload):
                posted.append(payload)
                return 200, {}

        class DeadStdout:
            def write(self, data):
                raise OSError("broken pipe")

            def flush(self):
                raise OSError("broken pipe")

        host._stdout = DeadStdout()
        host._dispatch_command(
            {"v": 1, "kind": "act", "command_id": "c1",
             "action": "click"}, client=Client())
        self.assertEqual(len(posted), 1)
        self.assertFalse(posted[0]["result"]["ok"])
        self.assertIn("nothing was done", posted[0]["result"]["error"])

    def test_dispatch_without_stdout_fails_observe_waiter(self):
        host = _host_mod.BridgeHost()
        posted = []

        class Client:
            def post_observation(self, payload):
                posted.append(payload)
                return 200, {}

        host._stdout = None
        host._dispatch_command(
            {"v": 1, "kind": "observe",
             "observation_pass_id": "p9"}, client=Client())
        self.assertEqual(len(posted), 1)
        self.assertIn("nothing was observed", posted[0]["error"])

    def test_disconnect_carries_host_id(self):
        host = _host_mod.BridgeHost(host_id="host-xyz")
        seen = []

        class Client:
            def post_disconnect(self, host_id=None):
                seen.append(host_id)
                return 200, {}

        host._notify_disconnect(Client())
        self.assertEqual(seen, ["host-xyz"])


NODE_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[2], 'utf8');
function makeWorld(opts) {
  opts = opts || {};
  const world = {
    ports: [], alarms: new Map(), listeners: {}, session: {},
    tabs: opts.tabs || [{ id: 5, url: 'https://example.com/page', active: true }],
    granted: new Set(opts.granted || ['https://example.com/*']),
    executeImpl: opts.executeImpl || null,
    hostAbsent: !!opts.hostAbsent,
  };
  function makePort() {
    const p = {
      dead: false, sent: [], msgListeners: [], discListeners: [],
      onMessage: { addListener: (f) => p.msgListeners.push(f) },
      onDisconnect: { addListener: (f) => p.discListeners.push(f) },
      postMessage(m) {
        if (p.dead) throw new Error('Attempting to use a disconnected port object');
        p.sent.push(m);
      },
      disconnect() { p.kill(false); },
      kill(notify) {
        if (p.dead) return;
        p.dead = true;
        if (notify !== false) p.discListeners.forEach((f) => f());
      },
      emit(m) { p.msgListeners.forEach((f) => f(m)); },
    };
    world.ports.push(p);
    if (world.hostAbsent) {
      queueMicrotask(() => {
        world.chrome.runtime.lastError =
          { message: 'Specified native messaging host not found.' };
        p.kill(true);
        world.chrome.runtime.lastError = null;
      });
    }
    return p;
  }
  world.chrome = {
    runtime: {
      lastError: null,
      connectNative: () => makePort(),
      onMessage: { addListener: (f) => { world.listeners.runtimeMessage = f; } },
      onStartup: { addListener: (f) => { world.listeners.startup = f; } },
    },
    alarms: {
      create: (name, o) => world.alarms.set(name, o),
      clear: (name, cb) => { const had = world.alarms.delete(name); if (cb) cb(had); },
      onAlarm: { addListener: (f) => { world.listeners.alarm = f; } },
    },
    storage: { session: {
      set: (obj, cb) => { Object.assign(world.session, obj); if (cb) cb(); },
      get: (key, cb) => cb({ [key]: world.session[key] }),
    } },
    tabs: {
      query: async () => world.tabs.filter((t) => t.active),
      get: async (id) => {
        const t = world.tabs.find((x) => x.id === id);
        if (!t) throw new Error('No tab with id: ' + id + '.');
        return t;
      },
      update: async (id, o) => {
        const t = world.tabs.find((x) => x.id === id);
        if (t) t.url = o.url;
      },
    },
    permissions: {
      contains: async ({ origins }) => origins.every((o) => world.granted.has(o)),
      request: async () => false,
    },
    scripting: {
      executeScript: async (args) => {
        if (world.executeImpl) return world.executeImpl(args, world);
        if (args.files && args.files[0] === 'act.js') {
          return [{ frameId: 0, result: { ok: true, status: 'clicked', report: 'Clicked.' } }];
        }
        if (args.files && args.files[0] === 'observe.js') {
          return [{ frameId: 0, result: { url: world.tabs[0].url, frames: [] } }];
        }
        return [{ frameId: 0, result: null }];
      },
    },
  };
  const ctx = vm.createContext(
    { chrome: world.chrome, console, URL, Promise, setTimeout, queueMicrotask });
  vm.runInContext(src, ctx);
  return world;
}
const tick = () => new Promise((r) => setTimeout(r, 10));
function startGoal(w) {
  return new Promise((resolve) => {
    w.listeners.runtimeMessage({ v: 1, kind: 'goal-start' }, null, resolve);
  });
}
(async () => {
  const out = {};
  let w = makeWorld();
  let replyPromise = startGoal(w);
  await tick();
  w.ports[0].emit({ v: 1, kind: 'hello', host_id: 'A' });
  out.startReply = await replyPromise;
  const portA = w.ports[0];
  w.listeners.runtimeMessage({ v: 1, kind: 'goal-end' }, null, () => {});
  replyPromise = startGoal(w);
  await tick();
  w.ports[1].emit({ v: 1, kind: 'hello', host_id: 'B' });
  await replyPromise;
  portA.discListeners.forEach((f) => f());
  w.listeners.alarm({ name: 'vyuk-browser-wake' });
  await tick();
  out.portsAfterStaleDisconnect = w.ports.length;

  w = makeWorld({ hostAbsent: true });
  replyPromise = startGoal(w);
  out.absentReply = await replyPromise;
  for (let i = 0; i < 6; i++) {
    w.listeners.alarm({ name: 'vyuk-browser-wake' });
    await tick();
  }
  out.absentAlarms = [...w.alarms.keys()];
  out.absentGoalActive = w.session.vyukGoalActive;
  out.absentAttempts = w.ports.length;

  w = makeWorld({ executeImpl: async (args) => {
    if (args.files) {
      throw new Error('Cannot access contents of the page. Extension manifest must request permission to access the respective host.');
    }
    return [{ frameId: 0, result: null }];
  } });
  replyPromise = startGoal(w);
  await tick();
  w.ports[0].emit({ v: 1, kind: 'hello', host_id: 'H' });
  await replyPromise;
  w.ports[0].emit({ v: 1, kind: 'act', command_id: 'c1', action: 'click', name: 'Pay' });
  await tick(); await tick();
  out.revokeResult = w.ports[0].sent.filter((m) => m.kind === 'act-result');

  w = makeWorld({
    granted: ['https://example.com/*', 'https://bank.example/*'],
    executeImpl: async (args, world) => {
      if (args.files && args.files[0] === 'act.js') {
        return [{ frameId: 0, result: { ok: true, status: 'clicked', report: 'Clicked on ' + world.tabs[0].url } }];
      }
      world.tabs[0].url = 'https://bank.example/transfer';
      return [{ frameId: 0, result: null }];
    },
  });
  replyPromise = startGoal(w);
  await tick();
  w.ports[0].emit({ v: 1, kind: 'hello', host_id: 'H' });
  await replyPromise;
  w.ports[0].emit({ v: 1, kind: 'act', command_id: 'c2', action: 'click', name: 'Send' });
  await tick(); await tick();
  out.navigatedResult = w.ports[0].sent.filter((m) => m.kind === 'act-result');

  w = makeWorld();
  replyPromise = startGoal(w);
  await tick();
  w.ports[0].emit({ v: 1, kind: 'hello', host_id: 'H' });
  await replyPromise;
  w.ports[0].emit({ v: 1, kind: 'observe', observation_pass_id: 'p1', target: { tabId: 999 } });
  w.ports[0].emit({ v: 1, kind: 'act', command_id: 'c4', action: 'click', name: 'Go', target: { tabId: 0 } });
  await tick(); await tick();
  out.observeClosed = w.ports[0].sent.filter((m) => m.kind === 'observation');
  out.actBadTab = w.ports[0].sent.filter((m) => m.kind === 'act-result');

  let releaseAct = null;
  let actCalls = 0;
  w = makeWorld({ executeImpl: async (args) => {
    if (args.files && args.files[0] === 'act.js') {
      actCalls += 1;
      if (actCalls > 1) {
        await new Promise((r) => { releaseAct = r; });
      }
      return [{ frameId: 0, result: { ok: true, status: 'clicked', report: 'Clicked.' } }];
    }
    return [{ frameId: 0, result: null }];
  } });
  replyPromise = startGoal(w);
  await tick();
  w.ports[0].emit({ v: 1, kind: 'hello', host_id: 'H' });
  await replyPromise;
  w.ports[0].emit({ v: 1, kind: 'act', command_id: 'c3', action: 'click', name: 'Go' });
  await tick(); await tick();
  w.listeners.runtimeMessage({ v: 1, kind: 'goal-end' }, null, () => {});
  if (releaseAct) releaseAct();
  await tick(); await tick();
  out.portsAfterGoalEndLateResult = w.ports.length;

  console.log('RESULT ' + JSON.stringify(out));
})().catch((err) => {
  console.log('RESULT ' + JSON.stringify({ fatal: String(err && err.stack || err) }));
});
"""


@unittest.skipUnless(shutil.which("node"), "node not available")
class TestServiceWorkerLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            harness = pathlib.Path(tmp) / "harness.js"
            harness.write_text(NODE_HARNESS, encoding="utf-8")
            proc = subprocess.run(
                ["node", str(harness),
                 str(TREE / "browser_extension" / "background.js")],
                capture_output=True, text=True, timeout=60)
        lines = [line for line in proc.stdout.splitlines()
                 if line.startswith("RESULT ")]
        if not lines:
            raise AssertionError(
                "node harness produced no result: %s %s"
                % (proc.stdout, proc.stderr))
        cls.out = json.loads(lines[-1][len("RESULT "):])
        if "fatal" in cls.out:
            raise AssertionError(cls.out["fatal"])

    def test_goal_start_reply_ok_after_hello(self):
        self.assertTrue(self.out["startReply"]["ok"])

    def test_stale_disconnect_does_not_orphan_new_port(self):
        self.assertEqual(self.out["portsAfterStaleDisconnect"], 2)

    def test_absent_host_reply_names_error_and_alarm_stops(self):
        self.assertFalse(self.out["absentReply"]["ok"])
        self.assertIn("not found", self.out["absentReply"]["error"])
        self.assertEqual(self.out["absentAlarms"], [])
        self.assertFalse(self.out["absentGoalActive"])
        self.assertLessEqual(self.out["absentAttempts"], 5)

    def test_permission_revoke_mid_act_asks_plainly(self):
        result = self.out["revokeResult"][0]["result"]
        self.assertFalse(result["ok"])
        self.assertEqual(result["needs_permission"],
                         "https://example.com")

    def test_navigation_mid_act_refuses(self):
        result = self.out["navigatedResult"][0]["result"]
        self.assertFalse(result["ok"])
        self.assertIn("page changed", result["error"])

    def test_stale_tab_handles_refuse_with_flag(self):
        observe = self.out["observeClosed"][0]
        self.assertTrue(observe["tab_closed"])
        self.assertIn("closed", observe["error"])
        act = self.out["actBadTab"][0]["result"]
        self.assertFalse(act["ok"])
        self.assertTrue(act["tab_closed"])

    def test_late_result_does_not_resurrect_port(self):
        self.assertEqual(self.out["portsAfterGoalEndLateResult"], 1)


if __name__ == "__main__":
    unittest.main()
