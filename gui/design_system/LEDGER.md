# setStyleSheet ledger — P1 (Design System v2)

Counting method (reproducible): `grep -rn "setStyleSheet" gui/
--include="*.py" | wc -l` for occurrences, `grep -rln ... | wc -l`
for files. The audit2s1 method (top-level `gui/*.py` only) is
reported separately because two existing tests pin it.

## Counts

| Method | P0 baseline (7cc08ec) | P1 end | Delta |
|---|---|---|---|
| Occurrences, all of `gui/` | 335 | 333 | −2 |
| Files containing a site, all of `gui/` | 62 | 61 | −1 |
| Occurrences, top-level `gui/*.py` (audit2s1 method) | 314 | 314 | 0 |
| Occurrences, `gui/design_system/` | 21 | 19 | −2 |

Plan §3.8 / §7 A6 quoted 329 sites / 60 files; the P0 tree
already measured 335 / 62 — the plan's count was stale by the
time P1 started. The ledger above is the measured P1 baseline.

## What P1 removed (−2)

- `gui/design_system/panels.py`: HudPanel eyebrow label no
  longer sets its own stylesheet (now `#hudEyebrow` in the
  central sheet); `set_theme()` no longer re-styles the eyebrow.
  The panel is now a zero-inline-style surface: level + theme
  only.

## Shim list (legacy spellings the central builder still emits)

Per §7 A5, during migration the central builder also emits the
legacy `${TOKEN}` spellings so unmigrated widgets keep working.
Shim entries alive at P1 end (each deleted only when its count
hits zero, P9):

- `${SURFACE_1}` / `${SURFACE_2}` / `${SURFACE_3}` in `_QSS`
  (the QSS surface migration to `${SURFACE_L1}` / `${SURFACE_L2}`
  is blocked on the core INV-11 re-pin — see below).
- `TYPE_CARD_TITLE` (= 13, legacy) in `gui/style.py` only — the
  QSS no longer references it.
- `RADIUS_CARD` / `RADIUS_BTN` / `RADIUS_DIALOG` / `RADIUS_INPUT`
  / `RADIUS_CHIP` / `RADIUS_PILL` / `RADIUS_PILL_SM` / `RADIUS_DOCK`
  (= 2, legacy) in `gui/style.py` only — the QSS no longer
  references them.
- `GLASS` / `GLASS_HOVER` / `GLASS_PRESSED`,
  `CARD_GRADIENT` / `CARD_GRADIENT_INDIGO` in `gui/style.py`
  only — deleted from the v2 token module in P1; the QSS never
  referenced them.
- Legacy regex passes `_remap_colors` / `_scale_fonts` /
  `_apply_density` in `gui/style_theme.py` — kept as deprecated
  shims (pinned by test_audit2s1, called by
  `gui/w9_wiring_theme.py`, mirrored in `core/tokens_outputs.py`).
  The v2 `Theme` path does not call them.
- `HudPanel.set_glass_tile` / `set_glass_enabled` /
  `set_profile` — no-op shims for callers outside P1 scope
  (`window_home_hud.py`, `window_pages_activity.py`,
  `window_memory_activity.py`); the glass tile paint path is
  deleted.
- `gui/mini_orb.py` fallback `THEMES` dict — kept only for the
  `except` branch if `gui/orb_palette` cannot import.

## Known blockers (deletions P1 could NOT make cleanly)

1. **QSS surface migration (`SURFACE_1/2/3` → `SURFACE_L1/L2`)**
   blocked by the INV-11 byte-identity proof
   (`core/tokens_outputs.prove_byte_identity`, pinned by
   `tests/test_commanddeck_phaseB.py::test_proof_identical_all`):
   `core/tokens_theme.py` pins `surface_1=#0C1D28` /
   `surface_2=#08131B` and its remap pairs, and ~105 use sites
   outside P1's owned files import the old names. The v2
   levels exist and are used by all painted widgets
   (`HudPanel`, dialogs, radar, toasts, switches, progress,
   status strip); the QSS template migration needs a core
   re-pin (owner decision, P9).
   P9 verdict (2026-12-06): deletion REFUSED, names kept.
   Live consumers verified in the P9 worktree — the applied
   QSS template (`gui/style_sheet.py`, ~15 `${SURFACE_1/2/3}`
   sites), `gui/firstrun_g.py:522,526` (coach-card sheet),
   `gui/memory_web_3d_render.py:362` and
   `gui/memory_web_canvas2d.py:843` (`SURFACE_3` brush), plus
   the INV-11 proof mirror (`core/tokens_outputs._remap`,
   `surface_1/2` pairs, pinned by
   `tests/test_commanddeck_phaseB.py::test_proof_identical_all`).
   Removing the names breaks the applied sheet and the proof;
   the migration is a core re-pin, not a UI-phase deletion.
2. **Regex-pass deletion** blocked by the same INV-11 mirror
   plus `test_audit2s1` (pins `_scale_fonts` in `gui/style.py`)
   and `gui/w9_wiring_theme.stylesheet_for` (calls both).
   P9 verdict (2026-12-06): deletion REFUSED, passes kept.
   `_remap_colors` is the LIVE theming path, not a dead shim:
   `gui/style_theme.py:465` (build path) and `:554`
   (theme-change path) both call it, and
   `core/tokens_outputs._remap` mirrors it for the INV-11
   proof. The v2 `Theme` path resolves tokens before
   substitution; the remap is what applies a non-house theme
   to the `${TOKEN}` template. Deleting it un-themes every
   non-house accent and breaks the proof.
3. **Icon Fill stems**: `make_icon_filled()` renders the
   bundled Duotone stem at full strength — no Fill SVGs are
   bundled yet (Phosphor, MIT, $0 — follow-up, not a purchase).

## Migration rule (going forward)

New components comply from day one (tokens only, zero inline
styles — see `tests/test_ui_p1_design_system.py::
TestTokenOnlySurface`). Old sites migrate when touched. The
shim is deleted only when the count hits zero; the count is
reported in every phase's exit criteria.
