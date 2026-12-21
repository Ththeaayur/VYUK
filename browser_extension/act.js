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

  function sensitiveKind(el) {
    if (!el || !el.getAttribute) {
      return '';
    }
    var type = String(el.getAttribute('type') || '').toLowerCase();
    if (type === 'password') {
      return 'password';
    }
    var tokens = ['one-time-code', 'current-password',
      'new-password', 'cc-number', 'cc-csc', 'cc-exp',
      'cc-exp-month', 'cc-exp-year', 'cc-name', 'cc-type',
      'cc-given-name', 'cc-family-name'];
    var ac = String(el.getAttribute('autocomplete') || '')
      .toLowerCase().split(/\s+/);
    for (var i = 0; i < ac.length; i++) {
      if (tokens.indexOf(ac[i]) !== -1) {
        return ac[i];
      }
    }
    var hay = [el.getAttribute('name'), el.id,
      el.getAttribute('aria-label'), el.getAttribute('placeholder'),
      el.getAttribute('title')]
      .filter(Boolean).join(' ');
    var re = new RegExp('(^|[^a-z0-9])(otp\\d*|one[-_ ]?time' +
      '[-_ ]?(code|password|pin)|verification[-_ ]?code|' +
      'security[-_ ]?code|passcode|auth[-_ ]?code|' +
      'authenticator[-_ ]?code|totp|mfa[-_ ]?code|2fa|' +
      'sms[-_ ]?code|recovery[-_ ]?code|backup[-_ ]?code|' +
      'secret[-_ ]?answer|passphrase|private[-_ ]?key|' +
      'seed[-_ ]?phrase|mnemonic|api[-_ ]?key|' +
      'access[-_ ]?token|refresh[-_ ]?token|client[-_ ]?secret|' +
      'password|passwd|pwd|cvv2?|cvc2?|' +
      'card[-_ ]?(number|no|num|expiry|exp)|' +
      'cc[-_ ]?(number|num|csc|name|exp)|expiry[-_ ]?date|' +
      'iban|account[-_ ]?(number|no)|routing[-_ ]?(number|no)|' +
      'sort[-_ ]?code|ifsc|ssn\\d*|social[-_ ]?security|' +
      'aadha?ar|pan[-_ ]?(number|no|card)|passport|' +
      'date[-_ ]?of[-_ ]?birth|dob|security[-_ ]?question|' +
      'auth[-_ ]?token|bearer[-_ ]?token|session[-_ ]?token|' +
      'secret[-_ ]?key|recovery[-_ ]?phrase|ssh[-_ ]?key|' +
      'bank[-_ ]?account|swift[-_ ]?code|expiry|exp[-_ ]?date|' +
      'valid[-_ ]?thru|tax[-_ ]?id|national[-_ ]?id|' +
      'mother[-_ ]?maiden|card[-_ ]?holder|' +
      'mpin|pin\\d*)([^a-z0-9]|$)', 'i');
    var camel = hay.replace(/([a-z0-9])([A-Z])/g, '$1 $2');
    if (re.test(hay) || re.test(camel) ||
        /\b\d[\s-]?digit\b[^.]{0,24}\b(code|pin)\b/i.test(hay)) {
      return 'one-time code, PIN or payment';
    }
    var squash = hay.toLowerCase().replace(/[^a-z0-9]/g, '');
    var squashed = ['onetimecode', 'onetimepassword',
      'verificationcode', 'securitycode', 'cardnumber',
      'ccnumber', 'otpcode', 'password', 'passwd', 'authcode',
      'totp', 'mfacode', 'recoverycode', 'backupcode',
      'secretanswer', 'accountnumber', 'routingnumber',
      'socialsecurity', 'iban', 'passphrase', 'privatekey',
      'seedphrase', 'mnemonic', 'apikey', 'accesstoken',
      'refreshtoken', 'clientsecret', 'cardnum', 'sortcode',
      'authenticator', 'cvvcode', 'aadhaar',
      'passportnumber', 'dateofbirth', 'securityquestion',
      'authtoken', 'secretkey', 'recoveryphrase', 'bankaccount',
      'swiftcode', 'expdate', 'taxid', 'nationalid'];
    for (var j = 0; j < squashed.length; j++) {
      if (squash.indexOf(squashed[j]) !== -1) {
        return 'one-time code, PIN or payment';
      }
    }
    return '';
  }

  function formSensitiveKind(el) {
    var form = null;
    try {
      form = el.form || (el.closest ? el.closest('form') : null);
    } catch (err) {
      form = null;
    }
    if (!form || !form.querySelectorAll) {
      return '';
    }
    var inputs = form.querySelectorAll('input');
    for (var i = 0; i < inputs.length; i++) {
      var kind = sensitiveKind(inputs[i]);
      if (kind) {
        return kind;
      }
    }
    return '';
  }

  function isSubmitControl(el) {
    if (!el || !el.tagName) {
      return false;
    }
    var tag = el.tagName.toUpperCase();
    var type = String(el.getAttribute('type') || '').toLowerCase();
    if (tag === 'INPUT') {
      return type === 'submit' || type === 'button';
    }
    if (tag === 'BUTTON') {
      return type === 'submit' || type === '';
    }
    return false;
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
      // Tier 5 C-L18: an empty stored name used to accept ANY
      // element at the selector — a renamed element would be
      // acted on. Require a non-empty stored name; re-observe
      // when it is empty.
      if (!entry.name) {
        return { moved: true };
      }
      // Tier 5 C-L16: a truncated CSS path (observe.js cut it
      // short at the safety bound) is not a unique anchor —
      // refuse to re-resolve by it; re-observe instead.
      if (entry.selector_truncated) {
        return { moved: true };
      }
      var el = null;
      try {
        el = document.querySelector(entry.selector);
      } catch (err) {
        el = null;
      }
      if (el && elementName(el) === entry.name) {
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
    // Tier 5 C-L17: prefer an EXACT label/text match ("Sign in"
    // must not match "Sign in with Google"); on several
    // substring matches, refuse as ambiguous — the Python click
    // path does the same, and a first-match guess clicks the
    // wrong thing.
    var substring = [];
    for (var i = 0; i < candidates.length; i++) {
      var el = candidates[i];
      var label = elementName(el).toLowerCase();
      var textContent = (el.innerText || '').trim().toLowerCase();
      if (wantedRole) {
        var elRole = (el.getAttribute('role') || el.tagName.toLowerCase());
        if (elRole.toLowerCase() !== wantedRole &&
            el.tagName.toLowerCase() !== wantedRole) {
          continue;
        }
      }
      if (label === wanted || textContent === wanted) {
        return el;
      }
      if (label.indexOf(wanted) !== -1 || textContent.indexOf(wanted) !== -1) {
        substring.push(el);
      }
    }
    if (substring.length === 1) {
      return substring[0];
    }
    if (substring.length > 1) {
      return { ambiguous: true, count: substring.length };
    }
    return null;
  }

  function isVisible(el) {
    // Tier 5 C-L19: a resolved element must be visible before
    // anything acts on it — querySelector returns hidden
    // elements too. Fixed-position elements have no
    // offsetParent, so they are judged by rect + style alone.
    if (!el || !el.getBoundingClientRect) {
      return false;
    }
    var rect = el.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) {
      return false;
    }
    var cs = null;
    try {
      cs = window.getComputedStyle(el);
    } catch (err) {
      cs = null;
    }
    if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) {
      return false;
    }
    if (cs && cs.position === 'fixed') {
      return true;
    }
    return el.offsetParent !== null;
  }

  function resolveElement() {
    if (descriptor.ref) {
      var byRef = resolveByRef(String(descriptor.ref));
      if (byRef && byRef.moved) {
        return { error: 'that element moved or changed since the last look — re-observe first' };
      }
      if (byRef) {
        if (!isVisible(byRef)) {
          return { error: 'that element is not visible on this page — re-observe first' };
        }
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
      if (!isVisible(bySelector)) {
        return { error: 'that selector matches a hidden element — re-observe first' };
      }
      return { el: bySelector };
    }
    if (descriptor.by === 'point' && descriptor.point) {
      // Tier 5 C-H5: the point payload carries its frame. The
      // Python side converts physical screen px to viewport CSS
      // px before sending (frame "viewport"); a "physical" frame
      // arriving here means the conversion did not run — refuse
      // rather than resolving the wrong element. A missing
      // frame reads as viewport (legacy callers).
      if (descriptor.point.frame === 'physical') {
        return { error: 'that point needs viewport conversion first — re-observe' };
      }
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
    if (byName && byName.ambiguous) {
      return { error: 'several elements match that name (' + byName.count + ') — say which one you mean, or re-observe first' };
    }
    if (!byName) {
      return { error: 'no element named that on this page — re-observe first' };
    }
    if (!isVisible(byName)) {
      return { error: 'that element is not visible on this page — re-observe first' };
    }
    return { el: byName };
  }

  function isDownloadLink(el) {
    if (!el || !el.tagName || el.tagName.toUpperCase() !== 'A') {
      return false;
    }
    if (el.hasAttribute && el.hasAttribute('download')) {
      return true;
    }
    var href = '';
    try {
      href = String(el.getAttribute('href') || el.href || '');
    } catch (err) {
      href = '';
    }
    return /\.(exe|msi|dmg|pkg|zip|tgz|gz|pdf|apk|whl|iso|rar|7z|docx?|xlsx?|pptx?|mp3|mp4|mov)(\?|#|$)/i.test(href);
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
    // Tier 5 C-L20: el.click() on a disabled element is a
    // silent no-op that used to report "Clicked".
    if (el.disabled === true) {
      return fail('that control is disabled — nothing was clicked');
    }
    if (descriptor.probe === true) {
      return done('resolved', elementName(el) || el.tagName.toLowerCase());
    }
    if (!descriptor.confirmed && isSubmitControl(el)) {
      var formKind = formSensitiveKind(el);
      if (formKind) {
        return fail('needs-confirm: that submits a form with a ' +
          formKind + ' field — confirm that exact submit first');
      }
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
    var outcome = done('clicked', "Clicked '" + name + "'.");
    if (isDownloadLink(el)) {
      outcome.download = true;
    }
    return outcome;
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
    var kind = sensitiveKind(el);
    if (kind) {
      return fail("that's a " + kind + " field — passwords, PINs, " +
        "one-time codes and payment details are yours to type, I won't");
    }
    if (descriptor.probe === true) {
      return done('resolved', elementName(el) || el.tagName.toLowerCase());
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
    // Tier 5 C-L22: contenteditables have no input-prototype
    // value setter — the old code called it on a <div> and
    // every contenteditable type failed. Insert via the
    // selection/range API instead.
    if (el.isContentEditable === true) {
      try {
        el.focus();
        var range = document.createRange();
        range.selectNodeContents(el);
        range.deleteFromDocument();
        range.insertNode(document.createTextNode(text));
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      } catch (err) {
        return fail('the type did not land: ' + err.message);
      }
      if (el.innerText !== text && el.textContent !== text) {
        return fail('the type did not land as typed — the field did not take the text');
      }
      var labelCe = elementName(el) || el.tagName.toLowerCase();
      return done('typed', "Filled '" + labelCe + "'.");
    }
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
    // Tier 5 C-L23: read the value back — a silently rejected
    // fill (framework-controlled input, maxlength) used to
    // report as landed. The read-back verifies by the field's
    // identity, never by exfiltrating what is in it (the value
    // is compared to what was typed, never returned).
    if (el.value !== text) {
      return fail('the type did not land as typed — the field did not take the text');
    }
    var label = elementName(el) || el.tagName.toLowerCase();
    return done('typed', "Filled '" + label + "'.");
  }

  function doRead() {
    var query = String(descriptor.query || '').trim();
    // Tier 5 C-H4: page text WITHOUT form-control values. The
    // old read was document.body.innerText — which includes
    // the typed text of textareas and contenteditable regions.
    // Clone the body, strip every form subtree, then read the
    // clone. (Password <input> values never appear in
    // innerText, but they are stripped too so a future
    // innerText change cannot leak them.)
    var text = '';
    var excluded = 0;
    try {
      var clone = document.body ? document.body.cloneNode(true) : null;
      if (clone) {
        var controls = clone.querySelectorAll(
          'textarea, select, input, ' +
          '[contenteditable="true"], ' +
          '[contenteditable="plaintext-only"]');
        for (var i = 0; i < controls.length; i++) {
          excluded += 1;
          controls[i].remove();
        }
        text = clone.innerText || '';
      }
    } catch (err) {
      text = '';
    }
    var suffix = excluded
      ? '\n[typed text in ' + excluded + ' form field(s) was left out]'
      : '';
    if (!query) {
      var capped = text.slice(0, READ_TEXT_CAP);
      return done('read', capped +
        (text.length > READ_TEXT_CAP ? '\n[read cut off at 8000 characters]' : '') + suffix);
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
    // Tier 5 C-L21: refuse Enter/submit keys while a password
    // field is focused — a synthetic Enter would submit the
    // login form (the CDP press path has this gate; the
    // extension path bypassed it).
    var target = document.activeElement || document.body;
    var focusedKind = sensitiveKind(target);
    if (focusedKind &&
        (/^(enter|return|numpadenter)$/i.test(key) || key.length === 1)) {
      return fail("that's a " + focusedKind + " field — I won't " +
        "press keys there (passwords, PINs, one-time codes and " +
        "payment details are yours to type)");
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
      if (descriptor.probe === true) {
        return done('resolved',
          elementName(resolved.el) || resolved.el.tagName.toLowerCase());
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

  function frameDenied() {
    var denied = descriptor.denied_origins;
    if (!Array.isArray(denied)) {
      return true;
    }
    var host = '';
    try {
      host = new URL(window.location.href).hostname.toLowerCase()
        .replace(/\.+$/, '');
    } catch (err) {
      return true;
    }
    if (!host) {
      return true;
    }
    for (var i = 0; i < denied.length; i++) {
      var domain = String(denied[i] || '').toLowerCase()
        .replace(/^https?:\/\//, '').replace(/^\*\./, '')
        .split('/')[0].split(':')[0].replace(/\.+$/, '');
      if (domain && (host === domain
          || host.slice(-(domain.length + 1)) === '.' + domain)) {
        return true;
      }
    }
    return false;
  }

  if (frameDenied()) {
    return fail('that site is on your browser denylist - nothing was done');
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
