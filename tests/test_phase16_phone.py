"""Phase 16, item 16e — PC and phone as one.

Three sub-features, each with its honest ceiling: find my phone
(last LAN sighting + Bluetooth range — NO GPS/live location),
ring my phone (a Phone Link call to the owner's own number,
confirm every time), phone notifications (the Notifications
tab read by UIA, bodies withheld until "read it"), and the
companion reverse-push (POST /notify + the banner on the phone
page). The Phone Link GUI path is UNVERIFIED on real Windows
(R-16-DEP-4: gate entry 14c-call-person is still KNOWN-GAP),
so every test here drives a fake driver with a canned UIA tree
— the real driver, the real parser, the real gate and the real
read-back run, but no real app. Live HTTP is blocked in this
sandbox, so the /api/notify endpoint is driven through a
socketpair into the real handler, not over the network.
"""

import json
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
from core import abuse_guard
from core import injection
from core import companion as comp
from core import phone_link as pl
from core.funnel.tool_classification import classify_call, tool_tier
from core.funnel.tools_gate import _needs_confirmation
from core.funnel.tools_registry import tools
from core.memory.memory import MemoryStore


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


_NOTIFICATION_TREE = """\
• Phone Link [Window]
  • Notifications [TabItem]
  • WhatsApp [ListItem]
    • WhatsApp [Text]
    • Mum [Text]
    • See you at six [Text]
    • 10:24 [Text]
  • Messages [ListItem]
    • Messages [Text]
    • Bank [Text]
    • Your code is 123456 [Text]
    • 5 min ago [Text]
"""


class _FakeDriver(pl.PhoneLinkDriver):
    """Fake Phone Link: every check scripted, notifications from
    a canned UIA tree."""

    def __init__(self, app=True, paired=True, bluetooth=True,
                 permission=True, phone_name="Fake Phone",
                 tree=_NOTIFICATION_TREE, call_state="in_call"):
        self._app = app
        self._paired = paired
        self._bluetooth = bluetooth
        self._permission = permission
        self._phone_name = phone_name
        self._tree = tree
        self._call_state = call_state
        self.launched = False
        self.called = []
        self._tapped = False

    def app_present(self):
        return self._app, "fake"

    def phone_paired(self):
        return self._paired, self._phone_name if self._paired else "none"

    def bluetooth_on(self):
        return self._bluetooth, "fake"

    def calls_permission_on(self):
        return self._permission, "fake"

    def launch(self):
        self.launched = True
        return True, "fake launch"

    def open_calls(self):
        if self._paired is False:
            return False, "Phone Link is showing its pair-your-phone screen"
        return True, "fake Calls tab"

    def search_and_call(self, number, name):
        self.called.append((number, name))
        self._tapped = True
        return True, "fake Call tap"

    def read_call_state(self):
        if self._tapped:
            return {"state": self._call_state, "detail": "fake"}
        return {"state": "idle", "detail": "fake"}

    def end_call(self):
        return True, "fake End call tap"

    def open_notifications(self):
        if self._paired is False:
            return False, ("Phone Link opened on its pair-your-phone "
                           "screen — no phone is paired")
        return True, "fake Notifications tab"

    def read_notifications(self):
        if self._tree is None:
            return {"state": "unknown", "items": [],
                    "detail": "Phone Link's window could not be read"}
        return {"state": "ok",
                "items": pl._parse_notification_tree(self._tree),
                "detail": "fake read"}


class _FakeStore:
    """Stand-in for VoiceAgentStore: captures record_call args."""

    def __init__(self):
        self.rows = []

    def record_call(self, direction, number, agent_id, started, ended,
                    outcome, transcript, disclosure=None):
        row = {"id": len(self.rows) + 1, "direction": direction,
               "number": number, "agent_id": agent_id,
               "started": started, "ended": ended, "outcome": outcome,
               "transcript": transcript, "disclosure": disclosure}
        self.rows.append(row)
        return row

    def update_call_end(self, call_id, ended, outcome=None, note=None):
        for row in self.rows:
            if row["id"] != call_id:
                continue
            if row["ended"] is not None:
                return None
            row["ended"] = ended
            if outcome is not None:
                row["outcome"] = outcome
            if note is not None:
                row["transcript"].append(
                    {"step": len(row["transcript"]), "kind": "ended",
                     "detail": note})
            return dict(row)
        return None

    def latest_open_phone_link_call(self):
        for row in reversed(self.rows):
            if (row["direction"] == "out"
                    and row["agent_id"] is None
                    and row["outcome"] == "phone-link"
                    and row["ended"] is None):
                return dict(row)
        return None

    def close(self):
        pass


class _FakeCompanion:
    """A companion that saw the phone ``ago_s`` seconds ago."""

    def __init__(self, ago_s=None):
        # Half a minute past the whole minute, so the answer's
        # truncation ("12 minutes ago") cannot flip on a
        # microsecond boundary between the two time.time() calls.
        self._ago_s = None if ago_s is None else ago_s + 30

    def is_running(self):
        return self._ago_s is not None

    def last_seen(self):
        if self._ago_s is None:
            return None
        return time.time() - self._ago_s

    def notify(self, text):
        # The fake companion is never running.
        return False, ("The companion is not running — start it "
                       "first, pair the phone, and the banner will "
                       "show on its page.")


class _TmpData(unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self._cfg = mock.patch("core.config.DATA_DIR",
                               str(self.data_dir))
        self._cfg.start()
        # The ring places a real (fake-driver) call: the abuse
        # guard's counters live in a fresh file per test, and the
        # fact store is a temp MemoryStore, so the real stores
        # are never touched.
        self._orig_counters = abuse_guard.counters_path
        abuse_guard.counters_path = lambda: self.data_dir / "counters.json"
        self._mem = MemoryStore(db_path=str(self.data_dir / "memory.db"))
        self._mem_patch = mock.patch(
            "core.memory.memory.memory_store", self._mem)
        self._mem_patch.start()

    def tearDown(self):
        self._mem_patch.stop()
        abuse_guard.counters_path = self._orig_counters
        self._cfg.stop()
        self._tmp.cleanup()


class TestNotificationParse(_TmpData):
    def test_card_pass(self):
        items = pl._parse_notification_tree(_NOTIFICATION_TREE)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0], {"app": "WhatsApp", "sender": "Mum",
                                    "body": "See you at six",
                                    "time": "10:24"})
        self.assertEqual(items[1], {"app": "Messages", "sender": "Bank",
                                    "body": "Your code is 123456",
                                    "time": "5 min ago"})

    def test_chrome_lines_are_dropped(self):
        tree = ("• Phone Link [Window]\n"
                "  • Notifications [TabItem]\n"
                "  • Calls [TabItem]\n"
                "  • WhatsApp [ListItem]\n"
                "    • WhatsApp [Text]\n"
                "    • Mum [Text]\n"
                "    • Hi [Text]\n")
        items = pl._parse_notification_tree(tree)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["sender"], "Mum")

    def test_line_run_fallback(self):
        # No card-type lines: fields arrive in order, a time
        # field closes each item.
        tree = ("• Phone Link [Window]\n"
                "  • WhatsApp [Text]\n"
                "  • Mum [Text]\n"
                "  • See you at six [Text]\n"
                "  • 10:24 [Text]\n"
                "  • Messages [Text]\n"
                "  • Bank [Text]\n"
                "  • Code 123 [Text]\n"
                "  • now [Text]\n")
        items = pl._parse_notification_tree(tree)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["sender"], "Mum")
        self.assertEqual(items[1]["time"], "now")

    def test_duplicates_collapse_and_unparseable_is_empty(self):
        tree = _NOTIFICATION_TREE + _NOTIFICATION_TREE.split(
            "• Phone Link [Window]\n", 1)[1]
        items = pl._parse_notification_tree(tree)
        self.assertEqual(len(items), 2)
        self.assertEqual(pl._parse_notification_tree("garbage\n"), [])
        self.assertEqual(pl._parse_notification_tree(""), [])


class TestReadNotifications(_TmpData):
    def test_new_then_seen(self):
        driver = _FakeDriver()
        first = pl.read_phone_notifications(
            driver, data_dir=self.data_dir)
        self.assertTrue(first["ok"])
        self.assertEqual(len(first["items"]), 2)
        self.assertEqual(len(first["new"]), 2)
        # The seen file holds ids only — no notification body.
        seen_path = self.data_dir / "phone_notifications_seen.json"
        self.assertTrue(seen_path.exists())
        self.assertNotIn("See you at six",
                         seen_path.read_text(encoding="utf-8"))
        self.assertNotIn("123456",
                         seen_path.read_text(encoding="utf-8"))
        second = pl.read_phone_notifications(
            driver, data_dir=self.data_dir)
        self.assertEqual(second["new"], [])
        self.assertEqual(len(second["items"]), 2)

    def test_unpaired_refuses_with_the_fix(self):
        driver = _FakeDriver(paired=False)
        result = pl.read_phone_notifications(
            driver, data_dir=self.data_dir)
        self.assertFalse(result["ok"])
        self.assertIn("pair-your-phone", result["detail"])
        self.assertEqual(result["items"], [])

    def test_unreadable_tree_is_honest(self):
        driver = _FakeDriver(tree=None)
        result = pl.read_phone_notifications(
            driver, data_dir=self.data_dir)
        self.assertFalse(result["ok"])
        self.assertIn("could not be read", result["detail"])


class TestFindMyPhone(_TmpData):
    def test_last_seen_and_bluetooth(self):
        result = pl.find_my_phone(
            driver=_FakeDriver(),
            companion_session=_FakeCompanion(ago_s=12 * 60))
        self.assertTrue(result["ok"])
        self.assertIn("connected to the laptop 12 minutes ago",
                      result["message"])
        self.assertIn("in Bluetooth range", result["message"])
        # No location is ever claimed.
        self.assertNotIn("kitchen", result["message"].lower())
        self.assertNotIn("room", result["message"].lower())

    def test_just_now_sighting(self):
        result = pl.find_my_phone(
            driver=_FakeDriver(bluetooth=False),
            companion_session=_FakeCompanion(ago_s=30))
        self.assertIn("just now", result["message"])
        self.assertNotIn("Bluetooth range", result["message"])

    def test_nothing_can_see_it_is_the_find_my_handoff(self):
        result = pl.find_my_phone(
            driver=_FakeDriver(paired=False, bluetooth=False),
            companion_session=_FakeCompanion())
        self.assertFalse(result["ok"])
        self.assertIn("I can't see your phone from here",
                      result["message"])
        self.assertEqual(result["find_my_url"],
                         "https://www.google.com/android/find")
        self.assertEqual(result["phone_kind"], "google")

    def test_iphone_gets_apple_find_my(self):
        # Paired (so the name — and the kind — is known) but out
        # of Bluetooth range and never seen on the Wi-Fi: the
        # pairing note plus the Apple handoff.
        result = pl.find_my_phone(
            driver=_FakeDriver(paired=True, bluetooth=False,
                               phone_name="Aayur's iPhone"),
            companion_session=_FakeCompanion())
        self.assertFalse(result["ok"])
        self.assertEqual(result["find_my_url"],
                         "https://www.icloud.com/find")
        self.assertEqual(result["phone_kind"], "apple")
        self.assertIn("Apple Find My", result["message"])
        self.assertIn("paired with Phone Link", result["message"])

    def test_no_location_word_for_which_room(self):
        # "Where's my phone — which room?" refuses the room.
        result = pl.find_my_phone(
            driver=_FakeDriver(),
            companion_session=_FakeCompanion(ago_s=60))
        self.assertNotIn("room", result["message"].lower().replace(
            "bluetooth range", ""))


class TestRingMyPhone(_TmpData):
    def test_no_number_known_asks_and_remembers(self):
        result = pl.ring_my_phone(driver=_FakeDriver(),
                                  store=_FakeStore())
        self.assertFalse(result["ok"])
        self.assertTrue(result["needs_number"])
        self.assertIn("don't know your number", result["message"])
        self.assertEqual(_FakeDriver().called, [])

    def test_number_given_rings_and_is_remembered(self):
        driver = _FakeDriver()
        store = _FakeStore()
        result = pl.ring_my_phone("+44 7000 111111", driver=driver,
                                  confirm=lambda: True, store=store)
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertFalse(result["needs_number"])
        self.assertEqual(driver.called,
                         [("447000111111", "+44 7000 111111")])
        fact = self._mem.get_fact("general", "my phone number")
        self.assertIsNotNone(fact)
        self.assertEqual(fact["value"], "+44 7000 111111")
        # The second ring uses the remembered number — no ask.
        driver2 = _FakeDriver()
        result2 = pl.ring_my_phone(driver=driver2,
                                   confirm=lambda: True, store=_FakeStore())
        self.assertTrue(result2["ok"])
        self.assertEqual(driver2.called,
                         [("447000111111", "+44 7000 111111")])

    def test_nonsense_number_refuses(self):
        result = pl.ring_my_phone("hello", driver=_FakeDriver(),
                                  store=_FakeStore())
        self.assertFalse(result["ok"])
        self.assertTrue(result["needs_number"])

    def test_unpaired_refuses_before_dialling(self):
        driver = _FakeDriver(paired=False)
        result = pl.ring_my_phone("+44 7000 111111", driver=driver,
                                  confirm=lambda: True, store=_FakeStore())
        self.assertFalse(result["ok"])
        self.assertEqual(driver.called, [])


class TestCompanionNotify(_TmpData):
    def test_last_seen_tracks_tokens(self):
        session = comp._CompanionSession()
        self.assertIsNone(session.last_seen())
        token = session.issue_token("192.168.1.5")
        self.assertIsNotNone(session.last_seen())
        self.assertTrue(session.valid_token(token))
        self.assertIsNotNone(session.last_seen())
        # An expired token is gone, and the sighting with it.
        session.tokens[token]["created"] = time.time() - 9 * 3600
        self.assertFalse(session.valid_token(token))
        self.assertIsNone(session.last_seen())

    def test_notify_needs_a_running_companion(self):
        session = comp._CompanionSession()
        ok, reason = session.notify("the download finished")
        self.assertFalse(ok)
        self.assertIn("not running", reason)
        self.assertIsNone(session.pending_notify())

    def test_notify_sets_and_expires(self):
        session = comp._CompanionSession()
        with mock.patch.object(session, "is_running",
                               return_value=True):
            ok, text = session.notify("the download finished")
            self.assertTrue(ok)
            self.assertEqual(text, "the download finished")
            note = session.pending_notify()
            self.assertEqual(note["text"], "the download finished")
            self.assertIn("id", note)
            # A stale banner expires instead of lingering.
            session._notify["at"] = time.time() - 6 * 60
            self.assertIsNone(session.pending_notify())
            # Too long is refused, never truncated silently.
            ok, reason = session.notify("x" * 281)
            self.assertFalse(ok)
            self.assertIn("too long", reason)

    def test_post_notify_endpoint_over_socketpair(self):
        # Live HTTP is blocked in this sandbox, so the real
        # handler is driven through a socketpair — a real HTTP
        # request in, a real HTTP response out, no network.
        session = comp._CompanionSession()
        token = session.issue_token("127.0.0.1")
        with mock.patch.object(session, "is_running",
                               return_value=True):
            client, server_sock = socket.socketpair()
            try:
                body = json.dumps({"text": "hello phone"}).encode()
                request = (
                    b"POST /api/notify HTTP/1.1\r\n"
                    b"Host: x\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Cookie: vyuk-companion=" + token.encode() +
                    b"\r\nContent-Length: " + str(len(body)).encode() +
                    b"\r\nConnection: close\r\n\r\n" + body)
                client.sendall(request)
                server = mock.Mock()
                server.session = session
                comp._CompanionHandler(server_sock,
                                       ("127.0.0.1", 1234), server)
                # The handler is driven directly (no server loop),
                # so nobody closes its socket — close it here, after
                # the response is written, so the read below sees EOF.
                server_sock.close()
                response = b""
                client.settimeout(5)
                while True:
                    chunk = client.recv(4096)
                    if not chunk:
                        break
                    response += chunk
            finally:
                client.close()
                try:
                    server_sock.close()
                except OSError:
                    pass
        head, _, payload = response.partition(b"\r\n\r\n")
        self.assertIn(b"200", head.split(b"\r\n")[0])
        self.assertEqual(json.loads(payload),
                         {"notified": True, "text": "hello phone"})
        self.assertEqual(session.pending_notify()["text"], "hello phone")

    def test_post_notify_without_a_token_is_401(self):
        session = comp._CompanionSession()
        client, server_sock = socket.socketpair()
        try:
            body = json.dumps({"text": "hello"}).encode()
            request = (
                b"POST /api/notify HTTP/1.1\r\n"
                b"Host: x\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: " + str(len(body)).encode() +
                b"\r\nConnection: close\r\n\r\n" + body)
            client.sendall(request)
            server = mock.Mock()
            server.session = session
            comp._CompanionHandler(server_sock, ("127.0.0.1", 1234),
                                   server)
            # See the note in the test above: close the server end
            # after the handler finishes, so the read sees EOF.
            server_sock.close()
            response = b""
            client.settimeout(5)
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    break
                response += chunk
        finally:
            client.close()
            try:
                server_sock.close()
            except OSError:
                pass
        head, _, _payload = response.partition(b"\r\n\r\n")
        self.assertIn(b"401", head.split(b"\r\n")[0])
        self.assertIsNone(session.pending_notify())


class TestVoicePhone(_TmpData):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        self._driver_patch = mock.patch.object(
            pl, "WindowsPhoneLinkDriver", _FakeDriver)
        self._driver_patch.start()
        self._session_patch = mock.patch(
            "core.companion.get_session",
            return_value=_FakeCompanion(ago_s=12 * 60))
        self._session_patch.start()
        # The ring logs to the Calls store: keep it in a fake, so
        # no record lands in the real assistant.db (VoiceAgentStore
        # binds DATA_DIR at import, so the config patch alone
        # would not redirect it).
        self._store_patch = mock.patch.object(
            pl, "_default_store", return_value=_FakeStore())
        self._store_patch.start()

    def tearDown(self):
        self._store_patch.stop()
        self._session_patch.stop()
        self._driver_patch.stop()
        super().tearDown()

    def test_find_is_a_read(self):
        self.assertFalse(_needs_confirmation("find_my_phone", {}))
        kind = classify_call("find_my_phone", {})
        self.assertTrue(kind.is_read)
        speech = _result(_call("find_my_phone", {}))
        self.assertIn("12 minutes ago", speech)
        self.assertIn("Bluetooth range", speech)

    def test_notifications_list_withholds_bodies(self):
        self.assertFalse(_needs_confirmation(
            "phone_notifications", {"action": "list"}))
        speech = _result(_call("phone_notifications",
                               {"action": "list"}))
        self.assertIn("Mum (WhatsApp)", speech)
        self.assertIn("Bank (Messages)", speech)
        self.assertNotIn("See you at six", speech)
        self.assertNotIn("123456", speech)
        self.assertIn("read it", speech)

    def test_notifications_read_shows_one_body(self):
        speech = _result(_call("phone_notifications",
                               {"action": "read", "index": "0"}))
        self.assertIn("Mum", speech)
        self.assertIn("See you at six", speech)

    def test_notify_is_free_and_sends(self):
        kind = classify_call("notify_my_phone",
                             {"text": "the download finished"})
        self.assertFalse(kind.needs_confirmation)
        self.assertFalse(kind.is_read)
        # Free by design, class "companion": T1 with the class
        # named in the tier reason.
        tier, reason = tool_tier("notify_my_phone",
                                 {"text": "the download finished"})
        self.assertEqual(tier, "T1")
        self.assertIn("companion", reason)
        # The funnel still needs a confirm handler present (the
        # user's window, in the real app) before it runs a
        # non-read tool — approve=True registers the always-yes
        # handler, and the tool itself asks nothing further.
        # The companion is not running in this test, so the tool
        # refuses honestly instead of pretending to send.
        speech = _result(_call(
            "notify_my_phone", {"text": "the download finished"},
            approve=True))
        self.assertIn("not running", speech)

    def test_ring_asks_once_then_rings(self):
        self.assertTrue(_needs_confirmation(
            "ring_my_phone", {"number": "+44 7000 111111"}))
        payload = _call("ring_my_phone",
                        {"number": "+44 7000 111111"})
        self.assertEqual(payload.get("kind"), "not_confirmed")
        speech = _result(_call(
            "ring_my_phone", {"number": "+44 7000 111111"},
            approve=True))
        self.assertIn("Calling", speech)
        # The number is remembered for next time.
        fact = self._mem.get_fact("general", "my phone number")
        self.assertEqual(fact["value"], "+44 7000 111111")

    def test_classification(self):
        kind = classify_call("ring_my_phone",
                             {"number": "+44 7000 111111"})
        self.assertTrue(kind.needs_confirmation)
        self.assertEqual(tool_tier(
            "ring_my_phone",
            {"number": "+44 7000 111111"})[0], "T2")
        kind = classify_call("notify_my_phone",
                             {"text": "hi"})
        self.assertFalse(kind.needs_confirmation)
        # Free by design, class "companion": T1 with the class
        # named in the tier reason.
        tier, reason = tool_tier("notify_my_phone", {"text": "hi"})
        self.assertEqual(tier, "T1")
        self.assertIn("companion", reason)


class TestPhoneWatcher(_TmpData):
    def test_poll_surfaces_sender_and_app_only(self):
        from core.watchers import WatcherEngine

        events: list = []
        engine = WatcherEngine(
            lambda kind, message: events.append((kind, message)))
        with mock.patch.object(pl, "WindowsPhoneLinkDriver",
                               _FakeDriver), \
             mock.patch.object(
                 pl, "read_phone_link_status",
                 return_value={"app_present": True,
                               "phone_paired": True,
                               "bluetooth_on": True,
                               "calls_permission": True,
                               "call_state": "idle",
                               "detail": "fake"}):
            out = engine.tick()
        kinds = [k for k, _m in out]
        self.assertIn("phone_notification", kinds)
        messages = [m for k, m in out if k == "phone_notification"]
        self.assertIn("new message from Mum (WhatsApp)", messages)
        self.assertIn("new message from Bank (Messages)", messages)
        for message in messages:
            self.assertNotIn("See you at six", message)
            self.assertNotIn("123456", message)
        # A second tick inside 60 s does not re-poll.
        out2 = engine.tick()
        self.assertNotIn("phone_notification",
                         [k for k, _m in out2])

    def test_poll_skips_a_closed_phone_link(self):
        from core.watchers import WatcherEngine

        engine = WatcherEngine(lambda kind, message: None)
        with mock.patch.object(
                pl, "read_phone_link_status",
                return_value={"app_present": False,
                              "phone_paired": None,
                              "bluetooth_on": None,
                              "calls_permission": None,
                              "call_state": "unknown",
                              "detail": "fake"}):
            out = engine.tick()
        self.assertNotIn("phone_notification",
                         [k for k, _m in out])


class TestTimings(_TmpData):
    def test_measured_timings(self):
        import time as _time

        driver = _FakeDriver()
        started = _time.perf_counter()
        result = pl.find_my_phone(
            driver=driver,
            companion_session=_FakeCompanion(ago_s=12 * 60))
        elapsed_ms = (_time.perf_counter() - started) * 1000.0
        self.assertTrue(result["ok"])
        print("\n  MEASURED (headless Linux, fake driver + fake "
              "companion): find_my_phone %.2f ms" % elapsed_ms)
        started = _time.perf_counter()
        result = pl.read_phone_notifications(
            driver, data_dir=self.data_dir)
        elapsed_ms = (_time.perf_counter() - started) * 1000.0
        self.assertTrue(result["ok"])
        print("  MEASURED (headless Linux, fake driver, canned "
              "tree): read_phone_notifications %.2f ms" % elapsed_ms)


if __name__ == "__main__":
    unittest.main()
