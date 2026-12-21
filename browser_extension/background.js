// VYUK Browser Bridge — service worker (click-anywhere Batch 1, Plan 9 §1.2).
//
// Own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).
//
// MV3 reconnect + the wake (M-7): a service worker terminates after
// ~30 s idle; setTimeout/setInterval die with it and are NEVER used
// for anything that must outlive 30 s. The wake is chrome.alarms
// (1-minute period), created at goal start and cleared at goal end
// (never 24/7). On each firing the worker checks the native port and
// reconnects via connectNative if dead, re-handshakes, and
// re-establishes state from VYUK's main process (state lives there;
// the host is stateless; this worker holds only a cache rebuilt on
// handshake).
//
// The channel token NEVER leaves the host: this worker does not call
// the localhost channel directly. It asks the host over native
// messaging ({kind: "goal-status"}), and the host GETs /goal and
// applies the orphaned-alarm clearer (N-19, R-7).
//
// Reconnect latency: after a confirm resolves, VYUK tolerates up to
// one alarm period (60 s), then retries the command once; still dead
// -> the goal pauses with "extension link lost".
//
// Orphaned alarm (N-19, R-7): on each firing the worker asks the host
// for the goal status; when there is no live goal, or a paused goal
// paused > 30 min, it clears its own alarm (chrome.alarms.clear) and
// disconnects. The goal record stays paused — expiry clears the
// alarm, never the goal.

'use strict';

const HOST_NAME = 'com.vyuk.browser_host';
const ALARM_NAME = 'vyuk-browser-wake';
const ALARM_PERIOD_MINUTES = 1;
const GOAL_ACTIVE_KEY = 'vyukGoalActive';
const HOST_FAILURES_KEY = 'vyukHostFailures';
const MAX_HOST_FAILURES = 5;

let port = null;
let cache = null;
let goalActive = false;
let goalEpoch = 0;
let helloWaiters = [];
let lastHostError = '';
let hostFailures = null;

function sessionSet(obj) {
  try {
    if (chrome.storage && chrome.storage.session) {
      const written = chrome.storage.session.set(
        obj, () => { void chrome.runtime.lastError; });
      if (written && written.catch) {
        written.catch(() => {});
      }
    }
  } catch (err) {
  }
}

function sessionGet(key, done) {
  try {
    if (!chrome.storage || !chrome.storage.session) {
      done(null);
      return;
    }
    const read = chrome.storage.session.get(key, (items) => {
      done(!chrome.runtime.lastError && items ? items[key] : null);
    });
    if (read && read.catch) {
      read.catch(() => { done(null); });
    }
  } catch (err) {
    done(null);
  }
}

function safePost(p, message) {
  if (!p) {
    return false;
  }
  try {
    p.postMessage(message);
    return true;
  } catch (err) {
    return false;
  }
}

function setGoalActive(active) {
  goalActive = !!active;
  goalEpoch += 1;
  try {
    if (chrome.storage && chrome.storage.session) {
      const written = chrome.storage.session.set(
        { [GOAL_ACTIVE_KEY]: goalActive },
        () => { void chrome.runtime.lastError; });
      if (written && written.catch) {
        written.catch(() => {});
      }
    }
  } catch (err) {
  }
}

function restoreGoalActive(done) {
  if (goalActive) {
    done(true);
    return;
  }
  const epoch = goalEpoch;
  try {
    if (!chrome.storage || !chrome.storage.session) {
      done(false);
      return;
    }
    const read = chrome.storage.session.get(GOAL_ACTIVE_KEY, (items) => {
      if (epoch === goalEpoch && !chrome.runtime.lastError
          && items && items[GOAL_ACTIVE_KEY] === true) {
        goalActive = true;
      }
      done(goalActive);
    });
    if (read && read.catch) {
      read.catch(() => { done(goalActive); });
    }
  } catch (err) {
    done(goalActive);
  }
}

// Tier 5 C-M16: goal-start replies ok:true only after the hello
// handshake has round-tripped (the host answered with its id).
// A caller that waits on the reply gets a real "VYUK is there",
// not a "the worker exists". There is deliberately NO timer
// here: this worker never uses setTimeout/setInterval (they die
// with the service worker — pinned by
// test_click_anywhere.TestExtensionFiles). The wait resolves
// when the hello lands; the POPUP bounds the wait (10 s) and
// shows the failure. A hello that never comes leaves a waiter
// that dies with the worker.
function waitForHello() {
  if (cache && cache.hostId) {
    return Promise.resolve({ ok: true });
  }
  return new Promise((resolve) => {
    helloWaiters.push(resolve);
  });
}

function flushHelloWaiters(result) {
  const waiters = helloWaiters;
  helloWaiters = [];
  waiters.forEach((resolve) => {
    try { resolve(result); } catch (err) { /* gone */ }
  });
}

function log(...args) {
  console.log('[vyuk-bridge]', ...args);
}

function connectNative() {
  if (port) {
    return port;
  }
  let created = null;
  try {
    created = chrome.runtime.connectNative(HOST_NAME);
  } catch (err) {
    log('connectNative failed:', err && err.message ? err.message : err);
    lastHostError = err && err.message ? err.message : String(err);
    noteHostFailure();
    return null;
  }
  port = created;
  created.onMessage.addListener(onHostMessage);
  created.onDisconnect.addListener(() => {
    const reason = chrome.runtime.lastError
      ? chrome.runtime.lastError.message : '';
    log('native port disconnected:', reason || '(no error)');
    if (port !== created) {
      return;
    }
    port = null;
    const hadHello = !!(cache && cache.hostId);
    cache = null;
    if (!hadHello) {
      lastHostError = reason
        || 'the browser host exited before answering - is VYUK running?';
      flushHelloWaiters({ ok: false, error: lastHostError });
      noteHostFailure();
    }
  });
  safePost(created, { v: 1, kind: 'hello' });
  return created;
}

function noteHostFailure() {
  if (!goalActive) {
    return;
  }
  const bump = () => {
    hostFailures += 1;
    sessionSet({ [HOST_FAILURES_KEY]: hostFailures });
    if (hostFailures >= MAX_HOST_FAILURES) {
      clearWake('browser host unreachable after '
        + hostFailures + ' attempts');
    }
  };
  if (hostFailures === null) {
    sessionGet(HOST_FAILURES_KEY, (value) => {
      hostFailures = Number.isInteger(value)
        ? Math.min(Math.max(value, 0), MAX_HOST_FAILURES) : 0;
      bump();
    });
  } else {
    bump();
  }
}

function resetHostFailures() {
  hostFailures = 0;
  sessionSet({ [HOST_FAILURES_KEY]: 0 });
}

function ensurePort() {
  if (port) {
    return port;
  }
  return connectNative();
}

function onHostMessage(message) {
  if (!message || message.v !== 1) {
    return;
  }
  if (message.kind === 'hello') {
    if (typeof message.host_id !== 'string' || !message.host_id) {
      lastHostError = 'the browser host answered without an id';
      flushHelloWaiters({ ok: false, error: lastHostError });
      return;
    }
    cache = { hostId: message.host_id, dpiAwareness: message.dpi_awareness };
    log('handshake ok, dpi:', cache.dpiAwareness);
    lastHostError = '';
    resetHostFailures();
    flushHelloWaiters({ ok: true });
    return;
  }
  // Tier 5 C-H9: goal-start/goal-end arrive over the native
  // port from the host (Python queues them when a browser goal
  // begins/ends) — the old onHostMessage ignored them, so the
  // wake alarm was only ever created by the popup path and a
  // goal started from VYUK never armed the worker.
  if (message.kind === 'goal-start') {
    setGoalActive(true);
    createWake();
    return;
  }
  if (message.kind === 'goal-end') {
    clearWake('goal ended (host)');
    return;
  }
  if (message.kind === 'goal-status') {
    cache = cache || {};
    const goal = message.goal && typeof message.goal === 'object'
      ? message.goal : null;
    cache.goal = goal;
    cache.latestPassId = typeof message.latest_pass_id === 'string'
      ? message.latest_pass_id : null;
    if (message.alarm === 'clear' || !goal) {
      clearWake('no live goal (or paused > 30 min) — alarm cleared');
    } else if (message.alarm === 'keep') {
      setGoalActive(true);
      createWake();
    } else {
      log('goal-status with an unreadable alarm decision ignored');
    }
    return;
  }
  if (message.kind === 'rotation') {
    // The host rotated (VYUK restarted mid-goal): the goal pauses
    // and re-gates on resume. This worker does not re-dispatch.
    log('host rotated, pause-and-re-gate:', message.status);
    cache = cache || {};
    cache.rotated = message.status;
    if (message.status && message.status.rotated === false) {
      clearWake('host rotation failed — no live goal');
    }
    return;
  }
  if (message.kind === 'observation-ack') {
    cache = cache || {};
    cache.latestPassId = message.latest_pass_id || null;
    return;
  }
  if (message.kind === 'error') {
    log('host error:', message.error);
    return;
  }
  // Command kinds (observe, act, ...) arrive as native messages
  // from the host; dispatch them to the page via scripting
  // (see dispatch()).
  if (message.kind === 'observe' || message.kind === 'command' ||
      message.kind === 'act') {
    dispatch(message);
    return;
  }
  if (message.command_id) {
    actResultError(message.command_id,
      'the browser add-on does not know that command - nothing was done');
  } else {
    log('unknown host message kind:', message.kind);
  }
}

function postActResult(commandId, result) {
  if (!safePost(port, {
    v: 1,
    kind: 'act-result',
    command_id: commandId || null,
    result: result,
  })) {
    log('act result dropped: native port is gone');
  }
}

function actResultError(commandId, error, extra) {
  postActResult(commandId, Object.assign(
    { ok: false, error: error }, extra || {}));
}

async function activeTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  return tabs && tabs[0] ? tabs[0] : null;
}

function originOf(url) {
  try {
    const parsed = new URL(url || '');
    if (!/^https?:$/.test(parsed.protocol) || !parsed.hostname) {
      return parsed.origin;
    }
    const host = parsed.hostname.toLowerCase().replace(/\.+$/, '');
    return parsed.protocol + '//' + host
      + (parsed.port ? ':' + parsed.port : '');
  } catch (err) {
    return null;
  }
}

function permissionPattern(origin) {
  try {
    const parsed = new URL(origin || '');
    if (!/^https?:$/.test(parsed.protocol) || !parsed.hostname) {
      return null;
    }
    return parsed.protocol + '//'
      + parsed.hostname.toLowerCase().replace(/\.+$/, '') + '/*';
  } catch (err) {
    return null;
  }
}

function originDenied(origin, deniedOrigins) {
  let host = '';
  try {
    host = new URL(origin || '').hostname.toLowerCase()
      .replace(/\.+$/, '');
  } catch (err) {
    return false;
  }
  if (!host || !Array.isArray(deniedOrigins)) {
    return false;
  }
  return deniedOrigins.some((entry) => {
    const domain = String(entry || '').toLowerCase()
      .replace(/^https?:\/\//, '').replace(/^\*\./, '')
      .split('/')[0].split(':')[0].replace(/\.+$/, '');
    return !!domain && (host === domain
      || host.slice(-(domain.length + 1)) === '.' + domain);
  });
}

// Per-site permission gate (Phase 3, optional_host_permissions):
// a page act needs the origin granted — activeTab alone covers
// the tab in front of the user at invocation, not a background
// tab or a navigation. When the origin is not granted yet, ask
// the browser for it in context; a denial answers
// needs_permission, which VYUK surfaces as the plain-words
// per-site ask instead of acting. chrome://, extension pages
// and other non-http(s) tabs can never be granted — refuse.
async function ensureSitePermission(tab) {
  const origin = originOf(tab && tab.url);
  // Tier 5 C-L12: the protocol check used to call
  // new URL(tab.url) unguarded — a tab with no url (or a
  // non-string one) threw out of the gate instead of refusing.
  let protocol = '';
  try {
    protocol = new URL((tab && tab.url) || '').protocol;
  } catch (err) {
    protocol = '';
  }
  if (!origin || !/^https?:$/.test(protocol)) {
    return { ok: false, error: 'that page is not a web page VYUK can work on' };
  }
  const pattern = permissionPattern(origin);
  if (!pattern) {
    return { ok: false, error: 'that page is not a web page VYUK can work on' };
  }
  let has = false;
  try {
    has = await chrome.permissions.contains({ origins: [pattern] });
  } catch (err) {
    has = false;
  }
  if (has) {
    return { ok: true, origin: origin };
  }
  let granted = false;
  try {
    granted = await chrome.permissions.request({ origins: [pattern] });
  } catch (err) {
    granted = false;
  }
  if (!granted) {
    return { ok: false, error: 'site permission needed', needs_permission: origin };
  }
  return { ok: true, origin: origin };
}

async function dispatchAct(command) {
  const commandId = command.command_id || null;
  let tab = null;
  // Tier 5 C-M4: the target may be a string (request-permission
  // sends a host) — the tab then rides top-level as
  // command.tabId, which the old code never read.
  const target = command.target || {};
  const rawTabId = (target && typeof target === 'object'
    ? target.tabId : null);
  const targetTabId = rawTabId !== null && rawTabId !== undefined
    ? rawTabId : (command.tabId !== undefined ? command.tabId : null);
  if (targetTabId !== null && targetTabId !== undefined) {
    if (!Number.isInteger(targetTabId) || targetTabId <= 0) {
      actResultError(commandId,
        'the tab that was observed is no longer usable - nothing was done',
        { tab_closed: true });
      return;
    }
    try {
      tab = await chrome.tabs.get(targetTabId);
    } catch (err) {
      tab = null;
    }
    if (!tab) {
      actResultError(commandId,
        'the tab that was observed has closed - nothing was done',
        { tab_closed: true });
      return;
    }
  }
  if (!tab) {
    tab = await activeTab();
  }
  if (!tab || !tab.id) {
    actResultError(commandId, 'no browser tab to act on — open a page first');
    return;
  }
  const action = String(command.action || '').trim().toLowerCase();
  try {
    if (action === 'navigate') {
      const url = String(command.url || '').trim();
      if (!url) {
        actResultError(commandId, 'a navigate needs a URL to go to');
        return;
      }
      if (originDenied(originOf(url), command.denied_origins)) {
        actResultError(commandId,
          'that site is on your browser denylist - nothing was done');
        return;
      }
      const gate = await ensureSitePermission({ url: url });
      if (!gate.ok) {
        actResultError(commandId, gate.error,
          gate.needs_permission ? { needs_permission: gate.needs_permission } : {});
        return;
      }
      await chrome.tabs.update(tab.id, { url: url });
      postActResult(commandId,
        { ok: true, status: 'navigated',
          report: 'Opening ' + url + ' - it may still be loading.' });
      return;
    }
    if (action === 'request-permission') {
      const origin = originOf('https://' + String(command.target || ''));
      if (!origin) {
        actResultError(commandId, 'that site could not be read');
        return;
      }
      if (originDenied(origin, command.denied_origins)) {
        actResultError(commandId,
          'that site is on your browser denylist - nothing was done');
        return;
      }
      const pattern = permissionPattern(origin);
      let granted = false;
      try {
        granted = !!pattern && await chrome.permissions.request(
          { origins: [pattern] });
      } catch (err) {
        granted = false;
      }
      postActResult(commandId, granted
        ? { ok: true, status: 'read', origin: origin,
            report: 'Allowed on ' + origin + '.' }
        : { ok: false, error: 'site permission needed', needs_permission: origin });
      return;
    }
    // Page acts (click / type / read / press / scroll): the
    // permission gate runs first, then act.js resolves the
    // element in the page itself.
    if (originDenied(originOf(tab.url), command.denied_origins)) {
      actResultError(commandId,
        'that site is on your browser denylist - nothing was done');
      return;
    }
    if (command.expected_origin
        && originOf(tab.url) !== command.expected_origin) {
      actResultError(commandId,
        'the tab has moved to a different site since it was '
        + 'observed - nothing was done',
        { tab_changed: true });
      return;
    }
    const gate = await ensureSitePermission(tab);
    if (!gate.ok) {
      actResultError(commandId, gate.error,
        gate.needs_permission ? { needs_permission: gate.needs_permission } : {});
      return;
    }
    const isPoint = String(command.by || '').trim().toLowerCase() === 'point';
    const multiFrame = !isPoint && ((action === 'click' || action === 'type') ||
      (action === 'scroll' && (command.ref || command.selector || command.name)));
    async function runAct(target, descriptor) {
      async function originStillGated() {
        const current = await chrome.tabs.get(tab.id);
        return !!current && originOf(current.url) === gate.origin;
      }
      const changed = [{ frameId: 0, result: {
        ok: false,
        error: 'the page changed while acting - nothing was done',
      } }];
      if (!await originStillGated()) {
        return changed;
      }
      await chrome.scripting.executeScript({
        target: target,
        func: (desc) => {
          window.__vyukAct = desc;
        },
        args: [descriptor],
      });
      if (!await originStillGated()) {
        return changed;
      }
      const results = await chrome.scripting.executeScript({
        target: target,
        files: ['act.js'],
      });
      return (results || []).map((r) => ({
        frameId: r.frameId,
        result: r.result,
      })).filter((r) => r.result);
    }
    function isResolutionError(result) {
      const error = String((result && result.error) || '');
      return /no element|moved or changed|not visible|several elements|does not match|hidden element|nothing is under/.test(error);
    }
    let result = null;
    if (!multiFrame) {
      const framed = await runAct({ tabId: tab.id }, command);
      result = framed.length ? framed[0].result : null;
    } else {
      const probe = Object.assign({}, command, { probe: true });
      delete probe.text;
      const mainProbe = await runAct({ tabId: tab.id }, probe);
      const mainResult = mainProbe.length ? mainProbe[0].result : null;
      if (mainResult && mainResult.ok === true) {
        const framed = await runAct({ tabId: tab.id }, command);
        result = framed.length ? framed[0].result : null;
      } else if (mainResult && !isResolutionError(mainResult)) {
        result = mainResult;
      } else {
        const probed = await runAct(
          { tabId: tab.id, allFrames: true }, probe);
        const resolved = probed.filter(
          (r) => r.result && r.result.ok === true);
        if (resolved.length > 1) {
          actResultError(commandId,
            'that element matches in more than one frame — ' +
            'nothing was done; say which frame you mean');
          return;
        }
        if (resolved.length === 1) {
          const framed = await runAct(
            { tabId: tab.id, frameIds: [resolved[0].frameId] },
            command);
          result = framed.length ? framed[0].result : null;
        } else {
          result = mainResult;
        }
      }
    }
    if (!result || typeof result !== 'object') {
      actResultError(commandId, 'the page act answered oddly — nothing was done');
      return;
    }
    postActResult(commandId, result);
  } catch (err) {
    const message = err && err.message ? err.message : String(err);
    if (/cannot access|permission|host permission/i.test(message)) {
      let origin = null;
      try {
        const current = await chrome.tabs.get(tab.id);
        origin = originOf(current && current.url);
      } catch (ignored) {
        origin = null;
      }
      actResultError(commandId, 'site permission needed',
        origin ? { needs_permission: origin } : {});
      return;
    }
    if (/no tab with id/i.test(message)) {
      actResultError(commandId,
        'the tab that was observed has closed - nothing was done',
        { tab_closed: true });
      return;
    }
    actResultError(commandId, message);
  }
}

async function dispatch(command) {
  // Phase 3: act commands go to the page-act path; observe
  // commands keep the existing observation path below.
  if (command.kind === 'act') {
    await dispatchAct(command);
    return;
  }
  // Tier 5 C-H8: an observe without a tabId used to be refused
  // outright — but the Python side sends an observe with no
  // pinned tab on the first look, so the first look always
  // failed. Fall back to the active tab, and record its id in
  // the posted observation so the Python side can pin it.
  const target = command.target || {};
  const rawTabId = (target && typeof target === 'object'
    ? target.tabId : null);
  let tabId = rawTabId !== null && rawTabId !== undefined
    ? rawTabId
    : (command.tabId !== undefined ? command.tabId : null);
  if (tabId !== null && tabId !== undefined
      && (!Number.isInteger(tabId) || tabId <= 0)) {
    safePost(port, {
      v: 1,
      kind: 'observation',
      observation_pass_id: command.observation_pass_id || null,
      tab_closed: true,
      error: 'the tab that was observed is no longer usable - nothing was observed',
    });
    return;
  }
  if (!tabId) {
    const tab = await activeTab();
    tabId = tab && tab.id ? tab.id : null;
  }
  if (!tabId) {
    log('observe command with no tab and no active tab — refusing');
    safePost(port, {
      v: 1,
      kind: 'observation',
      observation_pass_id: command.observation_pass_id || null,
      error: 'no browser tab to observe - open a page first',
    });
    return;
  }
  try {
    await chrome.tabs.get(tabId);
  } catch (err) {
    safePost(port, {
      v: 1,
      kind: 'observation',
      observation_pass_id: command.observation_pass_id || null,
      tabId: tabId,
      tab_closed: true,
      error: 'the tab that was observed has closed - nothing was observed',
    });
    return;
  }
  // The pass id and the denylist ride in as page globals before the
  // observation runs, so one pass id covers every frame read and a
  // denied-origin frame is refused before any read of it. The
  // denylist comes from the host (which reads the store) in the
  // command; the worker never reads the file itself.
  const deniedOrigins = Array.isArray(command.denied_origins)
    ? command.denied_origins.filter(
      (entry) => typeof entry === 'string' && entry)
    : [];
  const passId = typeof command.observation_pass_id === 'string'
    && command.observation_pass_id
    ? command.observation_pass_id : null;
  try {
    await chrome.scripting.executeScript({
      target: { tabId: tabId, allFrames: true },
      func: (origins, pid) => {
        window.__vyukDeniedOrigins = origins;
        if (pid) {
          window.__vyukPassId = pid;
        }
      },
      args: [deniedOrigins, passId],
    });
    const results = await chrome.scripting.executeScript({
      target: { tabId: tabId, allFrames: true },
      files: ['observe.js'],
    });
    const observations = (results || [])
      .filter((r) => r && r.result)
      .sort((a, b) => (a.frameId || 0) - (b.frameId || 0))
      .map((r) => Object.assign({}, r.result, { frame_id: r.frameId }));
    safePost(port, {
      v: 1,
      kind: 'observation',
      observation_pass_id: command.observation_pass_id || null,
      tabId: tabId,
      observations,
    });
  } catch (err) {
    const message = err && err.message ? err.message : String(err);
    log('executeScript failed:', message);
    safePost(port, {
      v: 1,
      kind: 'observation',
      observation_pass_id: command.observation_pass_id || null,
      tabId: tabId,
      tab_closed: /no tab with id/i.test(message),
      error: message,
    });
  }
}

function createWake() {
  chrome.alarms.create(ALARM_NAME, { periodInMinutes: ALARM_PERIOD_MINUTES });
  log('wake alarm created (1 min, goal-scoped)');
}

function clearWake(reason) {
  chrome.alarms.clear(ALARM_NAME, (wasCleared) => {
    log('wake alarm cleared:', reason, 'wasCleared =', wasCleared);
  });
  setGoalActive(false);
  resetHostFailures();
  flushHelloWaiters({
    ok: false,
    error: lastHostError || 'the browser goal ended before VYUK answered',
  });
  if (port) {
    const dying = port;
    port = null;
    try { dying.disconnect(); } catch (err) { /* already dead */ }
  }
  cache = null;
}

// Goal lifecycle: VYUK's main process tells the worker (via the host)
// when a browser goal starts and ends.
chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message || message.v !== 1) {
    return false;
  }
  if (message.kind === 'goal-start') {
    setGoalActive(true);
    resetHostFailures();
    createWake();
    ensurePort();
    // Tier 5 C-M16: reply ok:true only after the hello
    // handshake has round-tripped — the host answered with its
    // id. Before this the reply went out immediately, so a
    // caller heard "connected" while the native port was still
    // dialling (or dead). The popup bounds the wait (10 s);
    // a hello that never lands leaves the reply unanswered
    // until the worker dies, and the popup shows the failure.
    waitForHello().then((result) => {
      sendResponse({
        v: 1,
        ok: !!(result && result.ok),
        error: result && result.ok ? undefined
          : ((result && result.error) || lastHostError
            || 'VYUK did not answer the handshake'),
      });
    });
    return true;
  }
  if (message.kind === 'goal-end') {
    clearWake('goal ended');
    sendResponse({ v: 1, ok: true });
    return true;
  }
  if (message.kind === 'status') {
    restoreGoalActive((active) => {
      sendResponse({
        v: 1,
        ok: true,
        connected: !!(active && port && cache && cache.hostId),
      });
    });
    return true;
  }
  return false;
});

// The wake: on each firing, check the port, reconnect if dead,
// re-handshake, and run the orphaned-alarm clearer via the host.
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== ALARM_NAME) {
    return;
  }
  restoreGoalActive((active) => {
    if (!active) {
      clearWake('alarm fired with no active goal');
      return;
    }
    createWake();
    const p = ensurePort();
    if (!p) {
      log('wake: native port still dead after reconnect attempt');
      return;
    }
    safePost(p, { v: 1, kind: 'goal-status' });
  });
});

// Reconnect on startup (e.g. after a browser restart mid-goal): the
// alarm is re-created only when a goal is live — the host's
// goal-status reply says so, and a dead goal clears the alarm.
function resumePersistedGoal() {
  restoreGoalActive((active) => {
    if (!active) {
      return;
    }
    createWake();
    const p = ensurePort();
    if (p) {
      safePost(p, { v: 1, kind: 'goal-status' });
    }
  });
}

chrome.runtime.onStartup.addListener(resumePersistedGoal);
resumePersistedGoal();
