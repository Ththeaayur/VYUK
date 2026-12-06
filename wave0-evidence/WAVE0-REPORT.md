# Mini Orb Wave 0 — Verification Evidence (plan §4.1)

Branch: `mini-orb-wave0` (off `mini-orb` @ 421f0a9). Commits: 1972d81 (code),
40b7c2c (tests). Harness: `render_wave0.py` (offscreen Qt, test venv).

## Per-state sampled RGB (patch mean; ring = warmest pixel in the 1.00–1.12R annulus)

Body-mid must read teal (the 227084 family, not the 3D8BFF blue family);
the gold ring must be present and brighter with voice energy, in both orbs.

| State | Home body_mid | Mini body_mid | Home ring | Mini ring |
|---|---|---|---|---|
| IDLE | [64, 160, 174] | [67, 161, 175] | [239, 211, 157] | [245, 215, 161] |
| LISTENING | [56, 152, 167] | [59, 153, 168] | [246, 195, 98] | [249, 196, 99] |
| SPEAKING (0.8) | [53, 145, 161] | [53, 145, 161] | [249, 189, 77] | [251, 190, 78] |
| SPEAKING (0.0) | [61, 146, 162] | [61, 148, 164] | [236, 209, 156] | [245, 215, 161] |
| THINKING | [61, 150, 170] | [59, 149, 173] | [238, 211, 162] | [245, 215, 161] |
| CONNECTING | [53, 147, 162] | [57, 147, 163] | [236, 209, 156] | [244, 214, 160] |
| MUTED | [126, 175, 186] | [126, 177, 189] | [238, 222, 195] | [241, 225, 196] |
| ERROR | [67, 143, 159] | [75, 138, 154] | [244, 178, 124] * | [244, 211, 157] |
| DISCONNECTED | [54, 145, 161] | [53, 141, 157] | [242, 212, 159] | [245, 215, 161] |
| PRIVATE | [57, 144, 159] | [63, 144, 158] | [234, 234, 234] grey | [236, 236, 236] grey |

\* ERROR ring: the annulus max catches a red current on home; the ring
itself is the shared amber code path (identical on both orbs).

Ring brightens with voice energy on both orbs: SPEAKING 0.8 ring B=77–78
vs SPEAKING 0.0 ring B=156–161. Private ring is grey (R=G=B) on both.
Muted reads identically dimmed on both (painter 0.55 over white).

Full numbers: `samples.json`. PNGs: `home_<STATE>.png`, `mini_<STATE>.png`,
`sheet_<STATE>.png` (home 320px left, mini 92px 3x right).

## Motion (3 s traces, 180 frames @ 60 fps; full data in `motion.json`)

- Energy spring: max per-frame step 0.113 (LISTENING attack) / 0.151
  (SPEAKING attack), decaying — smooth, never snapped.
- Palette crossfade IDLE→ERROR: per-frame channel step 9.5 → 0.2
  (exponential decay at the shared PALETTE_CROSSFADE rate), landing on
  the red target [236, 112, 112] ≈ [240, 110, 110] after 60 frames.
- CONNECTING swell: peak 1.00 (exactly one swell per entry).
- Speaking rim breath: peak 0.86 (voice-driven); 0.00 in IDLE/LISTENING.
- Timer: 33 ms IDLE / DISCONNECTED (30 fps), 16 ms live states (60 fps).

## LOD judgments (D-ORB-12, judged on renders)

- Mesh (V-03): SURVIVES. Thinned mesh (bare icosahedron, 30 edges,
  0.6x alpha) reads clearly at 92 px — see `mini_lod2_thin_IDLE_4x.png`.
  Pixel proof: thin mesh vs mesh-off differ on 1,250 px.
- Gold ring + 2 faint rings (V-04): SURVIVE, inside the widget at
  R = 0.80 × half.
- Orbit rings + reticle ticks (V-04): DROPPED at 92 px. They are legible
  alone (`mini_lod1_thin_IDLE_4x.png`), but the outer 1.38R ring clips
  at the widget edge with the R=0.80 body, and with ripples + spectrum
  in LISTENING (`mini_lod1_thin_LISTENING_4x.png`) they clutter the
  orb. Shrinking the body to fit them (R=0.70, `mini_lod2_thin_r70_*`)
  weakens the orb. The lod=2 render (no orbit rings) reads cleaner.
- Ripples + 16-bar spectrum ring (V-05): SURVIVE. Spectrum bars read
  clearly as radial dashes around the gold ring while LISTENING
  (`mini_lod2_thin_LISTENING_4x.png`); ripples are visible as faint
  expanding rings. No clutter at 92 px.
- NOTE: home's ripple paint path exists but nothing ever spawns a
  ripple (verified repo-wide) — the list is always empty on home too.
  Wave 0 adds the spawn rule mini-only (in the mini's `_animate_frame`
  override) so the home orb is untouched. Home's missing spawn is a
  separate gap for the coordinator to note.

## Observed (not a V-item failure)

- The mini has no outer atmosphere halo at 92 px: the shared atmosphere
  formula caps the halo to the body radius at this size, so the mini
  reads slightly more "cut out" than home at 320 px (which has the halo).
  Body/ring colours still match. Restoring the old mini-only halo would
  be a second paint step; left as the shared recipe — owner to judge on
  `sheet_IDLE.png`.

## Tests

- `test_commanddeck_guards.py`, `test_lersent_orb.py`,
  `test_jarvis_mark_i.py`, `test_visual_channel.py`: all passing.
- `test_ui_p7_orb_motion.py` (incl. updated parity test), `test_commanddeck_phaseB.py`,
  `test_commanddeck_auraonly.py`: 120 passed; 3 failures, all
  pre-existing on baseline 421f0a9 (frozen-energy assertion, phaseB
  proof/brand-mark). The P7 degrade test now PASSES (was failing on
  baseline: the mixin timer starts in `__init__`).
- MiniOrb input (synthetic events): click fires `on_click`, drag moves
  without firing click, tooltip names the state, 92×92, 0.55 opacity
  while disconnected.

## NOT proven here

Linux offscreen renders prove the code paints what the plan says. They
do NOT prove the Windows look — the real-Windows visual + voice check
(§4.7) is still owed by the owner.
