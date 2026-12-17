"""Phase 12 — the reflex engine (R-ENGINE, plan §3/§4).

The fast tier of the two-tier loop: a small local loop that sees a
change and acts on it from precomputed rules, many times a second.
The LLM, planner, cloud, OCR, full-screen capture, the funnel,
ladder climbs, disk I/O and JPEG encode NEVER run in here (§6b) —
they live in the slow brain loop or out entirely. What runs per
iteration is exactly the §6a list: latest frame (ROI only),
foreground identity check, diff gate, snapshot reuse, probe reads,
strip-confined template match, state-machine advance + hold
lifecycle, rule match + cooldown, one hub input call at the
remembered rung, async verify bookkeeping, per-iteration timings,
stop-flag check, buffered audit write, escalation.

This is the one new app-code file Phase 12 justifies (plan §3):
no existing module is a continuous loop — every existing runner
is one-shot (``live_chain`` is discrete steps with a full verify
between them; ``ScreenWatcher`` polls every 3 s). The engine is
game-agnostic: a game contributes a rule set + ROI profile as
data (dicts), never code. Rules are data, never executed code
(R-RULES); the engine evaluates dicts, never ``eval()``.

Headless by design: the frame source, actuator, stop flag,
identity check and clock are all injected, so the loop is
testable on Linux with synthetic frames. On Windows the session
runner below wires the real seams: ``start_capture`` /
``latest_frame`` / ``stop_capture`` as the frame pump, the
SendInput hub as the actuator, ``RungMemory`` read once at
session start into RAM.

No imports from ``tools``, the audit chain, OCR, or any network
module exist in this file — the §9.3 test asserts that.
"""

from __future__ import annotations

import math
import time

import numpy as np

# ---------------------------------------------------------------------------
# Constants (plan §4/§5)
# ---------------------------------------------------------------------------

MAX_HOLD_S = 10.0            # hard hold cap (10d §4.3)
MAX_UNVERIFIED_STREAK = 3    # unverified actions in a row -> escalate
MAX_FRAME_MISSES = 3         # consecutive dead frames -> escalate
MAX_STRIP_W = 60             # template strip cap (§4c R-TMPL)
MAX_STRIP_H = 40
DIFF_THRESHOLD = 30          # same threshold as screen_diff / eyes.diff_pct
VERIFY_CHANGED_FRACTION = 0.02
MAX_FRAME_AGE_MS = 1000.0
MAX_SETTLE_FRAMES = 600

# Action kinds the reflex loop may send. Typing text and clipboard
# paste are NOT here — they are slow-tier actions (10d HA-6) and a
# rule naming them is refused at compile time.
ACTION_KINDS = ("press", "click", "hold", "release", "scroll", "move",
                "noop")
# "noop" sends no input: a timer rule that only moves the state
# machine (e.g. Dino landing back to "grounded" 400 ms after a
# jump). It carries no rung and is never an actuator call.
TRIGGER_KINDS = ("probe", "diff", "template", "timer")
PROBE_OPS = ("dark_pixels_gt", "dark_pixels_lt", "mean_gt", "mean_lt")
VERIFY_OPS = ("changed",) + PROBE_OPS

# Virtual-key codes for the keys a reflex rule can name. Scan codes
# come from the hub's MapVirtualKey lookup on Windows; the table
# only carries what is layout-independent.
_KEY_VK = {
    "space": 0x20, "enter": 0x0D, "escape": 0x1B, "tab": 0x09,
    "shift": 0x10, "ctrl": 0x11, "alt": 0x12,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pageup": 0x21, "pagedown": 0x22, "home": 0x24, "end": 0x23,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
    "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
    "f11": 0x7A, "f12": 0x7B,
}
for _ch in "abcdefghijklmnopqrstuvwxyz0123456789":
    _KEY_VK[_ch] = ord(_ch.upper())



def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def key_vk(name: str):
    """VK code for a key name, or None when unknown."""
    if not name:
        return None
    return _KEY_VK.get(str(name).strip().lower())


def _rungs_table():
    """The ladder's rung table (input_ladder.RUNGS_FOR_ACTION),
    imported lazily so this module never pulls the ladder's
    Windows seams in at import time. Falls back to a local copy
    of the same table when the ladder cannot be imported."""
    try:
        from .input_ladder import RUNGS_FOR_ACTION
        return dict(RUNGS_FOR_ACTION)
    except Exception:  # noqa: BLE001 — headless / partial tree
        return {
            "type": ("typing-ladder",),
            "click": ("uia", "vk", "timing"),
            "hotkey": ("vk", "scancode", "timing"),
            "drag": ("vk", "timing"),
            "hold": ("vk", "scancode", "timing"),
        }


# A reflex action maps to a ladder action for rung validation:
# press/hold/release/scroll/move are hotkey-family (vk/scancode),
# click is the click family.
_ACTION_LADDER_ACTION = {
    "press": "hotkey", "hold": "hold", "release": "hotkey",
    "scroll": "hotkey", "move": "hotkey", "click": "click",
}


# ---------------------------------------------------------------------------
# Pixel primitives (numpy only — §2c: ROI diff 0.3 ms, probes 0.02 ms)
# ---------------------------------------------------------------------------

def _to_gray(frame) -> np.ndarray:
    arr = np.asarray(frame)
    if arr.ndim == 3:
        return arr[..., :3].astype(np.float32).mean(axis=2)
    return arr.astype(np.float32)


def _clip_rect(rect, width: int, height: int):
    """Clamp an ROI-relative [x0, y0, x1, y1] rect to the frame.
    Returns None when the rect is empty or entirely outside."""
    try:
        x0, y0, x1, y1 = (int(rect[0]), int(rect[1]),
                          int(rect[2]), int(rect[3]))
    except (TypeError, ValueError, IndexError):
        return None
    x0 = max(0, x0)
    y0 = max(0, y0)
    x1 = min(int(width), x1)
    y1 = min(int(height), y1)
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def roi_diff(previous, current, threshold: int = DIFF_THRESHOLD):
    """Diff gate on the ROI (never the frame).

    Returns (changed_fraction, changed_rect_or_None, mean_abs).
    changed_fraction is the fraction of ROI pixels whose
    grey difference exceeds ``threshold``; changed_rect is the
    bounding box of the changed pixels (ROI-relative).

    The gate is downscaled (§2c: downscale-then-diff is the
    cheapest gate): the diff samples at most ~150k pixels, so
    a 1920x1080 ROI costs the same as a 400x300 one instead of
    17x more (a full-res 1080p diff measured 107 ms on this
    Linux box — 3x the whole step budget). The gate only needs
    "did it change, and roughly where"; exact rects come from
    the per-rect re-reads, never from the gate.
    """
    prev = np.asarray(previous)
    cur = np.asarray(current)
    if prev.shape != cur.shape:
        h = min(prev.shape[0], cur.shape[0])
        w = min(prev.shape[1], cur.shape[1])
        prev = prev[:h, :w]
        cur = cur[:h, :w]
    height, width = prev.shape[0], prev.shape[1]
    step = 1
    while ((height // step) * (width // step) > 150000
           and step < 8):
        step *= 2

    def _gray(arr):
        sub = arr[::step, ::step]
        if sub.ndim == 3:
            return (sub[..., 0].astype(np.int16)
                    + sub[..., 1].astype(np.int16)
                    + sub[..., 2].astype(np.int16)) // 3
        return sub.astype(np.int16)

    delta = np.abs(_gray(prev) - _gray(cur))
    mean_abs = float(delta.mean()) if delta.size else 0.0
    changed = delta > int(threshold)
    fraction = float(changed.mean()) if changed.size else 0.0
    rect = None
    if fraction > 0.0:
        ys, xs = np.nonzero(changed)
        rect = (int(xs.min()) * step, int(ys.min()) * step,
                min(width, (int(xs.max()) + 1) * step),
                min(height, (int(ys.max()) + 1) * step))
    return fraction, rect, mean_abs


def probe_read(frame, rect, kind: str = "dark_pixels"):
    """A probe read: one number from a fixed rect.

    ``dark_pixels`` counts pixels darker than 64 on every channel
    (a Dino obstacle, a dark HUD element); ``mean`` is the grey
    mean. Both are sub-millisecond for small rects (§2c).
    """
    arr = np.asarray(frame)
    clipped = _clip_rect(rect, arr.shape[1], arr.shape[0])
    if clipped is None:
        return None
    x0, y0, x1, y1 = clipped
    cell = arr[y0:y1, x0:x1]
    if cell.size == 0:
        return None
    if kind == "mean":
        return float(_to_gray(cell).mean())
    if kind in ("dark_pixels", "dark"):
        if cell.ndim == 3:
            dark = (cell[..., :3] < 64).all(axis=2)
        else:
            dark = cell < 64
        return float(dark.sum())
    return None


def _eval_op(op: str, value, threshold) -> bool:
    if value is None or threshold is None:
        return False
    try:
        threshold = float(threshold)
        value = float(value)
    except (TypeError, ValueError):
        return False
    if op.endswith("_gt"):
        return value > threshold
    if op.endswith("_lt"):
        return value < threshold
    return False


def template_match_ssd(frame, template, strip):
    """Numpy SSD template match, confined to ``strip`` (R-TMPL).

    ``strip`` is an ROI-relative rect the brain loop predicted;
    the match runs ONLY inside it. Returns (x, y, score) with
    (x, y) the best match's ROI-relative top-left and score the
    mean squared difference (lower is better), or None when the
    strip cannot contain the template. Full-ROI matching is
    refused by construction: the caller must pass a strip.
    """
    from numpy.lib.stride_tricks import sliding_window_view

    gray = _to_gray(frame)
    tpl = _to_gray(template)
    th, tw = tpl.shape
    clipped = _clip_rect(strip, gray.shape[1], gray.shape[0])
    if clipped is None:
        return None
    x0, y0, x1, y1 = clipped
    region = gray[y0:y1, x0:x1]
    if region.shape[0] < th or region.shape[1] < tw:
        return None
    windows = sliding_window_view(region, (th, tw))
    diff = windows - tpl
    ssd = np.mean(diff * diff, axis=(-2, -1))
    flat = int(np.argmin(ssd))
    by, bx = divmod(flat, ssd.shape[1])
    return (int(x0 + bx), int(y0 + by), float(ssd[by, bx]))


# ---------------------------------------------------------------------------
# Rule compilation (brain loop, before hand-down — §4e)
# ---------------------------------------------------------------------------

def _rect_inside_roi(rect, roi) -> bool:
    try:
        x0, y0, x1, y1 = (int(rect[0]), int(rect[1]),
                          int(rect[2]), int(rect[3]))
        rx0, ry0, rx1, ry1 = (int(roi[0]), int(roi[1]),
                              int(roi[2]), int(roi[3]))
    except (TypeError, ValueError, IndexError):
        return False
    return x0 >= rx0 and y0 >= ry0 and x1 <= rx1 and y1 <= ry1 and \
        x1 > x0 and y1 > y0


def compile_rule_set(raw, *, frame_interval_ms: float = 16.7,
                     rung_memory=None, app: str = ""):
    """Compile-time checks (§4e) for a raw rule set.

    Returns (ruleset, errors). A ruleset with any error is NOT
    handed down — the brain loop fixes it or ends the run. The
    compiled ruleset is normalised data (rects as int tuples,
    defaults filled), stamped with its version.
    """
    errors = []
    if not isinstance(raw, dict):
        return None, ["rule set must be a dict"]
    roi = raw.get("roi")
    if not isinstance(roi, (list, tuple)) or len(roi) != 4 or \
            any(_finite_number(v) is None for v in roi) or \
            roi[2] <= roi[0] or roi[3] <= roi[1]:
        errors.append("rule set needs an roi [x0, y0, x1, y1] "
                      "of finite numbers with x1 > x0, y1 > y0")
        roi = [0, 0, 0, 0]
    rules = raw.get("rules")
    if not isinstance(rules, list) or not rules:
        errors.append("rule set needs a non-empty rules list")
        rules = []
    rungs = _rungs_table()
    compiled_rules = []
    seen_ids = set()
    for i, rule in enumerate(rules):
        where = "rule %s" % (rule.get("id") if isinstance(rule, dict)
                             else i)
        if not isinstance(rule, dict):
            errors.append("%s: rule must be a dict" % where)
            continue
        rid = rule.get("id") or ("rule-%d" % i)
        if rid in seen_ids:
            errors.append("%s: duplicate rule id" % where)
        seen_ids.add(rid)
        trigger = rule.get("trigger") or {}
        action = rule.get("action") or {}
        kind = trigger.get("kind")
        if kind not in TRIGGER_KINDS:
            errors.append("%s: unknown trigger kind %r"
                          % (where, kind))
            continue
        rect = trigger.get("rect")
        if kind in ("probe", "diff"):
            if not rect or not _rect_inside_roi(rect, roi):
                errors.append(
                    "%s: trigger rect %r is outside the roi %r"
                    % (where, rect, roi))
        if kind == "probe":
            if trigger.get("op") not in PROBE_OPS:
                errors.append("%s: unknown probe op %r"
                              % (where, trigger.get("op")))
        if kind == "template":
            strip = trigger.get("strip")
            if not strip or not _rect_inside_roi(strip, roi):
                errors.append(
                    "%s: template rule needs a strip inside the roi"
                    % where)
            elif (int(strip[2]) - int(strip[0]) > MAX_STRIP_W
                    or int(strip[3]) - int(strip[1]) > MAX_STRIP_H):
                errors.append(
                    "%s: template strip %r exceeds the %dx%d cap — "
                    "an unconfined match is refused, not attempted"
                    % (where, strip, MAX_STRIP_W, MAX_STRIP_H))
            tpl = trigger.get("template")
            if tpl is None:
                errors.append("%s: template rule needs a template "
                              "array" % where)
            else:
                try:
                    shape = np.asarray(tpl).shape
                    if len(shape) < 2 or shape[0] < 1 or shape[1] < 1:
                        errors.append("%s: template array is empty"
                                      % where)
                except Exception:
                    errors.append("%s: template is not an array"
                                  % where)
        if kind in ("probe", "diff", "template") and \
                _finite_number(trigger.get("value")) is None:
            errors.append("%s: trigger value %r is not a finite "
                          "number" % (where, trigger.get("value")))
        if kind == "timer":
            after = _finite_number(trigger.get("after_ms"))
            if after is None or after < 0:
                errors.append("%s: timer trigger needs a finite "
                              "after_ms >= 0" % where)
        a_kind = action.get("kind")
        if a_kind not in ACTION_KINDS:
            errors.append(
                "%s: unknown or forbidden action kind %r — typing "
                "and paste are slow-tier actions and are refused "
                "at compile time" % (where, a_kind))
            continue
        rung = action.get("rung") or "scancode"
        ladder_action = _ACTION_LADDER_ACTION.get(a_kind, "hotkey")
        allowed = rungs.get(ladder_action, ())
        if a_kind == "noop":
            pass  # a state transition only: no rung, no input
        elif rung not in allowed:
            errors.append(
                "%s: rung %r is not a %s rung %r"
                % (where, rung, ladder_action, allowed))
        elif rung_memory is not None:
            remembered = rung_memory.remembered(app, ladder_action)
            if remembered is None:
                errors.append(
                    "%s: no verified rung for (%s, %s) in "
                    "RungMemory — the brain loop must climb the "
                    "ladder first" % (where, app, ladder_action))
            elif remembered != rung:
                errors.append(
                    "%s: rung %r was not the verified rung %r for "
                    "(%s, %s)" % (where, rung, remembered, app,
                                  ladder_action))
        if a_kind == "press" and key_vk(action.get("key")) is None \
                and action.get("scan") is None \
                and action.get("vk") is None:
            errors.append("%s: press names unknown key %r"
                          % (where, action.get("key")))
        if a_kind == "click":
            x, y = action.get("x"), action.get("y")
            if (x, y) != ("match", "match") and (
                    _finite_number(x) is None
                    or _finite_number(y) is None):
                errors.append("%s: click needs finite x/y numbers "
                              "or 'match'" % where)
        if a_kind in ("move", "scroll"):
            for field in ("x", "y", "dx", "dy"):
                if field in action and \
                        _finite_number(action.get(field)) is None:
                    errors.append("%s: %s %s is not a finite number"
                                  % (where, a_kind, field))
        if a_kind == "hold":
            exit_spec = action.get("exit") or {}
            if not isinstance(exit_spec, dict) or not exit_spec:
                errors.append(
                    "%s: a hold with no exit is refused — every "
                    "hold needs an exit condition or timeout"
                    % where)
            hard = _finite_number(
                action.get("hard_timeout_ms", MAX_HOLD_S * 1000))
            if hard is None or hard <= 0:
                errors.append("%s: bad hard_timeout_ms %r"
                              % (where,
                                 action.get("hard_timeout_ms")))
            elif hard > MAX_HOLD_S * 1000:
                errors.append(
                    "%s: hard timeout %r exceeds the %.0f s cap"
                    % (where, hard, MAX_HOLD_S))
        cooldown = _finite_number(rule.get("cooldown_ms", 0))
        interval = _finite_number(frame_interval_ms)
        if cooldown is None or interval is None or interval <= 0:
            errors.append("%s: bad cooldown_ms %r"
                          % (where, rule.get("cooldown_ms")))
            cooldown = 0.0
        elif cooldown < interval:
            errors.append(
                "%s: cooldown %r ms is below the frame "
                "interval %.1f ms — a rule that could fire "
                "twice per frame is a bug" % (where, cooldown,
                                              interval))
        max_repeats = rule.get("max_repeats")
        if max_repeats is not None and (
                isinstance(max_repeats, bool)
                or not isinstance(max_repeats, int)
                or max_repeats < 1):
            errors.append("%s: max_repeats %r is not a positive "
                          "whole number" % (where, max_repeats))
        verify = rule.get("verify") or {}
        if verify:
            vrect = verify.get("rect")
            if not vrect or not _rect_inside_roi(vrect, roi):
                errors.append("%s: verify rect %r is outside the "
                              "roi" % (where, vrect))
            if verify.get("op") not in VERIFY_OPS:
                errors.append("%s: unknown verify op %r"
                              % (where, verify.get("op")))
            if "value" in verify and \
                    _finite_number(verify.get("value")) is None:
                errors.append("%s: verify value %r is not a finite "
                              "number" % (where, verify.get("value")))
            settle = verify.get("settle_frames", 1)
            if isinstance(settle, bool) or \
                    not isinstance(settle, int) or \
                    settle < 1 or settle > MAX_SETTLE_FRAMES:
                errors.append("%s: settle_frames %r is outside "
                              "1..%d" % (where, settle,
                                         MAX_SETTLE_FRAMES))
        compiled_rules.append({
            "id": rid,
            # Phase 22 (§4c): a rule names its tell; without
            # one the rule id is the tell (one rule per tell).
            "tell_id": rule.get("tell_id") or rid,
            "state": rule.get("state"),
            "trigger": dict(trigger),
            "action": dict(action),
            "cooldown_ms": float(cooldown),
            "max_repeats": rule.get("max_repeats"),
            "on_fire": dict(rule.get("on_fire") or {}),
            "verify": dict(verify),
        })
    if errors:
        return None, errors
    return {
        "version": raw.get("version") or "rules-1",
        "roi": [int(v) for v in roi],
        "initial_state": raw.get("initial_state"),
        "rules": compiled_rules,
    }, []


# ---------------------------------------------------------------------------
# Rule-set factories — data builders for the proofs (§8). These are
# NOT per-task modules: they return rule-set dicts (data) for the
# generic engine. A game contributes a rule set, never code.
# ---------------------------------------------------------------------------

def dino_rule_set(roi, *, strip, dark_threshold: int = 12,
                  cooldown_ms: int = 150, dino_rect=None,
                  version: str = "dino-1"):
    """The R-1 Dino rule set as data: dark pixels in the trigger
    strip ahead of the Dino mean 'jump now' -> press Space
    (scan-code rung), 150 ms cooldown, grounded -> airborne.
    ``strip`` and ``roi`` are ROI-relative rects; the brain loop
    compiles them from a slow observe on the real machine.
    """
    verify = {"rect": list(strip), "op": "changed", "value": 0.02,
              "settle_frames": 2}
    if dino_rect:
        verify = {"rect": list(dino_rect), "op": "changed",
                  "value": 0.02, "settle_frames": 2}
    return {
        "version": version,
        "roi": [int(v) for v in roi],
        "initial_state": "grounded",
        "rules": [{
            "id": "dino-jump",
            "state": "grounded",
            "trigger": {"kind": "probe", "rect": [int(v) for v in strip],
                        "op": "dark_pixels_gt",
                        "value": dark_threshold},
            "action": {"kind": "press", "key": "space",
                       "rung": "scancode"},
            "cooldown_ms": cooldown_ms,
            "on_fire": {"state": "airborne"},
            "verify": verify,
        }, {
            "id": "dino-land",
            "state": "airborne",
            "trigger": {"kind": "timer", "after_ms": 400},
            "action": {"kind": "noop"},
            "cooldown_ms": cooldown_ms,
            "on_fire": {"state": "grounded"},
        }],
    }


def clicker_rule_set(roi, *, template, strip,
                     score_threshold: float = 500.0,
                     cooldown_ms: int = 100,
                     version: str = "clicker-1"):
    """The R-2 moving-target rule set as data: a strip-confined
    template match finds the target, the loop clicks its centre.
    ``template`` is the target's pixel array (from the brain
    loop's slow observe); ``strip`` is the predicted strip.
    """
    return {
        "version": version,
        "roi": [int(v) for v in roi],
        "initial_state": "hunting",
        "rules": [{
            "id": "clicker-click",
            "state": "hunting",
            "trigger": {"kind": "template",
                        "strip": [int(v) for v in strip],
                        "template": template,
                        "op": "score_lt",
                        "value": score_threshold},
            "action": {"kind": "click", "x": "match", "y": "match",
                       "rung": "vk"},
            "cooldown_ms": cooldown_ms,
            "verify": {"rect": [int(v) for v in strip],
                       "op": "changed", "value": 0.02,
                       "settle_frames": 1},
        }],
    }


def table_rule_set(table, *, roi=None):
    """Compile a moveset table's tells into a raw rule set
    (W-86, D-22-2 limb (a)): the way to add games/opponents
    beyond dino/clicker.

    One rule per tell, rule id = tell id — the engine already
    stamps each attempt's tell_id from the rule id, so the
    ledger entries carry the table's tell ids and review
    matches them (a Genichiro table's "overhead" tell reviews
    as "overhead", never as a dino rule id). The trigger comes
    from the tell's first probe/diff feature (rect + op +
    value); the action from the tell's response, at its rung.
    A tell with no probe/diff feature cannot run live — it is
    skipped and named in the returned errors, never guessed
    from a template name alone. ``roi`` is the frame-space
    rect the rules live in; when omitted it is the bounding
    box of the tells' probe rects, padded by 10 px.

    Returns (ruleset, errors): the ruleset is None when no
    tell compiled. The caller hands it to compile_rule_set
    (which still does the final validation) before starting a
    ReflexSession.
    """
    tells = []
    if isinstance(table, dict):
        tells = [t for t in (table.get("tells") or [])
                 if isinstance(t, dict)]
    errors = []
    rects = []
    for tell in tells:
        for feature in (tell.get("features") or []):
            if not isinstance(feature, dict):
                continue
            if feature.get("kind") in ("probe", "diff") and \
                    feature.get("rect"):
                try:
                    rects.append([int(v) for v in feature["rect"]])
                except (TypeError, ValueError):
                    pass
    # The screen-space box the rules live in: the bounding box
    # of the tells' probe rects, padded by 10 px (or the caller's
    # roi). The ENGINE reads ROI-cropped frames, so its frame
    # space starts at the box's top-left — the rule rects are
    # rebased by the box origin below, and the ruleset's roi is
    # the frame-space [0, 0, w, h] (the dino/clicker shape);
    # "screen_roi" carries the screen-space box for the session's
    # capture region.
    if roi is None:
        if not rects:
            return None, ["no tell has a probe rect to build "
                          "a region from"]
        box = [max(0, min(r[0] for r in rects) - 10),
               max(0, min(r[1] for r in rects) - 10),
               max(r[2] for r in rects) + 10,
               max(r[3] for r in rects) + 10]
    else:
        try:
            box = [int(v) for v in roi]
        except (TypeError, ValueError):
            return None, ["the region must be [x0, y0, x1, y1]"]
    frame_roi = [0, 0, box[2] - box[0], box[3] - box[1]]
    rules = []
    for tell in tells:
        tell_id = str(tell.get("id") or "").strip()
        if not tell_id:
            errors.append("a tell with no id cannot run")
            continue
        trigger = None
        for feature in (tell.get("features") or []):
            if not isinstance(feature, dict):
                continue
            if feature.get("kind") not in ("probe", "diff"):
                continue
            rect = feature.get("rect")
            op = feature.get("op") or "dark_pixels_gt"
            if not rect or op not in PROBE_OPS:
                continue
            try:
                rel = [int(v) for v in rect]
                trigger = {"kind": feature["kind"],
                           "rect": [rel[0] - box[0], rel[1] - box[1],
                                    rel[2] - box[0], rel[3] - box[1]],
                           "op": op,
                           "value": feature.get("value", 12)}
            except (TypeError, ValueError):
                trigger = None
            break
        if trigger is None:
            errors.append(
                f"tell {tell_id!r} has no probe/diff feature to "
                "trigger on — practise it with a probe feature first")
            continue
        response = tell.get("response") or {}
        action = response.get("action") or {}
        if not isinstance(action, dict) or not action.get("kind"):
            errors.append(
                f"tell {tell_id!r} has no response action to run")
            continue
        rule = {
            "id": tell_id,
            "tell_id": tell_id,
            "state": "hunting",
            "trigger": trigger,
            "action": {**action,
                       "rung": response.get("rung") or "scancode"},
            "cooldown_ms": 150,
            "on_fire": {"state": "hunting"},
        }
        rules.append(rule)
    if not rules:
        return None, errors or ["no tell compiled into a rule"]
    return {
        "version": "table-%s" % (table.get("version") or 1),
        "roi": frame_roi,
        "screen_roi": box,
        "initial_state": "hunting",
        "rules": rules,
    }, errors


# ---------------------------------------------------------------------------
# Actuators — the hub, called directly (R-DISP). The reflex loop
# never goes through tools.execute() / the funnel.
# ---------------------------------------------------------------------------

class HubActuator:
    """The real actuator: SendInput hub calls at the remembered
    rung. Every method returns True only when Windows accepted
    the event; False anywhere else (the hub's own contract), so
    a failed dispatch is a failed dispatch, never a silent
    success. Key-down/up pairs are failsafe-registered so a
    stuck key is visible to the failsafe surface.
    """

    def _hub(self):
        from . import cursor_input
        return cursor_input

    def press(self, key, rung="scancode", vk=None, scan=None) -> bool:
        hub = self._hub()
        vk = int(vk) if vk is not None else key_vk(key)
        if rung == "scancode":
            code = int(scan) if scan is not None \
                else hub._scan_for_vk(vk) if vk is not None else 0
            if not code:
                return False
            return bool(hub._sendinput_scancode(code)
                        and hub._sendinput_scancode(code, key_up=True))
        if vk is None:
            return False
        return bool(hub._sendinput_key(vk)
                    and hub._sendinput_key(vk, key_up=True))

    def click(self, x, y, button="left") -> bool:
        hub = self._hub()
        return bool(hub._sendinput_move(int(x), int(y))
                    and hub._sendinput_click(button, 1))

    def move(self, x, y) -> bool:
        return bool(self._hub()._sendinput_move(int(x), int(y)))

    def scroll(self, dx=0, dy=0) -> bool:
        return bool(self._hub()._sendinput_scroll(int(dx), int(dy)))

    def hold_down(self, key, rung="scancode", vk=None, scan=None) -> bool:
        hub = self._hub()
        vk = int(vk) if vk is not None else key_vk(key)
        if rung == "scancode":
            code = int(scan) if scan is not None \
                else hub._scan_for_vk(vk) if vk is not None else 0
            if not code:
                return False
            ok = bool(hub._sendinput_scancode(code))
        else:
            if vk is None:
                return False
            ok = bool(hub._sendinput_key(vk))
        if ok:
            hub._note_input_pressed("key", str(key))
        return ok

    def release(self, key, rung="scancode", vk=None, scan=None) -> bool:
        hub = self._hub()
        vk = int(vk) if vk is not None else key_vk(key)
        if rung == "scancode":
            code = int(scan) if scan is not None \
                else hub._scan_for_vk(vk) if vk is not None else 0
            if not code:
                return False
            ok = bool(hub._sendinput_scancode(code, key_up=True))
        else:
            if vk is None:
                return False
            ok = bool(hub._sendinput_key(vk, key_up=True))
        hub._note_input_released("key", str(key))
        return ok


class BackendActuator:
    """The macOS actuator (M3, Mac catch-up): the same method
    shape as HubActuator, dispatching directly through the
    serving darwin backend (never through tools/funnel —
    R-DISP, per-iteration gating would blow the step budget).
    Every method returns True only on the backend's success
    receipt ("Pressed hotkey: " / "Clicked at (" /
    "Double-clicked at (" / "Moved cursor to (" /
    "Scrolled " / "Holding " / "Released "); False when no
    darwin backend serves or the receipt says otherwise.
    ``rung``/``vk``/``scan`` are accepted for the shared shape
    and ignored: on macOS the keycode IS the physical key, so
    there is no separate scan-code rung to select. A hold is
    NOT failsafe-registered here (the failsafe's release path
    is SendInput-keyed); the session's end() releases holds
    through this actuator, and the cross-call watchdog cap in
    control_input is the rescue for holds made through the
    tools. Never raises."""

    def _backend(self):
        try:
            from ..platform import get_backend as _get_backend

            backend = _get_backend()
        except Exception:  # noqa: BLE001 — no backend here
            return None
        if backend is None or getattr(backend, "name", "") != "darwin":
            return None
        return backend

    def _receipt_ok(self, receipt, prefixes):
        text = str(receipt or "")
        return any(text.startswith(p) for p in prefixes)

    def press(self, key, rung="scancode", vk=None, scan=None) -> bool:
        backend = self._backend()
        if backend is None:
            return False
        try:
            receipt = backend.press_hotkey(str(key))
        except Exception:  # noqa: BLE001 — backend failure: False
            return False
        return self._receipt_ok(receipt, ("Pressed hotkey: ",))

    def click(self, x, y, button="left") -> bool:
        backend = self._backend()
        if backend is None:
            return False
        try:
            receipt = backend.click_cursor(
                str(button or "left"), count=1, x=int(x), y=int(y))
        except Exception:  # noqa: BLE001 — backend failure: False
            return False
        return self._receipt_ok(
            receipt, ("Clicked at (", "Double-clicked at ("))

    def move(self, x, y) -> bool:
        backend = self._backend()
        if backend is None:
            return False
        try:
            receipt = backend.move_cursor(x=int(x), y=int(y))
        except Exception:  # noqa: BLE001 — backend failure: False
            return False
        return self._receipt_ok(receipt, ("Moved cursor to (",))

    def scroll(self, dx=0, dy=0) -> bool:
        backend = self._backend()
        if backend is None:
            return False
        try:
            # Vertical first (the reflex rules scroll
            # vertically); a horizontal component scrolls
            # after it, and the call fails if either fails.
            if dy:
                receipt = backend.scroll_cursor(int(dy))
                if not self._receipt_ok(receipt, ("Scrolled ",)):
                    return False
            if dx:
                receipt = backend.scroll_cursor(
                    int(dx), horizontal=True)
                if not self._receipt_ok(receipt, ("Scrolled ",)):
                    return False
            return True
        except Exception:  # noqa: BLE001 — backend failure: False
            return False

    def hold_down(self, key, rung="scancode", vk=None, scan=None) -> bool:
        backend = self._backend()
        if backend is None:
            return False
        try:
            receipt = backend.hold_key(str(key))
        except Exception:  # noqa: BLE001 — backend failure: False
            return False
        return self._receipt_ok(receipt, ("Holding ",))

    def release(self, key, rung="scancode", vk=None, scan=None) -> bool:
        backend = self._backend()
        if backend is None:
            return False
        try:
            receipt = backend.release_key(str(key))
        except Exception:  # noqa: BLE001 — backend failure: False
            return False
        return self._receipt_ok(receipt, ("Released ",))


def default_actuator():
    """The production actuator for this host: BackendActuator
    when a darwin backend serves, else HubActuator (Windows /
    Linux behaviour byte-identical — the hub's own contract
    already returns False off Windows). Reflex callers use
    this instead of constructing HubActuator directly."""
    try:
        from ..platform import get_backend as _get_backend

        backend = _get_backend()
    except Exception:  # noqa: BLE001 — no backend here
        backend = None
    if backend is not None and getattr(backend, "name", "") == "darwin":
        return BackendActuator()
    return HubActuator()


class NullActuator:
    """Headless actuator: records every call, sends nothing.
    The tests drive the engine through this."""

    def __init__(self):
        self.calls = []

    def press(self, key, rung="scancode", vk=None, scan=None) -> bool:
        self.calls.append(("press", key, rung))
        return True

    def click(self, x, y, button="left") -> bool:
        self.calls.append(("click", x, y, button))
        return True

    def move(self, x, y) -> bool:
        self.calls.append(("move", x, y))
        return True

    def scroll(self, dx=0, dy=0) -> bool:
        self.calls.append(("scroll", dx, dy))
        return True

    def hold_down(self, key, rung="scancode", vk=None, scan=None) -> bool:
        self.calls.append(("hold_down", key, rung))
        return True

    def release(self, key, rung="scancode", vk=None, scan=None) -> bool:
        self.calls.append(("release", key, rung))
        return True


# ---------------------------------------------------------------------------
# The reflex engine
# ---------------------------------------------------------------------------

class ReflexEngine:
    """One reflex run. Owns the per-iteration loop (§4c–§4h).

    ``frame_source`` is a callable returning a latest_frame-style
    dict ({"ok", "frame", "timestamp", ...}) or a bare numpy
    array. ``actuator`` sends input (HubActuator on Windows,
    NullActuator headless). ``stop_check`` is read every
    iteration; ``identity_check`` returns the foreground
    (hwnd, title) or None when the loop should not check.
    ``on_escalate`` is called once with (reason, evidence) when
    the loop pauses. The audit trail is buffered in RAM
    (``self.audit``); nothing is written to disk per iteration.
    """

    def __init__(self, ruleset, *, frame_source, actuator=None,
                 stop_check=None, identity_check=None,
                 on_escalate=None, clock=None, frame_interval_ms=16.7,
                 expected_identity=None):
        self.ruleset = ruleset
        self.version = ruleset.get("version", "rules-1")
        self.roi = list(ruleset.get("roi") or [0, 0, 0, 0])
        self._frame_source = frame_source
        self.actuator = actuator or NullActuator()
        self._stop_check = stop_check or (lambda: False)
        self._identity_check = identity_check
        self._on_escalate = on_escalate
        self._clock = clock or time.monotonic
        self.frame_interval_ms = float(frame_interval_ms)
        self.state = ruleset.get("initial_state")
        self._state_entered_at = self._clock()
        self._state_entered_iter = 0
        self.iteration = 0
        self.outcome = "running"
        self.escalation = None
        self._prev_frame = None
        self._prev_readings = {}
        self._last_fired = {}
        self._fire_counts = {}
        self._trigger_armed = {}
        self._stimulus_at = {}
        self._holds = {}
        self._pending_verify = []
        self._fired_since_change = set()
        self._unverified_streak = 0
        self._misses = 0
        self._pending_ruleset = None
        self.audit = []
        self.records = []
        self.rungs_used = set()  # (ladder_action, rung) actually fired
        self._expected_identity = expected_identity
        self._identity_seen = False
        try:
            from ..voice.live_latency import ReflexTimings
            self.timings = ReflexTimings()
        except Exception:  # noqa: BLE001 — timings never break the loop
            self.timings = None
        # Phase 22 (§4c/§5.2): the attempt ledger — one entry
        # per reflex action, attributed to its tell. Same
        # never-breaks-the-loop import shape as the timings.
        try:
            from ..voice.live_latency import AttemptLedger
            self.attempts = AttemptLedger()
        except Exception:  # noqa: BLE001 — ledger never breaks loop
            self.attempts = None
        self._attempt_seq = 0
        self._attempt_by_iter: dict = {}
        self._last_fire: dict | None = None

    # -- rule hand-down (atomic between iterations, §4d) --------
    def hand_down(self, ruleset) -> None:
        """Stage a new versioned rule set; applied at the start
        of the next iteration, never mid-iteration."""
        self._pending_ruleset = ruleset

    def _apply_pending(self) -> None:
        if self._pending_ruleset is None:
            return
        self.ruleset = self._pending_ruleset
        self._pending_ruleset = None
        self.version = self.ruleset.get("version", "rules-1")
        self.roi = list(self.ruleset.get("roi") or self.roi)
        self.state = self.ruleset.get("initial_state", self.state)
        self._state_entered_at = self._clock()
        self._state_entered_iter = self.iteration
        self._fire_counts = {}
        self._trigger_armed = {}
        self._prev_frame = None
        self._prev_readings = {}
        self._pending_verify = []
        self._fired_since_change = set()

    # -- holds -----------------------------------------------------
    def _release_all_holds(self, reason: str) -> list:
        released = []
        for key, hold in list(self._holds.items()):
            try:
                self.actuator.release(
                    key, hold.get("rung", "scancode"),
                    vk=hold.get("vk"), scan=hold.get("scan"))
            except Exception:  # noqa: BLE001 — release is best-effort
                pass
            released.append(key)
            self.audit.append({"event": "hold_released",
                               "key": key, "reason": reason,
                               "rule_id": hold.get("rule_id"),
                               "at": self._clock()})
        self._holds = {}
        return released

    def _advance_holds(self, readings, now: float, frame=None) -> None:
        """Exit any hold whose condition is met (probe, timer,
        hard timeout). Runs every iteration; a hold is never
        left held while the loop waits."""
        for key, hold in list(self._holds.items()):
            exit_spec = hold.get("exit") or {}
            release = False
            if now - hold["entered_at"] >= hold["hard_timeout_ms"] / 1000.0:
                release = True
                hold["exit_reason"] = "hard_timeout"
            elif exit_spec.get("after_ms") is not None and \
                    (now - hold["entered_at"]) * 1000.0 >= float(
                        exit_spec["after_ms"]):
                release = True
                hold["exit_reason"] = "after_ms"
            elif exit_spec.get("probe"):
                probe = exit_spec["probe"]
                value = readings.get(probe.get("id") or "exit")
                if value is None and frame is not None:
                    value = probe_read(
                        frame, probe.get("rect"),
                        probe.get("kind", "dark_pixels"))
                if value is not None and _eval_op(
                        probe.get("op"), value, probe.get("value")):
                    release = True
                    hold["exit_reason"] = "probe"
            if release:
                try:
                    self.actuator.release(
                        key, hold.get("rung", "scancode"),
                        vk=hold.get("vk"), scan=hold.get("scan"))
                except Exception:  # noqa: BLE001
                    pass
                self.audit.append({"event": "hold_released",
                                   "key": key,
                                   "reason": hold.get("exit_reason"),
                                   "rule_id": hold.get("rule_id"),
                                   "at": now})
                del self._holds[key]

    # -- escalation ------------------------------------------------
    def _escalate(self, reason: str, evidence: dict) -> None:
        if self.outcome != "running":
            return
        self._release_all_holds("escalate:%s" % reason)
        self.outcome = "paused"
        self.escalation = {"reason": reason, "evidence": evidence,
                           "iteration": self.iteration}
        if self._on_escalate is not None:
            try:
                self._on_escalate(reason, evidence)
            except Exception:  # noqa: BLE001 — escalation delivery
                pass  # never breaks the halt

    def request_stop(self) -> None:
        """External stop (the stop word arrived via the slow tier):
        the next step() halts within one iteration."""
        self._stop_requested = True

    # -- one iteration (§4c, in order) ---------------------------
    def step(self) -> dict:
        t0 = self._clock()
        self._apply_pending()
        record = {"iter": self.iteration, "capture_ms": 0.0,
                  "diff_ms": 0.0, "read_ms": 0.0, "match_ms": 0.0,
                  "act_ms": 0.0, "step_ms": 0.0, "rule_id": None,
                  "action": None, "verified": None, "reused": False,
                  "frame_ts": None, "reaction_ms": None,
                  "rules_version": self.version,
                  # Phase 22 (§4c): the attempt the action
                  # belongs to, and the tell that caused it.
                  "tell_id": None, "attempt_id": None,
                  "t_stimulus_ms": None, "t_dispatch_ms": None,
                  "t_effect_ms": None,
                  "outcome": "running"}
        # 0. Stop, every iteration (R-STOP). A broken stop check
        # fails closed: an exception halts the loop.
        try:
            stopped = bool(self._stop_check()) or \
                bool(getattr(self, "_stop_requested", False))
        except Exception:  # noqa: BLE001
            stopped = True
            record["outcome"] = "stopped_stop_check_broken"
        if stopped:
            self._release_all_holds("stop")
            self.outcome = "stopped"
            record["outcome"] = "stopped"
            record["step_ms"] = (self._clock() - t0) * 1000.0
            self._finish_record(record)
            return record
        # 1. Frame from the pump.
        t_cap = self._clock()
        got = self._frame_source()
        record["capture_ms"] = (self._clock() - t_cap) * 1000.0
        frame, frame_ts = self._normalise_frame(got)
        if frame is not None and frame_ts is not None:
            age_ms = (self._clock() - frame_ts) * 1000.0
            age_cap = max(MAX_FRAME_AGE_MS,
                          30.0 * self.frame_interval_ms)
            if age_ms > age_cap or age_ms < -1000.0:
                frame = None
                record["stale_frame_age_ms"] = age_ms
        if frame is None:
            self._misses += 1
            record["outcome"] = "frame_miss"
            if self._misses >= MAX_FRAME_MISSES:
                self._escalate("capture_failed", {
                    "misses": self._misses,
                    "reason": (got or {}).get("reason", "")
                    if isinstance(got, dict) else ""})
                record["outcome"] = "paused_capture_failed"
            elif "stale_frame_age_ms" in record:
                record["outcome"] = "frame_stale"
            record["step_ms"] = (self._clock() - t0) * 1000.0
            self._finish_record(record)
            return record
        self._misses = 0
        record["frame_ts"] = frame_ts
        # 2. Foreground identity (no pixels): a changed window
        # pauses the loop instead of clicking into a new window.
        if self._identity_check is not None:
            try:
                identity = self._identity_check()
            except Exception:  # noqa: BLE001
                identity = None
            if identity is not None:
                if not self._identity_seen:
                    if self._expected_identity is None:
                        self._expected_identity = identity
                    self._identity_seen = True
                if identity != self._expected_identity:
                    self._escalate("foreground_changed", {
                        "expected": self._expected_identity,
                        "seen": identity})
                    record["outcome"] = "paused_foreground_changed"
                    record["step_ms"] = (self._clock() - t0) * 1000.0
                    self._finish_record(record)
                    return record
        # 3. Diff gate (ROI only).
        t_diff = self._clock()
        reused = False
        changed_fraction = 1.0
        if self._prev_frame is not None:
            changed_fraction, _rect, _mean = roi_diff(
                self._prev_frame, frame)
            reused = changed_fraction == 0.0
        record["diff_ms"] = (self._clock() - t_diff) * 1000.0
        record["reused"] = reused
        if not reused:
            self._fired_since_change = set()
        # 4. Probe reads + template matches (only what changed).
        t_read = self._clock()
        readings = {}
        match_pos = {}
        if reused:
            readings = dict(self._prev_readings)
        else:
            for rule in self.ruleset.get("rules", []):
                if rule.get("state") is not None and \
                        rule.get("state") != self.state:
                    continue
                trigger = rule.get("trigger") or {}
                if trigger.get("kind") == "probe":
                    rid = rule["id"]
                    readings[rid] = probe_read(
                        frame, trigger.get("rect"),
                        "mean" if (trigger.get("op") or "")
                        .startswith("mean") else "dark_pixels")
                elif trigger.get("kind") == "diff":
                    rect = trigger.get("rect")
                    clipped = _clip_rect(rect, frame.shape[1],
                                         frame.shape[0]) \
                        if rect else None
                    if clipped is not None and \
                            self._prev_frame is not None:
                        sub_prev = self._prev_frame[
                            clipped[1]:clipped[3],
                            clipped[0]:clipped[2]]
                        sub_cur = frame[clipped[1]:clipped[3],
                                        clipped[0]:clipped[2]]
                        frac, _r, _m = roi_diff(sub_prev, sub_cur)
                        readings[rule["id"]] = frac
                    else:
                        readings[rule["id"]] = 1.0
            self._prev_readings = dict(readings)
        record["read_ms"] = (self._clock() - t_read) * 1000.0
        # 5. Template match — only in the strip, only when the
        # diff gate says the strip changed (R-TMPL).
        t_match = self._clock()
        for rule in self.ruleset.get("rules", []):
            if rule.get("state") is not None and \
                    rule.get("state") != self.state:
                continue
            trigger = rule.get("trigger") or {}
            if trigger.get("kind") != "template":
                continue
            strip = trigger.get("strip")
            strip_changed = True
            if self._prev_frame is not None and strip:
                clipped = _clip_rect(strip, frame.shape[1],
                                     frame.shape[0])
                if clipped:
                    frac, _r, _m = roi_diff(
                        self._prev_frame[clipped[1]:clipped[3],
                                         clipped[0]:clipped[2]],
                        frame[clipped[1]:clipped[3],
                              clipped[0]:clipped[2]])
                    strip_changed = frac > 0.0
            if not strip_changed and not reused:
                continue
            if reused:
                continue
            found = template_match_ssd(
                frame, trigger.get("template"), strip)
            if found is not None:
                match_pos[rule["id"]] = found
        record["match_ms"] = (self._clock() - t_match) * 1000.0
        # 6. Async verify bookkeeping: check pending predicted
        # effects on this frame (rides the diff already done).
        self._check_verifies(frame, changed_fraction)
        # 7. Hold lifecycle + state-machine advance.
        self._advance_holds(readings, self._clock(), frame)
        try:
            stopped = bool(self._stop_check()) or \
                bool(getattr(self, "_stop_requested", False))
        except Exception:
            stopped = True
        if stopped:
            self._release_all_holds("stop")
            self.outcome = "stopped"
            record["outcome"] = "stopped"
            record["step_ms"] = (self._clock() - t0) * 1000.0
            self._prev_frame = frame
            self.iteration += 1
            self._finish_record(record)
            return record
        # 8. Rule match: first matching rule in the current
        # state fires, then the engine moves to the next frame.
        t_act = self._clock()
        fired = self._match_and_act(readings, match_pos, frame,
                                    frame_ts, t0)
        record["act_ms"] = (self._clock() - t_act) * 1000.0
        if fired is not None:
            record["rule_id"], record["action"], reaction, ok = fired
            record["reaction_ms"] = reaction
            # A failed dispatch is recorded as a failure, never
            # as a pending verification.
            record["verified"] = "pending" if ok else None
            # Phase 22 (§4c): attribute the action to its tell
            # and write one ledger entry. A failed dispatch is
            # a "miss"; a dispatch whose effect is not yet
            # verified is "unverified", never a success.
            fire = self._last_fire or {}
            record["tell_id"] = fire.get("tell_id")
            self._attempt_seq += 1
            record["attempt_id"] = self._attempt_seq
            record["t_stimulus_ms"] = fire.get("t_stimulus_ms")
            record["t_dispatch_ms"] = fire.get("t_dispatch_ms")
            self._attempt_by_iter[self.iteration] = \
                self._attempt_seq
            if self.attempts is not None:
                try:
                    self.attempts.record_attempt(
                        attempt_id=self._attempt_seq,
                        round_id=getattr(self, "round_id", None),
                        rule_id=record["rule_id"],
                        tell_id=record["tell_id"],
                        table_version=getattr(
                            self, "table_version", None),
                        t_stimulus_ms=record["t_stimulus_ms"],
                        t_dispatch_ms=record["t_dispatch_ms"],
                        reaction_ms=reaction,
                        outcome=("miss" if not ok else "unverified"),
                        rule_version=self.version)
                except Exception:  # noqa: BLE001 — ledger never
                    pass  # breaks the loop
        self._prev_frame = frame
        self.iteration += 1
        record["step_ms"] = (self._clock() - t0) * 1000.0
        record["outcome"] = self.outcome
        self._finish_record(record)
        return record

    def _normalise_frame(self, got):
        if got is None:
            return None, None
        if isinstance(got, np.ndarray):
            frame, ts = got, self._clock()
        elif isinstance(got, dict):
            if not got.get("ok", True):
                return None, None
            if got.get("frame") is None:
                return None, None
            frame = np.asarray(got.get("frame"))
            ts = got.get("timestamp")
            if ts is None:
                ts = self._clock()
            elif _finite_number(ts) is None:
                return None, None
            else:
                ts = float(ts)
        else:
            return None, None
        if frame.ndim not in (2, 3) or frame.size == 0 or \
                frame.shape[0] < 1 or frame.shape[1] < 1:
            return None, None
        if frame.dtype.kind == "f" and \
                not bool(np.isfinite(frame).all()):
            return None, None
        return frame, ts

    def _check_verifies(self, frame, _changed_fraction) -> None:
        """Check pending predicted effects on a later frame.
        A verdict lands here; the acting iteration's record is
        updated in place, and the brain loop reads the streak."""
        still = []
        for pending in self._pending_verify:
            if self.iteration - pending["iter"] < \
                    pending.get("settle_frames", 1):
                still.append(pending)
                continue
            verify = pending["verify"]
            rect = verify.get("rect")
            op = verify.get("op")
            if op == "changed":
                clipped = _clip_rect(rect, frame.shape[1],
                                     frame.shape[0])
                baseline = pending.get("baseline")
                if clipped is None:
                    value = None
                elif baseline is not None:
                    current = frame[clipped[1]:clipped[3],
                                    clipped[0]:clipped[2]]
                    if current.shape != baseline.shape:
                        value = None
                    else:
                        frac, _r, _m = roi_diff(baseline, current)
                        value = frac
                elif self._prev_frame is None:
                    value = None
                else:
                    frac, _r, _m = roi_diff(
                        self._prev_frame[clipped[1]:clipped[3],
                                         clipped[0]:clipped[2]],
                        frame[clipped[1]:clipped[3],
                              clipped[0]:clipped[2]])
                    value = frac
                ok = value is not None and value > float(
                    verify.get("value", VERIFY_CHANGED_FRACTION))
            else:
                value = probe_read(
                    frame, rect,
                    "mean" if (op or "").startswith("mean")
                    else "dark_pixels")
                ok = _eval_op(op, value, verify.get("value"))
            verdict = "yes" if ok else "no"
            for rec in self.records:
                if rec.get("iter") == pending["iter"]:
                    rec["verified"] = verdict
                    # Phase 22 (§4c): stamp the effect time on
                    # the acting iteration's record.
                    rec["t_effect_ms"] = float(self._clock()) * 1000.0
                    break
            if self.timings is not None:
                try:
                    self.timings.update_verification(
                        pending["iter"], verdict)
                except AttributeError:
                    pass
            # Phase 22 (§4c): the verdict re-derives the ledger
            # entry's outcome (hit/miss); late/early need the
            # tell's window, which the review applies later
            # (AttemptLedger.apply_windows).
            attempt_id = self._attempt_by_iter.get(pending["iter"])
            if attempt_id is not None and self.attempts is not None:
                try:
                    self.attempts.update_verification(
                        attempt_id, verified=ok,
                        t_effect_ms=float(self._clock()) * 1000.0)
                except Exception:  # noqa: BLE001 — ledger never
                    pass  # breaks the loop
            self.audit.append({"event": "verify",
                               "rule_id": pending["rule_id"],
                               "verdict": verdict,
                               "iter": pending["iter"],
                               "at": self._clock()})
            if ok:
                self._unverified_streak = 0
            else:
                self._unverified_streak += 1
                if self._unverified_streak >= MAX_UNVERIFIED_STREAK:
                    self._escalate("unverified_x3", {
                        "streak": self._unverified_streak,
                        "rule_id": pending["rule_id"]})
        self._pending_verify = still

    def _match_and_act(self, readings, match_pos, frame, frame_ts, t0):
        # An escalation mid-step (e.g. async verify in this same
        # step) means no further action this iteration.
        if self.outcome != "running":
            return None
        now = self._clock()
        for rule in self.ruleset.get("rules", []):
            if rule.get("state") is not None and \
                    rule.get("state") != self.state:
                continue
            rid = rule["id"]
            trigger = rule.get("trigger") or {}
            kind = trigger.get("kind")
            matched = False
            if kind == "probe":
                value = readings.get(rid)
                if value is not None and _eval_op(
                        trigger.get("op"), value, trigger.get("value")):
                    matched = True
            elif kind == "diff":
                value = readings.get(rid)
                if value is not None and value > float(
                        trigger.get("value", 0.02)):
                    matched = True
            elif kind == "template":
                found = match_pos.get(rid)
                if found is not None and _eval_op(
                        trigger.get("op") or "score_lt",
                        found[2], trigger.get("value")):
                    matched = True
            elif kind == "timer":
                age_ms = (now - self._state_entered_at) * 1000.0
                if age_ms >= float(trigger.get("after_ms", 0)):
                    matched = True
            if not matched:
                self._trigger_armed[rid] = False
                continue
            if kind != "timer" and \
                    rid in self._fired_since_change:
                continue
            # Stimulus stamp: first frame the trigger crosses.
            if not self._trigger_armed.get(rid):
                self._trigger_armed[rid] = True
                self._stimulus_at[rid] = frame_ts if frame_ts \
                    is not None else now
            last = self._last_fired.get(rid)
            if last is not None and \
                    (now - last) * 1000.0 < rule.get("cooldown_ms", 0):
                continue
            max_repeats = rule.get("max_repeats")
            if max_repeats is not None and \
                    self._fire_counts.get(rid, 0) >= int(max_repeats):
                continue
            action = rule.get("action") or {}
            if kind != "timer":
                self._fired_since_change.add(rid)
            ok = self._do_action(rule, action, match_pos, frame)
            self._last_fired[rid] = now
            self._fire_counts[rid] = \
                self._fire_counts.get(rid, 0) + 1
            reaction = None
            if ok:
                if action.get("kind") != "noop":
                    self.rungs_used.add((
                        _ACTION_LADDER_ACTION.get(
                            action.get("kind"), "hotkey"),
                        action.get("rung", "scancode")))
                # A noop sends no input, so it has no reaction
                # latency — only a real dispatch measures one.
                stimulus = self._stimulus_at.get(rid)
                if stimulus is not None and \
                        action.get("kind") != "noop":
                    reaction = (now - stimulus) * 1000.0
                self.audit.append({
                    "event": "action", "rule_id": rid,
                    "action": dict(action),
                    "rung": action.get("rung"),
                    "frame_ts": frame_ts, "at": now,
                    "reaction_ms": reaction})
                verify = rule.get("verify") or {}
                if verify:
                    clipped = _clip_rect(
                        verify.get("rect"), frame.shape[1],
                        frame.shape[0])
                    baseline = None
                    if clipped is not None:
                        baseline = frame[
                            clipped[1]:clipped[3],
                            clipped[0]:clipped[2]].copy()
                    settle = verify.get("settle_frames", 1)
                    if isinstance(settle, bool) or \
                            not isinstance(settle, int):
                        settle = 1
                    self._pending_verify.append({
                        "rule_id": rid, "iter": self.iteration,
                        "verify": verify,
                        "baseline": baseline,
                        "settle_frames": max(
                            1, min(MAX_SETTLE_FRAMES, settle))})
                on_fire = rule.get("on_fire") or {}
                if on_fire.get("state"):
                    self.state = on_fire["state"]
                    self._state_entered_at = now
                    self._state_entered_iter = self.iteration
                    self._fire_counts = {}
            else:
                self.audit.append({
                    "event": "action_failed", "rule_id": rid,
                    "action": dict(action),
                    "rung": action.get("rung"),
                    "frame_ts": frame_ts, "at": now})
            # Phase 22 (§4c): stash the fire for step() — the
            # tell that caused it and both monotonic stamps the
            # ledger's reaction is computed from (D-L1). A rule
            # names its tell with "tell_id"; without one the
            # rule id is the tell (the Phase 12 rule sets have
            # one rule per tell).
            stimulus = self._stimulus_at.get(rid)
            self._last_fire = {
                "rule_id": rid,
                "tell_id": rule.get("tell_id") or rid,
                "t_stimulus_ms": (None if stimulus is None
                                  else float(stimulus) * 1000.0),
                "t_dispatch_ms": float(now) * 1000.0,
                "ok": bool(ok)}
            return (rid, action.get("kind"), reaction, ok)
        return None

    def _do_action(self, rule, action, match_pos, frame) -> bool:
        kind = action.get("kind")
        if kind == "noop":
            return True  # state transition only, no input sent
        rung = action.get("rung", "scancode")
        try:
            if kind == "press":
                return bool(self.actuator.press(
                    action.get("key"), rung,
                    vk=action.get("vk"), scan=action.get("scan")))
            if kind == "click":
                x, y = action.get("x"), action.get("y")
                if (x, y) == ("match", "match"):
                    found = match_pos.get(rule["id"])
                    if found is None:
                        return False
                    tpl = (rule.get("trigger") or {}).get("template")
                    th, tw = (np.asarray(tpl).shape[:2]
                              if tpl is not None else (0, 0))
                    x = found[0] + tw // 2
                    y = found[1] + th // 2
                return bool(self.actuator.click(
                    int(x), int(y), action.get("button", "left")))
            if kind == "move":
                return bool(self.actuator.move(int(action.get("x", 0)),
                                               int(action.get("y", 0))))
            if kind == "scroll":
                return bool(self.actuator.scroll(
                    int(action.get("dx", 0)), int(action.get("dy", 0))))
            if kind == "hold":
                key = action.get("key")
                ok = bool(self.actuator.hold_down(
                    key, rung, vk=action.get("vk"),
                    scan=action.get("scan")))
                if ok:
                    self._holds[key] = {
                        "rung": rung, "vk": action.get("vk"),
                        "scan": action.get("scan"),
                        "entered_at": self._clock(),
                        "entered_iter": self.iteration,
                        "exit": dict(action.get("exit") or {}),
                        "hard_timeout_ms": float(action.get(
                            "hard_timeout_ms", MAX_HOLD_S * 1000)),
                        "rule_id": rule["id"]}
                return ok
            if kind == "release":
                return bool(self.actuator.release(
                    action.get("key"), rung,
                    vk=action.get("vk"), scan=action.get("scan")))
        except Exception:  # noqa: BLE001 — a failed dispatch is
            return False  # a failed dispatch, never a crash
        return False

    def _finish_record(self, record) -> None:
        self.records.append(record)
        if self.timings is not None:
            try:
                self.timings.record(record)
            except Exception:  # noqa: BLE001
                pass

    # -- run --------------------------------------------------------
    def run(self, max_iterations: int | None = None) -> dict:
        """Run until stopped, paused, or the iteration bound.
        Returns the run report (outcome, timings summary, audit).
        """
        if max_iterations is not None and (
                isinstance(max_iterations, bool)
                or not isinstance(max_iterations, int)
                or max_iterations < 0):
            max_iterations = 0
        while self.outcome == "running":
            if max_iterations is not None and \
                    self.iteration >= max_iterations:
                self.outcome = "bounded"
                break
            self.step()
        return self.report()

    def report(self) -> dict:
        summary = None
        if self.timings is not None:
            try:
                summary = self.timings.summary()
            except Exception:  # noqa: BLE001
                summary = None
        return {
            "outcome": self.outcome,
            "escalation": self.escalation,
            "iterations": self.iteration,
            "state": self.state,
            "rules_version": self.version,
            "holds_open": sorted(self._holds),
            "unverified_streak": self._unverified_streak,
            "timings": summary,
            # Phase 22 (§4c): the attempt ledger, read by the
            # review cycle, the distribution report and the proof.
            "attempt_ledger": (
                self.attempts.summary() if self.attempts is not None
                else None),
            "audit": list(self.audit),
        }


# ---------------------------------------------------------------------------
# Session runner — owns the capture loop (§4b) and the rung memory
# ---------------------------------------------------------------------------

def check_run_allowed(title: str = "", *, competitive: bool = False,
                      anti_cheat: bool = False, pid=None, probes=None):
    """Pre-flight wrapper for a reflex run: failsafe, password,
    UIPI, anti-cheat wall (input_ladder.preflight). Returns
    (refusal, notes); refusal is None when the run may start.
    Anti-cheat titles refuse before any input is sent (§7)."""
    try:
        from .input_ladder import preflight
    except Exception as exc:  # noqa: BLE001
        return ("Could not run the input pre-flight: %s" % exc, [])
    return preflight("hotkey", title=title, competitive=competitive,
                     anti_cheat=anti_cheat, pid=pid, _probes=probes)


class ReflexSession:
    """One reflex session: guard + pre-flight + capture loop +
    engine, with the loop stopped on EVERY exit path (§4b).

    ``capture_fns`` injects (start_capture, latest_frame,
    stop_capture) for headless tests; production passes the real
    ones from screen_capture. ``rung_memory`` is read ONCE at
    session start into RAM (the engine's rung table) and written
    back only at session end, for rungs that changed (I9).
    ``region`` is the SCREEN rect to capture; the rule set's
    own roi is the FRAME rect the engine probes against (the
    two coincide only when the ROI sits at the screen origin).
    When ``region`` is None the rule set's roi is used as the
    capture region, the Phase 12 headless shape.
    """

    def __init__(self, raw_ruleset, *, app: str = "", monitor: int = 1,
                 target_fps: int = 60, title: str = "",
                 competitive: bool = False, anti_cheat: bool = False,
                 rung_memory=None, actuator=None, stop_check=None,
                 identity_check=None, on_escalate=None,
                 capture_fns=None, guard=None, preflight=None,
                 clock=None, region=None):
        self.raw_ruleset = raw_ruleset
        self.region = region
        self.app = app
        self.monitor = monitor
        self.target_fps = int(target_fps)
        self.title = title
        self.competitive = competitive
        self.anti_cheat = anti_cheat
        self.rung_memory = rung_memory
        self.actuator = actuator
        self._stop_check = stop_check
        self._identity_check = identity_check
        self._on_escalate = on_escalate
        self._capture_fns = capture_fns
        self._guard = guard
        self._preflight = preflight
        self._clock = clock or time.monotonic
        self.engine = None
        self.degraded = False
        self.start_info = None
        self._capture_started = False
        self._rungs_at_start = {}

    def _capture(self):
        if self._capture_fns is not None:
            return self._capture_fns
        from . import screen_capture
        return (screen_capture.start_capture,
                screen_capture.latest_frame,
                screen_capture.stop_capture)

    def start(self) -> dict:
        """Guard -> pre-flight -> compile -> start capture ->
        warm the loop -> arm the engine. Any refusal returns
        {"ok": False, "reason": ...} with nothing started."""
        guard = self._guard
        if guard is None:
            try:
                from ..capture_guard import foreground_capture_block
                guard = foreground_capture_block
            except Exception:  # noqa: BLE001
                guard = lambda: None  # noqa: E731
        try:
            blocked = guard()
        except Exception:  # noqa: BLE001
            blocked = None
        if blocked:
            return {"ok": False, "reason": blocked}
        preflight = self._preflight
        if preflight is None:
            preflight = check_run_allowed
        try:
            refusal, _notes = preflight(
                self.title, competitive=self.competitive,
                anti_cheat=self.anti_cheat)
        except Exception as exc:  # noqa: BLE001
            refusal = "Pre-flight failed: %s" % exc
        if refusal:
            return {"ok": False, "reason": refusal}
        frame_interval = 1000.0 / max(1, self.target_fps)
        ruleset, errors = compile_rule_set(
            self.raw_ruleset, frame_interval_ms=frame_interval,
            rung_memory=self.rung_memory, app=self.app)
        if errors:
            return {"ok": False, "reason": "rule set refused: "
                    + "; ".join(errors)}
        start_capture, latest_frame, _stop = self._capture()
        roi = ruleset["roi"]
        # The capture region is the SCREEN rect (self.region,
        # the observe's ROI); the rule set's roi is the FRAME
        # rect the engine probes against. They coincide only
        # at the screen origin — a real observe's ROI sits
        # elsewhere, so capturing ruleset["roi"] would film the
        # screen's top-left corner instead of the game.
        region = self.region if self.region is not None else roi
        started = start_capture(
            monitor=self.monitor,
            region=(region[0], region[1], region[2], region[3]),
            target_fps=self.target_fps)
        if not started.get("ok"):
            return {"ok": False,
                    "reason": started.get("reason", "capture refused")}
        self._capture_started = True
        self.start_info = started
        # Warm the loop: discard frames until latest_frame
        # returns ok twice (a loop with no buffered frame yet
        # refuses honestly). The frame dict carries the backend
        # name — an ImageGrab loop tops out near 10 fps, so a
        # run on it is DEGRADED, never a real-time pass (§10).
        # M3: the platform (macOS ScreenCaptureKit) loop is the
        # same shape — one full-desktop grab per iteration, so
        # it tops out near the ImageGrab rate, not DXcam's —
        # and is degraded for the same reason. The real
        # per-frame cost is a field-check item for M7.
        warm_ok = 0
        for _ in range(240):
            got = latest_frame()
            if isinstance(got, dict) and got.get("ok"):
                if str(got.get("backend", "")) in ("imagegrab",
                                                   "platform"):
                    self.degraded = True
                warm_ok += 1
                if warm_ok >= 2:
                    break
            time.sleep(0.005)
        if warm_ok < 2:
            self.end()
            return {"ok": False,
                    "reason": "capture loop produced no frames"}
        # RungMemory read once, into RAM (I9).
        if self.rung_memory is not None:
            for action in ("hotkey", "click", "hold"):
                remembered = self.rung_memory.remembered(
                    self.app, action)
                if remembered:
                    self._rungs_at_start[action] = remembered
        self.engine = ReflexEngine(
            ruleset, frame_source=lambda: latest_frame(),
            actuator=self.actuator, stop_check=self._stop_check,
            identity_check=self._identity_check,
            on_escalate=self._on_escalate, clock=self._clock,
            frame_interval_ms=frame_interval)
        return {"ok": True, "reason": "",
                "degraded": self.degraded,
                "rules_version": ruleset["version"]}

    def run(self, max_iterations: int | None = None) -> dict:
        """Run the engine to its terminal outcome, then end the
        session (capture stopped on every exit path)."""
        try:
            if self.engine is None:
                started = self.start()
                if not started.get("ok"):
                    return {"ok": False,
                            "reason": started.get("reason"),
                            "outcome": "refused"}
            return dict(self.engine.run(max_iterations),
                        ok=True, degraded=self.degraded)
        finally:
            self.end()

    def end(self) -> dict:
        """Stop the capture loop, release holds, write back any
        changed rungs (off the hot path, once). Idempotent."""
        if self.engine is not None:
            self.engine._release_all_holds("session_end")
            self.engine.outcome = self.engine.outcome \
                if self.engine.outcome != "running" else "ended"
        if self._capture_started:
            _start, _latest, stop_capture = self._capture()
            try:
                stop_capture()
            except Exception:  # noqa: BLE001
                pass
            self._capture_started = False
        if self.rung_memory is not None and self.engine is not None:
            # Write back only rungs that changed (I9): a rung the
            # run used that differs from the remembered one.
            for action, rung in self.engine.rungs_used:
                try:
                    if self.rung_memory.remembered(
                            self.app, action) != rung:
                        self.rung_memory.record(self.app, action,
                                                rung, True)
                except Exception:  # noqa: BLE001
                    pass
        return {"ok": True, "degraded": self.degraded}

    def __enter__(self):
        started = self.start()
        if not started.get("ok"):
            raise RuntimeError(started.get("reason", "refused"))
        return self

    def __exit__(self, *exc):
        self.end()
        return False
