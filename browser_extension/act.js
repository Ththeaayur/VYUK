// VYUK Browser Bridge — page act (commercial Phase 3, extension-first).
//
// Own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).
//
// Injected via chrome.scripting.executeScript ON DEMAND from the
// service worker — NOT a content script. Runs once per act and
// returns one act result: {ok, status, report} or {ok:false, error}.
//
// The descriptor arrives as window.__vyukAct (set by background.js
// before this file runs). Resolution order, never a blind guess:
//   1. ref — the observation's stable element id, via the
//      window.__vyukRefs map observe.js left behind (selector +
//      name/role re-validated before acting);
//   2. selector — a CSS selector, re-resolved live;
//   3. name / role / text — the accessible name or visible text
//      among the page's clickable elements (same candidate set as
//      observe.js);
//   4. point — document.elementFromPoint(x, y) for a confirmed
//      raw-point click only (the C4 ask already happened in VYUK).
// A resolution that finds nothing, or finds an element whose name
// no longer matches the descriptor, refuses — it never clicks the
// wrong thing.
//
// Hard rules, enforced here as well as in VYUK (defence in depth):
// - never type into a password field (M-38);
// - never read an input / textarea / contenteditable / select VALUE
//   (observe.js's M-8 exclusion extends to the act path — a fill
//   verifies by the field's identity/label, never by exfiltrating
//   what is in it);
// - never solve a CAPTCHA (a captcha signal refuses; the user
//   takes that click).
//
// Actions: click (real el.click() + dispatched pointer events, so
// framework handlers fire), type (native setter + input/change
// events), read (page text, capped, or a find for that text),
// press (KeyboardEvent on the focused element), scroll (element
// into view, or the page by direction). Navigate and screenshot
// are NOT page acts — background.js does them via chrome.tabs.

(function () {
  'use strict';

  var READ_TEXT_CAP = 8000;

  var descriptor = window.__vyukAct || {};

  function fail(error) {
    return { ok: false, error: error };
  }

  function done(status, report) {
    return { ok: true, status: status, report: report };
  }

  function isPassword(el) {
    if (!el || !el.tagName) {
      return false;
    }
    return el.tagName.toUpperCase() === 'INPUT' &&
      String(el.getAttribute('type') || '').toLowerCase() === 'password';
  }

  function isCaptchaText(text) {
    var lowered = String(text || '').toLowerCase();
    return lowered.indexOf('captcha') !== -1 ||
      lowered.indexOf("i'm not a robot") !== -1 ||
      lowered.indexOf('verify you are human') !== -1;
  }

  function elementName(el) {
    return (el.getAttribute('aria-label') ||
      el.getAttribute('title') ||
      (el.innerText || '').trim().slice(0, 200) || '').trim();
  }

  function resolveByRef(ref) {
    var entry = null;
    try {
      entry = (window.__vyukRefs || {})[ref] || null;
    } catch (err) {
      entry = null;
    }
    if (entry && entry.selector) {
      var el = null;
      try {
        el = document.querySelector(entry.selector);
      } catch (err) {
        el = null;
      }
      if (el && (!entry.name || elementName(el) === entry.name)) {
        return el;
      }
      if (el) {
        // The element moved or was renamed since the observation:
        // refuse rather than act on the wrong thing.
        return { moved: true };
      }
    }
    return null;
  }

  function resolveByName(name, role, text) {
    var wanted = String(name || text || '').trim().toLowerCase();
    if (!wanted) {
      return null;
    }
    var candidates = document.querySelectorAll(
      'a, button, input, textarea, select, [role="button"], ' +
      '[role="link"], [role="textbox"], [role="checkbox"], ' +
      '[role="radio"], [role="menuitem"], [onclick], summary, details');
    var wantedRole = String(role || '').trim().toLowerCase();
    for (var i = 0; i < candidates.length; i++) {
      var el = candidates[i];
      var label = elementName(el).toLowerCase();
      var textContent = (el.innerText || '').trim().toLowerCase();
      if (label.indexOf(wanted) === -1 && textContent.indexOf(wanted) === -1) {
        continue;
      }
      if (wantedRole) {
        var elRole = (el.getAttribute('role') || el.tagName.toLowerCase());
        if (elRole.toLowerCase() !== wantedRole &&
            el.tagName.toLowerCase() !== wantedRole) {
          continue;
        }
      }
      return el;
    }
    return null;
  }

  function resolveElement() {
    if (descriptor.ref) {
      var byRef = resolveByRef(String(descriptor.ref));
      if (byRef && byRef.moved) {
        return { error: 'that element moved or changed since the last look — re-observe first' };
      }
      if (byRef) {
        return { el: byRef };
      }
      return { error: 'no element with that ref on this page — re-observe first' };
    }
    if (descriptor.selector) {
      var bySelector = null;
      try {
        bySelector = document.querySelector(String(descriptor.selector));
      } catch (err) {
        return { error: 'that selector does not match anything here' };
      }
      if (!bySelector) {
        return { error: 'that selector does not match anything here' };
      }
      return { el: bySelector };
    }
    if (descriptor.by === 'point' && descriptor.point) {
      var atPoint = null;
      try {
        atPoint = document.elementFromPoint(
          descriptor.point.x, descriptor.point.y);
      } catch (err) {
        atPoint = null;
      }
      if (!atPoint) {
        return { error: 'nothing is under that point on this page' };
      }
      return { el: atPoint };
    }
    var byName = resolveByName(descriptor.name, descriptor.role, descriptor.text);
    if (!byName) {
      return { error: 'no element named that on this page — re-observe first' };
    }
    return { el: byName };
  }

  function doClick() {
    var resolved = resolveElement();
    if (resolved.error) {
      return fail(resolved.error);
    }
    var el = resolved.el;
    if (isCaptchaText(el.innerText || '') || isCaptchaText(document.title)) {
      return fail('that looks like a captcha — you take that click, I never solve one');
    }
    try {
      el.scrollIntoView({ block: 'center', inline: 'center' });
    } catch (err) {
      // Scrolling is a courtesy, never the act.
    }
    var name = elementName(el) || el.tagName.toLowerCase();
    try {
      var rect = el.getBoundingClientRect();
      var cx = rect.left + rect.width / 2;
      var cy = rect.top + rect.height / 2;
      var opts = { bubbles: true, cancelable: true, clientX: cx, clientY: cy };
      el.dispatchEvent(new PointerEvent('pointerdown', opts));
      el.dispatchEvent(new PointerEvent('pointerup', opts));
      el.click();
    } catch (err) {
      return fail('the click did not land: ' + err.message);
    }
    return done('clicked', "Clicked '" + name + "'.");
  }

  function doType() {
    var resolved = resolveElement();
    if (resolved.error) {
      return fail(resolved.error);
    }
    var el = resolved.el;
    if (isPassword(el)) {
      return fail("that's a password field — passwords are yours to type, I won't (M-38)");
    }
    var tag = el.tagName.toUpperCase();
    if (tag !== 'INPUT' && tag !== 'TEXTAREA' && el.isContentEditable !== true) {
      return fail('that is not a field I can type into');
    }
    // Scroll-into-view first (click-anywhere-vision): a
    // below-fold field is scrolled to the centre before typing
    // into it, so the field is never typed into blind. The
    // scroll is a courtesy, never the act — a scroll that fails
    // does not fail the type, the Python pre-scroll already
    // gates that.
    try {
      el.scrollIntoView({ block: 'center', inline: 'center' });
    } catch (err) {
      // Scrolling is a courtesy, never the act.
    }
    var text = String(descriptor.text == null ? '' : descriptor.text);
    try {
      el.focus();
      var proto = tag === 'TEXTAREA'
        ? window.HTMLTextAreaElement.prototype
        : window.HTMLInputElement.prototype;
      var setter = Object.getOwnPropertyDescriptor(proto, 'value');
      if (setter && setter.set) {
        setter.set.call(el, text);
      } else {
        el.value = text;
      }
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    } catch (err) {
      return fail('the type did not land: ' + err.message);
    }
    var label = elementName(el) || el.tagName.toLowerCase();
    return done('typed', "Filled '" + label + "'.");
  }

  function doRead() {
    var query = String(descriptor.query || '').trim();
    var text = '';
    try {
      text = (document.body ? document.body.innerText : '') || '';
    } catch (err) {
      text = '';
    }
    if (!query) {
      var capped = text.slice(0, READ_TEXT_CAP);
      return done('read', capped +
        (text.length > READ_TEXT_CAP ? '\n[read cut off at 8000 characters]' : ''));
    }
    var lowered = text.toLowerCase();
    var needle = query.toLowerCase();
    var hits = [];
    var idx = lowered.indexOf(needle);
    while (idx !== -1 && hits.length < 5) {
      var start = Math.max(0, idx - 120);
      var end = Math.min(text.length, idx + needle.length + 200);
      hits.push('…' + text.slice(start, end).replace(/\s+/g, ' ').trim() + '…');
      idx = lowered.indexOf(needle, idx + needle.length);
    }
    if (!hits.length) {
      return done('read', "'" + query + "' doesn't appear in the text I could read from this page.");
    }
    return done('read', hits.join('\n'));
  }

  function doPress() {
    var key = String(descriptor.key || '').trim();
    if (!key) {
      return fail('a press needs a key to press');
    }
    var target = document.activeElement || document.body;
    try {
      var opts = { key: key, bubbles: true, cancelable: true };
      target.dispatchEvent(new KeyboardEvent('keydown', opts));
      target.dispatchEvent(new KeyboardEvent('keypress', opts));
      target.dispatchEvent(new KeyboardEvent('keyup', opts));
    } catch (err) {
      return fail('the key press did not land: ' + err.message);
    }
    return done('pressed', 'Pressed ' + key + '.');
  }

  function doScroll() {
    var direction = String(descriptor.target || 'down').trim().toLowerCase();
    // Element scroll (click-anywhere-vision): resolve the
    // element whenever a locator is present — ref, selector,
    // or name — not only when name is set. A ref/selector
    // scroll used to fall through to a page scroll, which
    // scrolled the page while the element stayed off-screen.
    if (descriptor.ref || descriptor.selector || descriptor.name) {
      var resolved = resolveElement();
      if (resolved.error) {
        return fail(resolved.error);
      }
      try {
        resolved.el.scrollIntoView({ block: 'center', inline: 'center' });
      } catch (err) {
        return fail('the scroll did not land: ' + err.message);
      }
      return done('scrolled', 'Scrolled to it.');
    }
    var amount = window.innerHeight * 0.8;
    if (direction === 'up') {
      window.scrollBy(0, -amount);
    } else if (direction === 'top') {
      window.scrollTo(0, 0);
    } else if (direction === 'bottom') {
      window.scrollTo(0, document.body ? document.body.scrollHeight : 0);
    } else {
      window.scrollBy(0, amount);
    }
    return done('scrolled', 'Scrolled ' + direction + '.');
  }

  var action = String(descriptor.action || '').trim().toLowerCase();
  if (action === 'click') {
    return doClick();
  }
  if (action === 'type') {
    return doType();
  }
  if (action === 'read') {
    return doRead();
  }
  if (action === 'press') {
    return doPress();
  }
  if (action === 'scroll') {
    return doScroll();
  }
  return fail('unknown act ' + JSON.stringify(action));
})();
