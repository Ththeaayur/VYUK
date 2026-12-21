import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import click_anywhere_tool as ca
from core.browser import extension_route
from core.desktop import browser_click as click_mod
from core.desktop import browser_elements as elements_mod
from core.desktop import browser_gates as gates
from core.desktop import browser_interact as interact
from core.desktop import browser_read as read_mod
from core.desktop import browser_session as session

ROOT = Path(__file__).resolve().parent.parent


class FakeLoc:
    def __init__(self, typ="text", attrs=None, text="", form=None,
                 describe=None, visible=True):
        self._typ = typ
        self.attrs = dict(attrs or {})
        self._text = text
        self._form = form
        self._describe = describe
        self._visible = visible
        self.filled = []
        self.clicked = []

    def get_attribute(self, name):
        if name == "type":
            return self._typ
        return self.attrs.get(name)

    def scroll_into_view_if_needed(self, timeout=None):
        pass

    def fill(self, text, timeout=None):
        self.filled.append(text)

    def input_value(self, timeout=None):
        return self.filled[-1] if self.filled else ""

    def inner_text(self, timeout=None):
        return self._text

    def is_visible(self):
        return self._visible

    def click(self, timeout=None, button=None):
        self.clicked.append(button or "left")

    def evaluate(self, js):
        if "data-nova-ref" in js or "describe" in js:
            return self._describe
        if "isContentEditable" in js:
            return {"tag": self.attrs.get("tag", "input"),
                    "editable": bool(self.attrs.get("editable"))}
        if "file:" in js:
            return {"file": False, "submit": False}
        return self._form


class FakeBase:
    def __init__(self, locs):
        self._locs = list(locs)

    @property
    def first(self):
        return self._locs[0]

    def count(self):
        return len(self._locs)

    def nth(self, i):
        return self._locs[i]


class FakeKeyboard:
    def __init__(self):
        self.presses = []

    def press(self, key):
        self.presses.append(key)


class FakePage:
    def __init__(self, url="https://example.test/page", title="Page",
                 form=None, focused_kind=""):
        self.url = url
        self._title = title
        self._form = form
        self._focused_kind = focused_kind
        self.keyboard = FakeKeyboard()
        self.closed = False
        self.frames = [self]
        self.main_frame = self

    def title(self):
        return self._title

    def is_closed(self):
        return self.closed

    def wait_for_load_state(self, state, timeout=None):
        pass

    def evaluate(self, js):
        if "activeElement" in js and "vyukSensitive" in js \
                and "closest" not in js:
            return self._focused_kind
        if 'input[type="password"]' in js:
            return False
        if "overlays" in js:
            return {"overlays": 0, "interactive": 1, "textHash": 7,
                    "textLen": 10, "checked": 0, "expanded": 0,
                    "pressed": 0, "selected": 0, "playing": 0}
        return self._form


class BrowserCase(unittest.TestCase):
    def setUp(self):
        self._saved = (session._state.get("context"),
                       session._state.get("snapshot"),
                       list(session._state.get("dialogs") or []))
        session._state["context"] = object()
        session._state["dialogs"] = []

    def tearDown(self):
        (session._state["context"], session._state["snapshot"],
         session._state["dialogs"]) = self._saved

    def wire(self, page, locs, frame=0):
        base = FakeBase(locs)
        return mock.patch.multiple(
            interact,
            _active_page=lambda: page,
            _need_connection=lambda: None,
            _scoped_locator=lambda p, by, t: (base, frame))


class TestSensitiveClassifier(unittest.TestCase):
    def test_autocomplete_tokens(self):
        for token in ("one-time-code", "cc-number", "cc-csc",
                      "current-password"):
            self.assertEqual(
                gates._sensitive_field_kind(
                    {"type": "text", "autocomplete": token}), token)

    def test_name_patterns_and_squashed(self):
        for name in ("otp", "otpCode", "verification_code",
                     "cardNumber", "cvv", "user_pin", "passcode"):
            self.assertTrue(
                gates._sensitive_field_kind(
                    {"type": "text", "name": name}), name)

    def test_benign_names_not_sensitive(self):
        for name in ("shipping_address", "pincode", "cardboard",
                     "username", "search", "company"):
            self.assertIsNone(
                gates._sensitive_field_kind(
                    {"type": "text", "name": name}), name)


class TestTypeSensitive(BrowserCase):
    def test_otp_and_card_fields_refuse_zero_fill(self):
        page = FakePage()
        for attrs in ({"autocomplete": "one-time-code"},
                      {"autocomplete": "cc-number"},
                      {"name": "otp"},
                      {"name": "cvv"}):
            loc = FakeLoc(attrs=attrs)
            with self.wire(page, [loc]):
                out = interact._impl_type("Code", "123456",
                                          "label", False)
            self.assertIn("yours to type", out)
            self.assertEqual(loc.filled, [])

    def test_ambiguous_second_match_sensitive_refuses(self):
        page = FakePage()
        benign = FakeLoc(attrs={"name": "code_hint"})
        otp = FakeLoc(attrs={"autocomplete": "one-time-code"})
        with self.wire(page, [benign, otp]):
            out = interact._impl_type("Code", "123456", "label", False)
        self.assertIn("at least one", out)
        self.assertEqual(benign.filled, [])
        self.assertEqual(otp.filled, [])

    def test_benign_field_still_fills(self):
        page = FakePage()
        loc = FakeLoc(attrs={"name": "username",
                             "autocomplete": "username"})
        with self.wire(page, [loc]):
            out = interact._impl_type("Username", "aayur",
                                      "label", False)
        self.assertIn("Filled", str(out))
        self.assertEqual(loc.filled, ["aayur"])


class TestSubmitGateSensitiveForm(BrowserCase):
    def login_form(self):
        return {"found": True, "has_form": True,
                "sensitive": "password", "action": "/login",
                "buttons": "Continue"}

    def test_classify_sensitive_form_dangerous(self):
        page = FakePage(url="https://example.test/welcome",
                        title="Welcome")
        kind, detail, _signals = gates._classify_submit_intent(
            page, loc=FakeLoc(form=self.login_form()))
        self.assertEqual(kind, "dangerous")
        self.assertIn("password", detail)

    def test_type_submit_login_form_gated(self):
        page = FakePage(url="https://example.test/welcome",
                        title="Welcome")
        loc = FakeLoc(attrs={"name": "username"},
                      form=self.login_form())
        with self.wire(page, [loc]):
            out = interact._impl_type("Username", "aayur",
                                      "label", True)
        self.assertIn("was not submitted", str(out))
        self.assertEqual(page.keyboard.presses, [])
        with self.wire(page, [loc]):
            interact._impl_type("Username", "aayur", "label", True,
                                confirm=True)
        self.assertEqual(page.keyboard.presses, ["Enter"])

    def test_press_enter_focused_otp_gated(self):
        page = FakePage(focused_kind="one-time-code",
                        form={"found": False, "has_form": False})
        with mock.patch.multiple(
                interact, _active_page=lambda: page,
                _need_connection=lambda: None):
            out = interact._impl_press("Enter")
        self.assertIn("Refused", str(out))
        self.assertEqual(page.keyboard.presses, [])
        with mock.patch.multiple(
                interact, _active_page=lambda: page,
                _need_connection=lambda: None):
            interact._impl_press("Enter", confirm=True)
        self.assertEqual(page.keyboard.presses, ["Enter"])

    def test_press_text_focused_otp_refuses(self):
        page = FakePage(focused_kind="one-time-code")
        with mock.patch.multiple(
                interact, _active_page=lambda: page,
                _need_connection=lambda: None):
            out = interact._impl_press("5")
        self.assertIn("yours to type", str(out))
        self.assertEqual(page.keyboard.presses, [])


class TestCredentialReadback(BrowserCase):
    def test_page_text_no_inner_text_fallback(self):
        class LeakPage(FakePage):
            def evaluate(self, js):
                raise RuntimeError("evaluate down")

            def inner_text(self, sel, timeout=None):
                return "typed draft secret"

        self.assertEqual(read_mod._page_text(LeakPage()), "")

    def test_page_text_excluded_note(self):
        class FormPage(FakePage):
            def evaluate(self, js):
                return {"text": "hello", "excluded": 2}

        out = read_mod._page_text(FormPage())
        self.assertIn("hello", out)
        self.assertIn("2 form field(s) was left out", out)

    def test_identity_never_carries_field_value(self):
        loc = FakeLoc(attrs={"value": "4111111111111111",
                             "name": "card", "tag": "input"})
        identity = elements_mod._element_identity(loc)
        self.assertNotIn("4111111111111111", identity)

    def test_identity_contenteditable_text_not_read(self):
        loc = FakeLoc(typ=None, text="my private draft",
                      attrs={"tag": "div", "editable": True,
                             "aria-label": "Notes"})
        identity = elements_mod._element_identity(loc)
        self.assertNotIn("private draft", identity)
        self.assertIn("Notes", identity)

    def test_identity_submit_value_is_label(self):
        loc = FakeLoc(typ="submit", attrs={"value": "Pay now",
                                           "tag": "input"})
        self.assertIn("Pay now",
                      elements_mod._element_identity(loc))

    def test_snapshot_name_js_excludes_editable_text(self):
        js = elements_mod._ELEMENT_JS_HELPERS
        self.assertIn("editable ? null : el.innerText", js)


class TestStaleRefAndTabLifecycle(BrowserCase):
    def wire_click(self, page):
        return mock.patch.multiple(
            click_mod, _active_page=lambda: page,
            _need_connection=lambda: None)

    def test_ref_identity_changed_refuses_zero_click(self):
        page = FakePage()
        loc = FakeLoc(describe={"name": "Delete account",
                                "role": "button"})
        frame = mock.Mock()
        frame.locator.return_value = FakeBase([loc])
        page.frames = [frame]
        session._state["snapshot"] = {
            "url": page.url,
            "refs": {"e1": {"frame": 0, "name": "Settings",
                            "role": "button",
                            "line": 'e1 button "Settings"'}}}
        with self.wire_click(page):
            out = click_mod._impl_click("e1", "ref", False)
        self.assertIn("has changed since the listing", out)
        self.assertEqual(loc.clicked, [])

    def test_ref_identity_same_clicks(self):
        page = FakePage()
        loc = FakeLoc(text="Settings",
                      describe={"name": "Settings",
                                "role": "button"})
        frame = mock.Mock()
        frame.locator.return_value = FakeBase([loc])
        page.frames = [frame]
        session._state["snapshot"] = {
            "url": page.url,
            "refs": {"e1": {"frame": 0, "name": "Settings",
                            "role": "button",
                            "line": 'e1 button "Settings"'}}}
        with self.wire_click(page):
            out = click_mod._impl_click("e1", "ref", False)
        self.assertIn("Clicked", out)
        self.assertEqual(loc.clicked, ["left"])

    def test_tab_closed_mid_click_reported(self):
        page = FakePage()
        loc = FakeLoc(text="Close tab")
        original_click = loc.click

        def closing_click(timeout=None, button=None):
            original_click(timeout=timeout, button=button)
            page.closed = True

        loc.click = closing_click
        out = click_mod._act_on_element(
            page, loc, display="'Close tab'", ask="Close tab",
            kind="click", confirm=False)
        self.assertIn("tab closed right after", out)
        self.assertNotIn("still loading", out)

    def test_dialog_dismissed_never_accepted_and_reported(self):
        page = FakePage()
        handlers = {}
        page.on = lambda event, fn: handlers.__setitem__(event, fn)
        session._attach_dialog_handler(page)
        dialog = mock.Mock()
        dialog.type = "confirm"
        dialog.message = "Delete everything?"
        handlers["dialog"](dialog)
        dialog.dismiss.assert_called_once_with()
        dialog.accept.assert_not_called()
        loc = FakeLoc(text="Go")
        out = click_mod._act_on_element(
            page, loc, display="'Go'", ask="Go", kind="click",
            confirm=False)
        self.assertNotIn("dialog", out.lower().split("clicked")[0])
        session._state["dialogs"] = []
        handlers2 = {}
        page.on = lambda event, fn: handlers2.__setitem__(event, fn)
        session._attach_dialog_handler(page)
        original_click = loc.click

        def dialog_click(timeout=None, button=None):
            original_click(timeout=timeout, button=button)
            handlers2["dialog"](dialog)

        loc.click = dialog_click
        out = click_mod._act_on_element(
            page, loc, display="'Go'", ask="Go", kind="click",
            confirm=False)
        self.assertIn("dismissed without accepting", out)
        self.assertNotIn("No effect followed", out)


class TestDownloadAndRetry(unittest.TestCase):
    def test_partial_download_not_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "report.pdf.crdownload").write_bytes(b"x")
            result = {"report": "clicked it"}
            out = ca._download_outcome(result, {}, tmp)
        self.assertNotIn("downloaded_file", out)
        self.assertEqual(out["download_partial"],
                         "report.pdf.crdownload")
        self.assertIn("not finished", out["report"])

    def test_complete_download_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "report.pdf").write_bytes(b"x")
            result = {"report": "clicked it"}
            out = ca._download_outcome(result, {}, tmp)
        self.assertEqual(out["downloaded_file"], "report.pdf")
        self.assertIn("download finished", out["report"])

    def verify(self, consequential):
        sends = []

        def fake_send(descriptor):
            sends.append(descriptor)
            return {"ok": True, "status": "clicked",
                    "report": "Clicked it."}

        with mock.patch.object(ca, "_extension_send", fake_send), \
                mock.patch.object(
                    ca, "_extension_page_signature",
                    return_value="same"):
            out = ca._extension_click_with_verify(
                {"action": "click", "name": "Pay"}, None,
                action="click", target="Pay", by="dom",
                consequential=consequential)
        return out, sends

    def test_consequential_click_never_retried(self):
        out, sends = self.verify(True)
        self.assertEqual(len(sends), 1)
        self.assertFalse(out["effect_seen"])
        self.assertIn("not clicked again", out["report"])

    def test_benign_click_still_retries_once(self):
        _out, sends = self.verify(False)
        self.assertEqual(len(sends), 2)

    def test_consequential_classifier(self):
        self.assertTrue(ca._click_is_consequential("Pay now"))
        self.assertTrue(ca._click_is_consequential("Delete"))
        self.assertFalse(ca._click_is_consequential("Settings"))


class TestExtensionSeams(unittest.TestCase):
    def test_needs_confirm_becomes_ask(self):
        out = ca._extension_act_result(
            {"ok": False,
             "error": "needs-confirm: that submits a form with a "
                      "password field"},
            action="click", target="Continue", by="dom")
        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "ask")

    def test_confirmed_flag_rides_descriptor(self):
        sent = []

        def fake_send(descriptor):
            sent.append(dict(descriptor))
            return {"ok": True, "status": "clicked",
                    "report": "Clicked."}

        with mock.patch.object(ca, "_extension_send", fake_send), \
                mock.patch.object(
                    ca, "_extension_page_signature",
                    return_value="x"):
            ca._extension_act("click", "Continue", "dom", "button",
                              "Continue", "", True)
        clicks = [d for d in sent if d.get("action") == "click"]
        self.assertTrue(clicks)
        self.assertTrue(clicks[0].get("confirmed"))

    def test_disconnect_mid_action_honesty(self):
        for withdrawn, phrase in ((True, "nothing was done"),
                                  (False, "may still have")):
            channel = mock.Mock()
            channel.queue_act_command.return_value = True
            channel.wait_for_act_result.return_value = None
            channel.cancel_act_command.return_value = withdrawn
            with mock.patch.object(
                    extension_route, "ensure_channel",
                    return_value=(channel, True, "")), \
                    mock.patch.object(
                        extension_route, "begin_browser_goal",
                        return_value={}), \
                    mock.patch.object(
                        extension_route, "get_pinned_tab_id",
                        return_value=None):
                out = extension_route.send_act_command(
                    {"action": "click"}, timeout=0.01)
            self.assertFalse(out["ok"])
            self.assertIn(phrase, out["error"])

    def test_background_single_frame_and_pinned_tab(self):
        src = (ROOT / "browser_extension" / "background.js").read_text()
        self.assertIn("frameIds: [resolved[0].frameId]", src)
        self.assertIn("delete probe.text", src)
        self.assertIn("the tab that was observed has closed", src)
        self.assertNotIn("allFrames: multiFrame", src)


class TestIframeScope(BrowserCase):
    def test_frame_match_scoped_and_gated(self):
        page = FakePage()
        main_base = FakeBase([])
        frame_loc = FakeLoc(text="Pay now")
        frame_base = FakeBase([frame_loc])
        frame = mock.Mock()
        frame.get_by_text.return_value = frame_base
        page.get_by_text = lambda target: main_base
        page.frames = [page, frame]
        base, frame_index = elements_mod._scoped_locator(
            page, "text", "Pay now")
        self.assertEqual(frame_index, 1)
        self.assertIs(base, frame_base)
        with mock.patch.multiple(
                click_mod, _active_page=lambda: page,
                _need_connection=lambda: None,
                _scoped_locator=lambda p, by, t: (frame_base, 1)):
            out = click_mod._impl_click("Pay now", "text", False)
        self.assertIn("Refused", out)
        self.assertIn("embedded frame", out)
        self.assertEqual(frame_loc.clicked, [])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestActJs(unittest.TestCase):
    def run_act(self, scenario):
        harness = """
const fs = require('fs');
const vm = require('vm');
const scenario = %s;
function makeEl(opts) {
  const el = {
    tagName: opts.tag || 'BUTTON',
    innerText: opts.text || '',
    id: opts.id || '',
    disabled: false,
    offsetParent: {},
    form: opts.form || null,
    attrs: opts.attrs || {},
    clicked: 0,
    getAttribute(name) {
      if (name === 'type') return opts.type || '';
      return this.attrs[name] || null;
    },
    hasAttribute() { return false; },
    getBoundingClientRect() {
      return {width: 10, height: 10, left: 0, top: 0};
    },
    scrollIntoView() {},
    dispatchEvent() { return true; },
    click() { this.clicked += 1; },
    closest() { return this.form; },
  };
  return el;
}
const formInputs = (scenario.formInputs || []).map(makeEl);
const form = formInputs.length ? {
  querySelectorAll() { return formInputs; },
} : null;
const el = makeEl(Object.assign({}, scenario.el, {form: form}));
const sandbox = {
  console,
  URL,
  PointerEvent: class {},
  KeyboardEvent: class {},
  Event: class {},
  document: {
    title: 'Page',
    activeElement: el,
    body: {},
    querySelectorAll() { return [el]; },
    querySelector() { return el; },
  },
  window: {
    location: {href: 'https://example.com/page'},
    __vyukAct: Object.assign({denied_origins: []}, scenario.descriptor),
    __vyukRefs: {},
    getComputedStyle() {
      return {display: 'block', visibility: 'visible',
              position: 'static'};
    },
    HTMLInputElement: {prototype: {}},
    HTMLTextAreaElement: {prototype: {}},
  },
};
sandbox.window.document = sandbox.document;
const code = fs.readFileSync(%s, 'utf8');
const result = vm.runInNewContext(code, sandbox);
console.log(JSON.stringify({result, clicked: el.clicked}));
""" % (json.dumps(scenario),
       json.dumps(str(ROOT / "browser_extension" / "act.js")))
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as fh:
            fh.write(harness)
            path = fh.name
        out = subprocess.run(["node", path], capture_output=True,
                             text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_type_otp_refused_in_page(self):
        got = self.run_act({
            "descriptor": {"action": "type", "name": "Code",
                           "text": "123456"},
            "el": {"tag": "INPUT", "type": "text", "text": "Code",
                   "attrs": {"autocomplete": "one-time-code",
                             "aria-label": "Code"}},
        })
        self.assertFalse(got["result"]["ok"])
        self.assertIn("one-time-code", got["result"]["error"])

    def test_submit_in_sensitive_form_needs_confirm(self):
        got = self.run_act({
            "descriptor": {"action": "click", "name": "Continue"},
            "el": {"tag": "BUTTON", "type": "submit",
                   "text": "Continue"},
            "formInputs": [{"tag": "INPUT", "type": "password"}],
        })
        self.assertFalse(got["result"]["ok"])
        self.assertTrue(
            got["result"]["error"].startswith("needs-confirm:"))
        self.assertEqual(got["clicked"], 0)

    def test_submit_confirmed_clicks(self):
        got = self.run_act({
            "descriptor": {"action": "click", "name": "Continue",
                           "confirmed": True},
            "el": {"tag": "BUTTON", "type": "submit",
                   "text": "Continue"},
            "formInputs": [{"tag": "INPUT", "type": "password"}],
        })
        self.assertTrue(got["result"]["ok"])
        self.assertEqual(got["clicked"], 1)

    def test_probe_resolves_without_clicking(self):
        got = self.run_act({
            "descriptor": {"action": "click", "name": "Settings",
                           "probe": True},
            "el": {"tag": "BUTTON", "type": "button",
                   "text": "Settings"},
        })
        self.assertEqual(got["result"]["status"], "resolved")
        self.assertEqual(got["clicked"], 0)

    def test_js_syntax(self):
        for name in ("act.js", "background.js", "observe.js"):
            out = subprocess.run(
                ["node", "--check",
                 str(ROOT / "browser_extension" / name)],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
