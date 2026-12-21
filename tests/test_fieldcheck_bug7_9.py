from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import webbrowser
from unittest import mock

from core import click_anywhere_tool as click_anywhere_mod
from core import confirm_gate, injection
from core.desktop import browser_elements as browser_elements_mod
from core.desktop import browser_session as browser_session_mod
from core.funnel import tools_gate as tools_mod
from core.funnel import tools_handlers_command_url as command_url_mod
from core.funnel import tools_handlers_frame_launch as frame_launch_mod
from core.funnel.tools_registry import tools


def _std_exe(wanted):
    helper = getattr(frame_launch_mod, "_standard_browser_exe", None)
    assert helper is not None, "no standard-location browser lookup"
    return helper(wanted)


class FakeBrowserModule:
    def __init__(self):
        self.registered = {}
        self.background_calls = []

    def get(self, name):
        if name in self.registered:
            return self.registered[name]
        raise webbrowser.Error("could not locate runnable browser")

    def register(self, name, constructor, instance=None, **kwargs):
        self.registered[name] = instance

    def BackgroundBrowser(self, cmdline):
        self.background_calls.append(cmdline)
        return ("controller-for", cmdline)


class ChromeNotFoundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="bug9_chrome_"))
        self.fake = FakeBrowserModule()
        self.patchers = [
            mock.patch.object(webbrowser, "get", self.fake.get),
            mock.patch.object(webbrowser, "register", self.fake.register),
            mock.patch.object(
                webbrowser, "BackgroundBrowser", self.fake.BackgroundBrowser
            ),
            mock.patch("shutil.which", return_value=None),
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.dict(
                os.environ,
                {
                    "ProgramFiles": str(self.tmp / "Program Files"),
                    "ProgramFiles(x86)": str(self.tmp / "Program Files (x86)"),
                    "LOCALAPPDATA": str(self.tmp / "Local"),
                },
            ),
        ]
        for patcher in self.patchers:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patchers):
            patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _plant(self, relative):
        target = self.tmp / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")
        return str(target)

    def test_chrome_found_at_program_files(self):
        planted = self._plant(
            "Program Files/Google/Chrome/Application/chrome.exe")
        found = _std_exe("chrome")
        self.assertEqual(found, planted)
        controller = frame_launch_mod._browser_controller("chrome")
        self.assertEqual(controller, ("controller-for", planted))
        self.assertIn(planted, self.fake.background_calls)

    def test_chrome_found_at_local_appdata(self):
        planted = self._plant(
            "Local/Google/Chrome/Application/chrome.exe")
        found = _std_exe("chrome")
        self.assertEqual(found, planted)
        controller = frame_launch_mod._browser_controller("chrome")
        self.assertEqual(controller, ("controller-for", planted))

    def test_edge_found_at_standard_location(self):
        planted = self._plant(
            "Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
        found = _std_exe("edge")
        self.assertEqual(found, planted)
        controller = frame_launch_mod._browser_controller("edge")
        self.assertEqual(controller, ("controller-for", planted))

    def test_firefox_found_at_standard_location(self):
        planted = self._plant(
            "Program Files/Mozilla Firefox/firefox.exe")
        found = _std_exe("firefox")
        self.assertEqual(found, planted)
        controller = frame_launch_mod._browser_controller("firefox")
        self.assertEqual(controller, ("controller-for", planted))

    def test_no_install_anywhere_returns_none(self):
        self.assertIsNone(_std_exe("chrome"))
        self.assertIsNone(_std_exe("edge"))
        self.assertIsNone(_std_exe("firefox"))
        self.assertIsNone(frame_launch_mod._browser_controller("chrome"))

    def test_unknown_browser_returns_none(self):
        self.assertIsNone(_std_exe("notabrowser"))
        self.assertIsNone(frame_launch_mod._browser_controller("notabrowser"))

    def test_path_found_exe_still_wins(self):
        with mock.patch("shutil.which", return_value="C:\\Tools\\chrome.exe"):
            controller = frame_launch_mod._browser_controller("chrome")
        self.assertEqual(controller, ("controller-for", "C:\\Tools\\chrome.exe"))
        self.assertEqual(
            self.fake.background_calls, ["C:\\Tools\\chrome.exe"])


class ClickPathWiredTests(unittest.TestCase):
    def test_browser_click_registered_with_handler(self):
        record = tools._tools.get("browser_click")
        self.assertIsInstance(record, dict)
        self.assertTrue(callable(record.get("handler")))

    def test_click_anywhere_registered_with_handler(self):
        record = tools._tools.get("click_anywhere")
        self.assertIsInstance(record, dict)
        self.assertTrue(callable(record.get("handler")))

    def test_open_url_registered_with_handler(self):
        record = tools._tools.get("open_url")
        self.assertIsInstance(record, dict)
        self.assertTrue(callable(record.get("handler")))

    def test_default_route_falls_through_to_sight(self):
        with mock.patch.object(
            click_anywhere_mod, "_extension_available",
            return_value=(False, "no add-on")
        ), mock.patch.object(
            click_anywhere_mod, "_cdp_available",
            return_value=(False, "no port")
        ), mock.patch.object(
            click_anywhere_mod, "_sight_available",
            return_value=(True, "")
        ):
            route, death = click_anywhere_mod.resolve_default_route(
                browser="chrome")
        self.assertEqual(route, "sight")
        self.assertIsNone(death)

    def test_default_route_pauses_when_nothing_is_live(self):
        with mock.patch.object(
            click_anywhere_mod, "_extension_available",
            return_value=(False, "no add-on")
        ), mock.patch.object(
            click_anywhere_mod, "_cdp_available",
            return_value=(False, "no port")
        ), mock.patch.object(
            click_anywhere_mod, "_sight_available",
            return_value=(False, "no capture")
        ):
            route, death = click_anywhere_mod.resolve_default_route(
                browser="chrome")
        self.assertIsNone(route)
        self.assertIsNotNone(death)


class FakePage:
    def __init__(self):
        self.calls = []

    def get_by_role(self, role, name=None):
        self.calls.append(("role", role, name))
        return ("role-locator", role, name)

    def get_by_label(self, target):
        self.calls.append(("label", target))
        return ("label-locator", target)

    def get_by_placeholder(self, target):
        self.calls.append(("placeholder", target))
        return ("placeholder-locator", target)

    def locator(self, target):
        self.calls.append(("selector", target))
        return ("css-locator", target)

    def get_by_text(self, target):
        self.calls.append(("text", target))
        return ("text-locator", target)


class ClickByCssTests(unittest.TestCase):
    def test_css_alias_uses_css_locator(self):
        page = FakePage()
        found = browser_elements_mod._base_locator(
            page, "css", "a.download")
        self.assertEqual(found, ("css-locator", "a.download"))

    def test_selector_still_uses_css_locator(self):
        page = FakePage()
        found = browser_elements_mod._base_locator(
            page, "selector", "a.download")
        self.assertEqual(found, ("css-locator", "a.download"))

    def test_text_still_uses_text_locator(self):
        page = FakePage()
        found = browser_elements_mod._base_locator(
            page, "text", "Download")
        self.assertEqual(found, ("text-locator", "Download"))


class ClickGuidanceTests(unittest.TestCase):
    def test_open_url_reminder_names_visible_click_path(self):
        self.assertIn("click_anywhere", getattr(command_url_mod, "_OPEN_URL_REMINDER", ""))
        self.assertIn("observe", getattr(command_url_mod, "_OPEN_URL_REMINDER", ""))
        self.assertNotIn("I use browser_control instead", getattr(command_url_mod, "_OPEN_URL_REMINDER", ""))

    def test_no_session_boundary_names_visible_click_path(self):
        self.assertIn("click_anywhere", browser_session_mod._OPEN_URL_BOUNDARY)
        text = browser_session_mod._guided_no_session("attach refused")
        self.assertIn("click_anywhere", text)
        self.assertIn("Connect my browser", text)

    def test_open_url_description_names_visible_click_path(self):
        record = tools._tools.get("open_url")
        description = str(record.get("description") or "")
        self.assertIn("click_anywhere", description)
        self.assertNotIn("starts VYUK's own controllable browser", description)

    def test_open_url_result_carries_visible_click_path(self):
        from core.config import config as app_config

        injection.clear_taint(force=True)
        tools_mod.set_session_provenance("user")
        app_config.session_provenance_lock = False
        confirm_gate.clear_handler()
        confirm_gate.register_handler(lambda n, s: True)
        try:
            with mock.patch(
                "core.funnel.tools_handlers._browser_controller",
                return_value=None
            ), mock.patch(
                "core.funnel.tools_handlers_command_url._browser_controller",
                return_value=None
            ), mock.patch(
                "webbrowser.open", return_value=True
            ):
                out = tools.execute(
                    "open_url", {"url": "https://example.com"})
        finally:
            confirm_gate.clear_handler()
            injection.clear_taint(force=True)
        body = out.get("result") or out.get("message") or ""
        self.assertEqual(out.get("status"), "success", str(out))
        self.assertIn("click_anywhere", str(body))




_EXT_HARNESS = r"""'use strict';
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const extDir = process.argv[2];
const failures = [];
function check(name, cond, extra) {
  if (cond) {
    console.log('PASS ' + name);
  } else {
    failures.push(name + (extra ? ' :: ' + extra : ''));
    console.log('FAIL ' + name + (extra ? ' :: ' + extra : ''));
  }
}

class El {
  constructor(tag, attrs, text) {
    this.tagName = tag.toUpperCase();
    this.nodeType = 1;
    this.attrs = attrs || {};
    this._text = text || '';
    this.children = [];
    this.parentElement = null;
    this.isContentEditable = false;
    this.disabled = false;
    this.clicked = false;
    this.events = [];
    this.offsetParent = this;
  }
  get innerText() { return this._text; }
  getAttribute(name) {
    const v = this.attrs[name];
    return v === undefined ? null : v;
  }
  hasAttribute(name) { return this.attrs[name] !== undefined; }
  get href() { return this.attrs.href || ''; }
  getBoundingClientRect() {
    return { left: 10, top: 10, width: 100, height: 20 };
  }
  contains(other) {
    let n = other;
    while (n) {
      if (n === this) return true;
      n = n.parentElement;
    }
    return false;
  }
  scrollIntoView() {}
  dispatchEvent(ev) { this.events.push(ev.type || 'event'); }
  click() { this.clicked = true; }
  focus() {}
}

function linkEl(parent, attrs, text) {
  const el = new El('a', attrs, text);
  el.parentElement = parent;
  parent.children.push(el);
  return el;
}

function divEl(parent, attrs) {
  const el = new El('div', attrs || {}, '');
  el.parentElement = parent;
  parent.children.push(el);
  return el;
}

function allElements(root) {
  const out = [];
  (function walk(n) {
    out.push(n);
    for (const c of n.children) walk(c);
  })(root);
  return out;
}

const CANDIDATE_TAGS = new Set(['A', 'BUTTON', 'INPUT', 'TEXTAREA', 'SELECT', 'SUMMARY', 'DETAILS']);

function makeWindow(root, url) {
  const docEl = root;
  const bodyEl = root.children[0];
  const doc = {
    documentElement: docEl,
    body: bodyEl,
    title: 'Python.org',
    activeElement: null,
    querySelectorAll(sel) {
      return allElements(root).filter((el) => {
        if (CANDIDATE_TAGS.has(el.tagName)) return true;
        if (el.getAttribute('role')) return true;
        if (el.getAttribute('onclick')) return true;
        return false;
      });
    },
    querySelector(sel) { return resolveSelector(root, sel); },
    elementFromPoint() { return null; },
    createTreeWalker() { return { nextNode() { return null; } }; },
    createRange() {
      return {
        selectNodeContents() {},
        getClientRects() { return []; },
        detach() {},
      };
    },
  };
  const win = {
    location: { href: url, origin: new URL(url).origin },
    document: doc,
    frames: [],
    devicePixelRatio: 1,
    innerWidth: 1280,
    innerHeight: 800,
    getComputedStyle() {
      return { display: 'block', visibility: 'visible', position: 'static', transform: '' };
    },
  };
  docEl.offsetParent = null;
  return { win, doc };
}

function resolveSelector(root, sel) {
  const parts = sel.split(' > ');
  let current = null;
  for (let i = 0; i < parts.length; i++) {
    const seg = parts[i].trim();
    if (seg.startsWith('#')) {
      const want = seg.slice(1);
      const found = allElements(root).find((el) => el.getAttribute('id') === want);
      if (!found) return null;
      current = found;
      continue;
    }
    const m = /^([a-z0-9]+)(?::nth-of-type\((\d+)\))?$/.exec(seg);
    if (!m) return null;
    const tag = m[1].toUpperCase();
    const nth = m[2] ? parseInt(m[2], 10) : 1;
    if (i === 0) {
      if (root.tagName !== tag) return null;
      current = root;
      continue;
    }
    const same = current.children.filter((c) => c.tagName === tag);
    if (same.length < nth) return null;
    current = same[nth - 1];
  }
  return current;
}

function buildDeepPage() {
  const html = new El('html', {}, '');
  const body = new El('body', {}, '');
  body.parentElement = html;
  html.children.push(body);
  let parent = body;
  for (let i = 0; i < 10; i++) {
    parent = divEl(parent, {});
  }
  const deep = linkEl(parent, { href: 'https://www.python.org/ftp/python/3.14.0/python-3.14.0-amd64.exe' }, 'Download Python 3.14.0');
  const main = divEl(body, { id: 'main' });
  const anchored = linkEl(main, { href: 'https://example.com/setup.exe' }, 'Download setup');
  return { html, body, deep, main, anchored };
}

function fakeEvent(name) {
  return class {
    constructor(type, opts) { this.type = type; this.opts = opts || {}; }
  };
}

const observeSrc = fs.readFileSync(path.join(extDir, 'observe.js'), 'utf8');
const actSrc = fs.readFileSync(path.join(extDir, 'act.js'), 'utf8');
const backgroundSrc = fs.readFileSync(path.join(extDir, 'background.js'), 'utf8');

// --- item 9: deep-DOM CSS path ---
(function () {
  const page = buildDeepPage();
  const { win, doc } = makeWindow(page.html, 'https://www.python.org/downloads/');
  const sandbox = {
    window: win, document: doc, console,
    crypto: { getRandomValues(arr) { for (let i = 0; i < arr.length; i++) arr[i] = i; return arr; } },
    NodeFilter: { SHOW_TEXT: 4 },
  };
  vm.createContext(sandbox);
  const record = vm.runInContext(observeSrc, sandbox);
  const frames = record.frames || [];
  const top = frames[0] || {};
  const deepRec = (top.elements || []).find((e) => e.name === 'Download Python 3.14.0');
  check('observe finds deep link', !!deepRec, JSON.stringify((top.elements || []).map((e) => e.name)));
  if (deepRec) {
    check('deep selector is not truncated', deepRec.selector_truncated === false, 'selector=' + deepRec.selector);
    const resolved = resolveSelector(page.html, deepRec.selector);
    check('deep selector re-resolves to the link', resolved === page.deep, 'selector=' + deepRec.selector);
  }
  const anchoredRec = (top.elements || []).find((e) => e.name === 'Download setup');
  check('observe finds id-anchored link', !!anchoredRec);
  if (anchoredRec) {
    check('id-anchored selector starts with #main', anchoredRec.selector.indexOf('#main') === 0, 'selector=' + anchoredRec.selector);
    check('id-anchored selector is not truncated', anchoredRec.selector_truncated === false);
    const resolved = resolveSelector(page.html, anchoredRec.selector);
    check('id-anchored selector re-resolves', resolved === page.anchored, 'selector=' + anchoredRec.selector);
  }
})();

// --- item 9 + 12a: act.js deep ref-click and download flag ---
(function () {
  const page = buildDeepPage();
  const { win, doc } = makeWindow(page.html, 'https://www.python.org/downloads/');
  const deepSel = 'html > body > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > a:nth-of-type(1)';
  check('harness deep selector resolves', resolveSelector(page.html, deepSel) === page.deep, deepSel);
  win.__vyukRefs = {
    'el-0-3': { selector: deepSel, selector_truncated: false, name: 'Download Python 3.14.0', role: 'link' },
    'el-0-4': { selector: 'html > body > div:nth-of-type(1)', selector_truncated: true, name: 'Something deep', role: 'link' },
  };
  win.__vyukAct = { action: 'click', ref: 'el-0-3', denied_origins: [] };
  const sandbox = {
    window: win, document: doc, console, URL,
    PointerEvent: fakeEvent('PointerEvent'),
    KeyboardEvent: fakeEvent('KeyboardEvent'),
    Event: fakeEvent('Event'),
  };
  vm.createContext(sandbox);
  const result = vm.runInContext(actSrc, sandbox);
  check('deep ref-click lands', result && result.ok === true && result.status === 'clicked', JSON.stringify(result));
  check('download link click carries download flag', result && result.download === true, JSON.stringify(result));
  check('deep link actually clicked', page.deep.clicked === true);
  win.__vyukAct = { action: 'click', ref: 'el-0-4', denied_origins: [] };
  const refused = vm.runInContext(actSrc, sandbox);
  check('truncated ref still refuses', refused && refused.ok === false, JSON.stringify(refused));
})();

// --- item 10: background.js dispatchAct fans out to frames ---
(async function () {
  const topPage = buildDeepPage();
  const childPage = buildDeepPage();
  const topCtx = makeWindow(topPage.html, 'https://example.com/page');
  const childCtx = makeWindow(childPage.html, 'https://example.com/frame');
  topCtx.win.__vyukRefs = {};
  childCtx.win.__vyukRefs = {
    'el-0-9': { selector: 'html > body > a:nth-of-type(1)', selector_truncated: false, name: 'Framed link', role: 'link' },
  };
  const framedLink = linkEl(childCtx.win.document.body, { href: 'https://example.com/inner' }, 'Framed link');
  childCtx.win.__vyukRefs['el-0-9'] = { selector: 'html > body > a:nth-of-type(1)', selector_truncated: false, name: 'Framed link', role: 'link' };
  const calls = [];
  const posted = [];
  let hostListener = null;
  let runtimeListener = null;
  const port = {
    postMessage(msg) { posted.push(msg); },
    onMessage: { addListener(fn) { hostListener = fn; } },
    onDisconnect: { addListener() {} },
  };
  const chrome = {
    runtime: {
      connectNative() { return port; },
      onMessage: { addListener(fn) { runtimeListener = fn; } },
      onStartup: { addListener() {} },
    },
    tabs: {
      query: async () => [{ id: 7, url: 'https://example.com/page' }],
      get: async (id) => ({ id, url: 'https://example.com/page' }),
      update: async () => ({}),
    },
    permissions: {
      contains: async () => true,
      request: async () => true,
    },
    scripting: {
      executeScript: async (opts) => {
        calls.push(opts);
        const all = [topCtx, childCtx];
        const frames = opts.target && opts.target.allFrames ? all
          : (opts.target && opts.target.frameIds
            ? opts.target.frameIds.map((id) => all[id]) : [topCtx]);
        const out = [];
        for (let i = 0; i < frames.length; i++) {
          const ctx = frames[i];
          if (opts.func) {
            ctx.win.__vyukAct = (opts.args || [])[0];
            out.push({ result: undefined,
              frameId: all.indexOf(ctx) });
          }
          if (opts.files) {
            const sb = {
              window: ctx.win, document: ctx.doc, console, URL,
              PointerEvent: fakeEvent('PointerEvent'),
              KeyboardEvent: fakeEvent('KeyboardEvent'),
              Event: fakeEvent('Event'),
            };
            vm.createContext(sb);
            const res = vm.runInContext(actSrc, sb);
            out.push({ result: res, frameId: all.indexOf(ctx) });
          }
        }
        return out;
      },
    },
    alarms: {
      create() {}, clear(_n, cb) { if (cb) cb(true); },
      onAlarm: { addListener() {} },
    },
  };
  const sandbox = { chrome, console, URL };
  vm.createContext(sandbox);
  vm.runInContext(backgroundSrc, sandbox);
  if (runtimeListener) {
    runtimeListener({ v: 1, kind: 'goal-start' }, {}, () => {});
    await new Promise((r) => setTimeout(r, 10));
  }
  if (!hostListener) {
    check('background registers host listener', false);
  } else {
    check('background registers host listener', true);
    hostListener({ v: 1, kind: 'act', command_id: 'c1', action: 'click', ref: 'el-0-9', by: 'ref', denied_origins: [] });
    await new Promise((r) => setTimeout(r, 50));
    const actCalls = calls.filter((c) => c.files);
    check('ref click probes frames then acts in one frame',
      actCalls.length === 3 &&
      !actCalls[0].target.allFrames &&
      actCalls[1].target.allFrames === true &&
      JSON.stringify(actCalls[2].target.frameIds) === '[1]',
      JSON.stringify(actCalls.map((c) => c.target)));
    const results = posted.filter((m) => m.kind === 'act-result' && m.command_id === 'c1');
    check('iframe ref-click returns ok', results.length === 1 && results[0].result && results[0].result.ok === true, JSON.stringify(results));
    check('iframe link actually clicked', framedLink.clicked === true);
    posted.length = 0;
    calls.length = 0;
    hostListener({ v: 1, kind: 'act', command_id: 'c2', action: 'press', key: 'Tab', denied_origins: [] });
    await new Promise((r) => setTimeout(r, 50));
    const pressCalls = calls.filter((c) => c.files);
    check('press stays top-frame only', pressCalls.length === 1 && !pressCalls[0].target.allFrames, JSON.stringify(pressCalls.map((c) => c.target)));
    posted.length = 0;
    calls.length = 0;
    hostListener({ v: 1, kind: 'act', command_id: 'c3', action: 'click', by: 'point', point: { x: 100, y: 100, frame: 'viewport' }, denied_origins: [] });
    await new Promise((r) => setTimeout(r, 50));
    const pointCalls = calls.filter((c) => c.files);
    check('point click stays top-frame only', pointCalls.length === 1 && !pointCalls[0].target.allFrames, JSON.stringify(pointCalls.map((c) => c.target)));
  }
})().then(() => {
  if (failures.length) {
    console.log('HARNESS FAILURES: ' + failures.length);
    process.exit(1);
  }
  console.log('HARNESS OK');
}).catch((err) => {
  console.log('HARNESS ERROR ' + (err && err.stack ? err.stack : err));
  process.exit(2);
});
"""


class FakeDownloadExtension:
    def __init__(self, reads, downloads_dir):
        self.sent = []
        self.reads = list(reads or [])
        self.downloads_dir = downloads_dir

    def __call__(self, command):
        self.sent.append(dict(command))
        action = command.get("action")
        if action == "read":
            text = self.reads.pop(0) if self.reads else "page"
            return {"ok": True, "status": "read", "report": text}
        if action == "scroll":
            return {"ok": True, "status": "scrolled",
                    "report": "Scrolled to it."}
        if action == "click":
            name = str(command.get("name") or "")
            if "download" in name.lower():
                target = self.downloads_dir / "python-3.14.0-amd64.exe"
                target.write_bytes(b"fake-installer")
                return {"ok": True, "status": "clicked",
                        "report": "Clicked 'Download Python 3.14.0'.",
                        "download": True}
            return {"ok": True, "status": "clicked",
                    "report": "Clicked 'Save'."}
        return {"ok": False, "error": "unknown act"}


class DownloadDetectTests(unittest.TestCase):
    def test_download_word_detected(self):
        self.assertTrue(
            click_anywhere_mod._click_is_download(
                "Download Python 3.14.0", "", ""))
        self.assertTrue(
            click_anywhere_mod._click_is_download(
                "", "click here to download", ""))

    def test_file_extension_detected(self):
        self.assertTrue(
            click_anywhere_mod._click_is_download(
                "python-3.14.0-amd64.exe", "", ""))
        self.assertTrue(
            click_anywhere_mod._click_is_download(
                "", "", "a[href$='.msi']"))

    def test_plain_controls_not_downloads(self):
        self.assertFalse(
            click_anywhere_mod._click_is_download("Save", "", ""))
        self.assertFalse(
            click_anywhere_mod._click_is_download("Next", "", ""))

    def test_downloads_snapshot_and_new_files(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="bug12_dl_"))
        try:
            before = click_anywhere_mod._downloads_snapshot(tmp)
            self.assertEqual(before, {})
            (tmp / "old.zip").write_bytes(b"x")
            before = click_anywhere_mod._downloads_snapshot(tmp)
            (tmp / "new.exe").write_bytes(b"y")
            after = click_anywhere_mod._downloads_snapshot(tmp)
            self.assertEqual(
                click_anywhere_mod._downloads_new_files(before, after),
                ["new.exe"])
            self.assertEqual(
                click_anywhere_mod._downloads_new_files(before, before),
                [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class DownloadVerifyTests(unittest.TestCase):
    def test_extension_download_click_fires_once_and_tracks_file(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="bug12_dl_"))
        try:
            fake = FakeDownloadExtension(["same", "same"], tmp)
            with mock.patch.object(
                    click_anywhere_mod, "_extension_send", fake):
                result = click_anywhere_mod._extension_click_with_verify(
                    {"action": "click", "by": "dom",
                     "name": "Download Python 3.14.0", "role": "",
                     "text": "Download Python 3.14.0"},
                    None, action="click",
                    target="Download Python 3.14.0", by="dom",
                    download=True, downloads_dir=tmp)
            clicks = [c for c in fake.sent if c.get("action") == "click"]
            self.assertEqual(len(clicks), 1)
            self.assertTrue(result["ok"])
            self.assertTrue(result.get("download"))
            self.assertEqual(result.get("downloaded_file"),
                             "python-3.14.0-amd64.exe")
            self.assertEqual(result.get("effect_seen"), True)
            self.assertNotIn("two tries", result["report"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_extension_heuristic_download_never_retries(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="bug12_dl_"))
        try:
            fake = FakeDownloadExtension(["same", "same"], tmp)
            with mock.patch.object(
                    click_anywhere_mod, "_extension_send", fake), \
                    mock.patch.object(
                        click_anywhere_mod, "_downloads_wait_for_new",
                        return_value=[]):
                result = click_anywhere_mod._extension_click_with_verify(
                    {"action": "click", "by": "dom",
                     "name": "Download Python 3.14.0", "role": "",
                     "text": "Download Python 3.14.0"},
                    None, action="click",
                    target="Download Python 3.14.0", by="dom",
                    download=True, downloads_dir=tmp)
            clicks = [c for c in fake.sent if c.get("action") == "click"]
            self.assertEqual(len(clicks), 1)
            self.assertTrue(result.get("download"))
            self.assertEqual(result.get("effect_seen"), None)
            self.assertIn("Downloads folder", result["report"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_extension_non_download_still_retries_once(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="bug12_dl_"))
        try:
            fake = FakeDownloadExtension(["same", "same", "same"], tmp)
            with mock.patch.object(
                    click_anywhere_mod, "_extension_send", fake):
                result = click_anywhere_mod._extension_click_with_verify(
                    {"action": "click", "by": "dom", "name": "Save",
                     "role": "", "text": "Save"},
                    None, action="click", target="Save", by="dom",
                    downloads_dir=tmp)
            clicks = [c for c in fake.sent if c.get("action") == "click"]
            self.assertEqual(len(clicks), 2)
            self.assertIn("unchanged after two tries", result["report"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_extension_act_result_preserves_download_flag(self):
        result = click_anywhere_mod._extension_act_result(
            {"ok": True, "status": "clicked",
             "report": "Clicked 'x'.", "download": True},
            action="click", target="x", by="dom")
        self.assertTrue(result["ok"])
        self.assertTrue(result.get("download"))
        plain = click_anywhere_mod._extension_act_result(
            {"ok": True, "status": "clicked", "report": "Clicked 'x'."},
            action="click", target="x", by="dom")
        self.assertNotIn("download", plain)

    def test_cdp_download_click_fires_once(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="bug12_dl_"))
        try:
            clicks = []
            reads = ["same", "same"]

            def _click(target, by="text", confirm=False):
                clicks.append((target, by, confirm))
                return ("Clicked 'Download Python 3.14.0'. "
                        "The page looks unchanged.")

            def _read(kind, query=None):
                return reads.pop(0) if reads else "page"

            with mock.patch("core.browser_dispatch.browser_click",
                            side_effect=_click), \
                    mock.patch("core.browser_dispatch.browser_read",
                               side_effect=_read), \
                    mock.patch.object(
                        click_anywhere_mod, "_downloads_wait_for_new",
                        return_value=[]):
                result = click_anywhere_mod._cdp_click_with_verify(
                    "Download Python 3.14.0", "text", action="click",
                    target="Download Python 3.14.0", by="dom",
                    download=True, downloads_dir=tmp)
            self.assertEqual(len(clicks), 1)
            self.assertTrue(result["ok"])
            self.assertTrue(result.get("download"))
            self.assertNotIn("two tries", result["report"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_visible_download_click_fires_once(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="bug12_dl_"))
        try:
            with mock.patch.object(
                    click_anywhere_mod, "visible_click",
                    return_value=(True, {"point": (100, 100)})) as vc, \
                    mock.patch.object(
                        click_anywhere_mod, "_foreground_title",
                        side_effect=["Notepad", "Notepad"]), \
                    mock.patch.object(
                        click_anywhere_mod, "_downloads_wait_for_new",
                        return_value=[]):
                result = click_anywhere_mod._visible_click_with_verify(
                    100, 100, route="desktop",
                    target="Download Python 3.14.0",
                    download=True, downloads_dir=tmp)
            self.assertEqual(vc.call_count, 1)
            self.assertTrue(result["ok"])
            self.assertTrue(result.get("download"))
            self.assertNotIn("two tries", result["report"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ExtensionJsTests(unittest.TestCase):
    def test_extension_harness(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")
        ext_dir = pathlib.Path(__file__).resolve().parent.parent \
            / "browser_extension"
        with tempfile.TemporaryDirectory(prefix="bug9_10_js_") as td:
            harness = pathlib.Path(td) / "harness.js"
            harness.write_text(_EXT_HARNESS)
            proc = subprocess.run(
                [node, str(harness), str(ext_dir)],
                capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("HARNESS OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
