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

let port = null;
let cache = null;
let goalActive = false;
let goalEpoch = 0;
let helloWaiters = [];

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
          && items && items[GOAL_ACTIVE_KEY]) {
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
    return Promise.resolve(true);
  }
  return new Promise((resolve) => {
    helloWaiters.push(resolve);
  });
}

function log(...args) {
  console.log('[vyuk-bridge]', ...args);
}

function connectNative() {
  if (port) {
    return port;
  }
  try {
    port = chrome.runtime.connectNative(HOST_NAME);
  } catch (err) {
    port = null;
    log('connectNative failed:', err && err.message ? err.message : err);
    return null;
  }
  port.onMessage.addListener(onHostMessage);
  port.onDisconnect.addListener(() => {
    log('native port disconnected:',
      chrome.runtime.lastError ? chrome.runtime.lastError.message : '(no error)');
    port = null;
    cache = null;
  });
  // Handshake: the host re-handshakes over the channel and returns
  // the live goal record; the cache is rebuilt from the response.
  port.postMessage({ v: 1, kind: 'hello' });
  return port;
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
    cache = { hostId: message.host_id, dpiAwareness: message.dpi_awareness };
    log('handshake ok, dpi:', cache.dpiAwareness);
    // Tier 5 C-M16: wake anyone waiting on the handshake.
    const waiters = helloWaiters;
    helloWaiters = [];
    waiters.forEach((resolve) => { try { resolve(true); } catch (err) { /* gone */ } });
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
    cache.goal = message.goal || null;
    cache.latestPassId = message.latest_pass_id || null;
    if (message.alarm === 'clear') {
      clearWake('no live goal (or paused > 30 min) — alarm cleared');
    } else if (message.goal) {
      setGoalActive(true);
      createWake();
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
  }
}

function postActResult(commandId, result) {
  const p = ensurePort();
  if (p) {
    p.postMessage({
      v: 1,
      kind: 'act-result',
      command_id: commandId || null,
      result: result,
    });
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
    return new URL(url || '').origin;
  } catch (err) {
    return null;
  }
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
  const pattern = origin + '/*';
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
  const targetTabId = (target && typeof target === 'object'
    ? target.tabId : null) || command.tabId || null;
  if (targetTabId) {
    try {
      tab = await chrome.tabs.get(targetTabId);
    } catch (err) {
      tab = null;
    }
    if (!tab) {
      actResultError(commandId,
        'the tab that was observed has closed — nothing was done');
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
      const gate = await ensureSitePermission({ url: url });
      if (!gate.ok) {
        actResultError(commandId, gate.error,
          gate.needs_permission ? { needs_permission: gate.needs_permission } : {});
        return;
      }
      await chrome.tabs.update(tab.id, { url: url });
      postActResult(commandId,
        { ok: true, status: 'navigated', report: 'Opened ' + url + '.' });
      return;
    }
    if (action === 'request-permission') {
      const origin = originOf('https://' + String(command.target || ''));
      if (!origin) {
        actResultError(commandId, 'that site could not be read');
        return;
      }
      let granted = false;
      try {
        granted = await chrome.permissions.request(
          { origins: [origin + '/*'] });
      } catch (err) {
        granted = false;
      }
      postActResult(commandId, granted
        ? { ok: true, status: 'read', report: 'Allowed on ' + origin + '.' }
        : { ok: false, error: 'site permission needed', needs_permission: origin });
      return;
    }
    // Page acts (click / type / read / press / scroll): the
    // permission gate runs first, then act.js resolves the
    // element in the page itself.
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
      await chrome.scripting.executeScript({
        target: target,
        func: (desc) => {
          window.__vyukAct = desc;
        },
        args: [descriptor],
      });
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
    actResultError(commandId,
      err && err.message ? err.message : String(err));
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
  let tabId = (target && typeof target === 'object' ? target.tabId : null)
    || command.tabId || null;
  if (!tabId) {
    const tab = await activeTab();
    tabId = tab && tab.id ? tab.id : null;
  }
  if (!tabId) {
    log('observe command with no tab and no active tab — refusing');
    const p0 = ensurePort();
    if (p0) {
      p0.postMessage({
        v: 1,
        kind: 'observation',
        observation_pass_id: command.observation_pass_id || null,
        error: 'no browser tab to observe — open a page first',
      });
    }
    return;
  }
  // The pass id and the denylist ride in as page globals before the
  // observation runs, so one pass id covers every frame read and a
  // denied-origin frame is refused before any read of it. The
  // denylist comes from the host (which reads the store) in the
  // command; the worker never reads the file itself.
  const deniedOrigins = command.denied_origins || [];
  const passId = command.observation_pass_id || null;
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
    const observations = (results || []).map((r) => r.result).filter(Boolean);
    const p = ensurePort();
    if (p) {
      p.postMessage({
        v: 1,
        kind: 'observation',
        observation_pass_id: command.observation_pass_id || null,
        tabId: tabId,
        observations,
      });
    }
  } catch (err) {
    log('executeScript failed:', err && err.message ? err.message : err);
    const p = ensurePort();
    if (p) {
      p.postMessage({
        v: 1,
        kind: 'observation',
        observation_pass_id: command.observation_pass_id || null,
        tabId: tabId,
        error: err && err.message ? err.message : String(err),
      });
    }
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
  if (port) {
    try { port.disconnect(); } catch (err) { /* already dead */ }
    port = null;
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
    createWake();
    ensurePort();
    // Tier 5 C-M16: reply ok:true only after the hello
    // handshake has round-tripped — the host answered with its
    // id. Before this the reply went out immediately, so a
    // caller heard "connected" while the native port was still
    // dialling (or dead). The popup bounds the wait (10 s);
    // a hello that never lands leaves the reply unanswered
    // until the worker dies, and the popup shows the failure.
    waitForHello().then((ok) => {
      sendResponse({
        v: 1,
        ok: ok,
      });
    });
    return true;
  }
  if (message.kind === 'goal-end') {
    clearWake('goal ended');
    sendResponse({ v: 1, ok: true });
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
    p.postMessage({ v: 1, kind: 'goal-status' });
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
      p.postMessage({ v: 1, kind: 'goal-status' });
    }
  });
}

chrome.runtime.onStartup.addListener(resumePersistedGoal);
resumePersistedGoal();
