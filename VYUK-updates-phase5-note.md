# Updates Phase 5 — release pipeline + live-feed readiness (CONSOLIDATED NOTE)

Branch `updates-phase05`, from `updates-phase04` @ `1955f37`.
Nothing pushed anywhere. Linux-only verification; the
real-Windows field check (§7 of the plan, V-U-01…17) is
still owed and nothing here claims it.

Part 1 is also recorded in `VYUK-updates-phase5-builder-note.md`
(builder + verifier + manifest fields); this note covers the
whole phase, part 1 and part 2.

## Commits (7, on updates-phase05)

- `d451e44` manifest rollout fields (U-04)
- `ef978ad` update-zip builder + pre-publish verifier (U-02/U-15)
- `d7260b9` tests for builder, verifier, manifest rollout fields (30)
- `53948c8` phase note (builder + verifier + manifest fields)
- `0ca6d6c` merge: Phase 5 part 1
- `6b06e46` verifier install-manifest check + loopback end-to-end proof
- `5cbf767` changelog to 6.3.0 + what's-new Home line (U-10)
- `e252d2c` release runbook + crash-marker deferral +
  offer-first line priority
- (this commit) consolidated phase note

## 1. Update-zip builder (part 1)

`scripts/build_update_zip.py` — builds the update zip from a
tree (frozen tree when one exists; a test tree for the
loopback proof) and prints the manifest fields (`url` /
`sha256`) for its output. Refuses when the tree's
`core/version.py` disagrees with the manifest version
(U-15); excludes `data/` and credential paths by
construction. Zip shape: **bare tree** (`core/version.py`
at the zip root, no wrapper folder) — that is what
`_extract_staged` expects, because it strips a single top
folder only when it equals the running install's directory
name, which the release machine cannot know. The verifier
still accepts the wrapped shape. Real-tree sanity check:
a 2,235-file, 28,457,257-byte zip (~27 MB) — inside Phase 0's
~24–28 MB estimate. Building from a real frozen tree is
still unverified (none exists in this cell).

## 2. Pre-publish verifier (part 1 + the gap the proof found)

`scripts/verify_update_zip.py` — runs the extractor's rules
against a built zip BEFORE anything can be signed: zip-slip
check, credential-path refusal, per-file inventory, version
match against the manifest. `--verify` on the builder runs
it and refuses to emit manifest fields when it fails, so a
bad zip cannot reach the signing step; the verifier also
writes a record (`<zip>.verify.json`) that the runbook's
sign step checks (Step 5). The signer itself does not
re-check the record — the gate is the builder's refusal
plus the checklist, stated honestly in the runbook.

**The gap the loopback proof found (fixed in `6b06e46`):**
`apply_staged()` refuses a staged tree whose signed install
manifest does not verify, so a builder-built zip from a
manifest-less tree passed every shape check and then died
at apply ("missing manifest"). The verifier now checks
`manifest_signed`: the zip must carry
`install_manifest.json` + `.sig`, the manifest must list
every `*.py` file with matching hashes and nothing extra,
and the signature must verify against the pinned key
(`--public-key` override for dev/test keys). Frozen trees
carry a signed manifest from the ship-gate; source trees
need one made first (`packaging/gen_install_manifest.py` +
`sign_manifest.py`).

## 3. Manifest builder (part 1)

`build_update_manifest()` in `core/install_polish.py` now
takes validated rollout fields (U-04): `rollout_pct` (int
0–100, a bool is not an int), `cohorts` (list of known
cohort names), `revoked` (bool), `revoked_versions` (list
of version strings). Malformed values raise ValueError —
never silently defaulted. `update_manifest_bytes()` stays
the only canonicaliser.

## 4. Loopback end-to-end proof (V-U-01 on loopback)

`tests/test_updates_phase5_e2e.py` (3 tests) — the phase's
exit gate, all passing:

- Build a zip from a test tree (builder CLI `--verify
  --public-key`) → verify → manifest via
  `build_update_manifest` signed by the REAL signer CLI
  (`packaging/sign_manifest.py --allow-dev-key`, dev seed
  via `VYUK_UPDATE_SIGNING_SEED`) → serve a signed loopback
  feed → an old build checks (reports available), downloads,
  applies, passes the first-boot gate, shows what's new
  once, and rolls back to the old build (verified restored).
- `test_signed_current_manifest_reports_up_to_date` —
  D-UPD-06 step 1 on loopback: the signed 6.3.0 up-to-date
  manifest pipe.
- `test_key_rotation_drill` (U-16) — `--generate-keypair`;
  the signer refuses a wrong key without `--allow-dev-key`
  (exit 2); old pin → untrusted, new pin → up_to_date;
  tampered feed → untrusted.

Pinned-down behaviours (from debugging): files the install
manifest does not cover (non-`.py`) are treated as user data
and preserved across apply AND rollback — only
manifest-covered files swap, so the fixture's changed file
must be a `.py` file. `rollback_available()` only offers a
backup strictly OLDER than the running process's `VERSION`
constant, so a single-process test patches it to simulate
the restart. `_perform_rollback`'s success state IS
`"rolled_back"` — the first version of the e2e test
asserted `"applied"` and was wrong, not the product.

Exact commands (from the repo root):

```sh
python3 -m unittest tests.test_updates_phase5_e2e -v
python3 -m unittest tests.test_updates_phase5_builder
```

## 5. Changelog (U-10)

`core/changelog.py` ENTRIES now reach 6.3.0, one
record-backed plain-language line per version:

- 6.1.0 — refactor release (permissions choke point,
  control-existence check, second opinion).
- 6.2.0 — God's Eye removed; the mic asks before it stays
  silent.
- 6.3.0 — gaps arc finished, retention built in, click
  anywhere, careful WhatsApp sending, full debug pass —
  755 tools.

**6.0.0 is OMITTED, not fabricated.** It shipped
2026-11-01 (per the v6.1.0 record) but no record of what
it contained survives in this checkout, and the rule is
headline only or omit — never fabricate. The module
docstring says so. No 5.65–5.99 version is evidenced
anywhere in the repo; the version went 5.64.1 → 6.0.0.
The old docstring also claimed the product VERSION was
"still 5.64.1" — stale; it is 6.3.0, corrected.
`code-lab/polish_notes.md` does NOT exist in this
checkout; the 5.54–5.64.1 lines are kept as written, not
re-derived. `pending_entries()` / `mark_seen()` semantics
unchanged; the module writes no files.

## 6. What's-new display (U-10)

First launch on a new version shows the newest pending
entry once on Home, on the Phase 2 one-liner surface —
no second Home surface was invented. Wiring:

- `gui/room_home.py: update_line_for(offer, pending,
  whats_new=None)` — pure. Priority: **staged > offer >
  what's-new**. (First cut had what's-new above the offer;
  the Phase 2 regression suite caught it: a pending
  6.3.0 entry hid a live 6.4.0 offer. The offer is the
  actionable item; pending entries survive unmarked and
  surface once it clears; the full list is always in
  Settings → Advanced "What's new".)
- `gui/window_home_hud.py`: `_refresh_home_update_line`
  computes pending entries via
  `core/w10_wiring.changelog_action` (fresh installs show
  nothing — onboarding already baselines the key at
  completion, `gui/window_shell_onboarding.py`); the line
  renders two links — the headline opens Settings →
  Advanced "What's new" and marks seen, "dismiss" marks
  seen without opening it. Marking persists via
  `qsettings_set_noted("changelog/last_seen_version", …)`,
  so a persist failure is noted, never swallowed.
- The existing "What's new" card in Settings → Advanced
  (`gui/changelog_widget.py`, one nested card per entry)
  is the full list; it already showed all entries and is
  unchanged.

## 7. Release runbook

`docs/update-feed/README.md` is now the single release
checklist (Steps 0–9): two-step go-live first (signed
6.3.0 up-to-date manifest published FIRST, D-UPD-06) →
build installer → build update zip (exact command,
`--verify`) → attach zip to the GitHub Release (D-UPD-05)
→ write the manifest with `build_update_manifest()` (exact
command, canonicalised by `update_manifest_bytes()`) →
check the verification record → sign on the release machine
with the offline seed (exact command) → publish
`updates.json` + `.sig` to `gh-pages` root, nothing else
changes → verify from an old build (available) and from the
new build (up to date) → repeat Steps 4–8 per rollout step
(internal → early → 25/50/100%, ≥48 h per step, owner
looks before each step). Includes the key-rotation drill
procedure (dev keypair on loopback only; real key
untouched, never in CI/secrets) and the bad-version-store
constraint: re-publishing identical bytes after a bad
rollout buys nothing — a fixed build ships as a NEW
version. The Step 4 command was executed with dummy
values and the validation refusals were exercised
(`rollout_pct=101`, unknown cohort both refused).

## 8. Crash-marker decision — DEFERRED (Phase 4 follow-up)

**Decision: do not build the crash-marker mechanism in
this phase. Defer with written reasoning.**

The gap is real: the first-boot gate proves files compile
and the updater imports, but does NOT cover a build whose
MainWindow construction crashes — the gate passes and the
window then crashes on every launch, with no automatic
recovery (today: manual reinstall of the previous version;
the runbook documents it).

The mechanism was evaluated and is well understood:
version-scoped consecutive-failure counter in `data/`
(N=3), checked in `main.py` next to the first-boot gate,
rolling back through the existing `_restore_from_backup`
+ bad-version mark + plain-words notice. But it is not
"marker + counter + hook" small, because telling a crash
from a fast clean quit needs two things that do not exist:

1. **A clean-exit record.** The app exits via
   `sys.exit(app.exec())` (`main.py:798`) and writes no
   shutdown record. Without one, N quick open-and-close
   runs after an update (plausible — testing the update,
   a restart loop) would false-positive into rolling back
   a GOOD build. A false rollback is a worse failure than
   the manual reinstall the crash case needs today.
2. **A healthy signal from the window path.** "Healthy"
   can only be declared after the window is up and the
   event loop has run — in the shell frame, the riskiest
   file in the app, and the full window does not construct
   in this cell, so the signal could not be verified
   headless.

The design above is recorded here for a later phase, when
the clean-exit record and healthy signal exist to build
on. The decision is also recorded as a code comment at the
gate (`core/health/updater_first_boot.py` docstring).

## 9. W-11 follow-up — NOT built

Frozen-build smoke import still skips the subprocess
import until the bundled interpreter lands (installer
track owns it). Noted, not built — no interpreter work
here.

## 10. Tests — exact counts (Qt venv `~/workspace/vyuk-qt-venv`)

New in this phase:

- `test_updates_phase5_builder`: 36 passed (30 original +
  6 manifest_signed: missing, unsigned, wrong-key,
  tampered-by-trailing-space, coverage gap, accepts signed).
- `test_updates_phase5_e2e`: 3 passed (loopback proof,
  D-UPD-06 pipe, key-rotation drill).
- `test_updates_phase5_whatsnew`: 15 passed (5 changelog
  data + 5 pure line + 5 real-mixin Qt: show, hide when
  up to date, hide for fresh install, dismiss loop,
  tap-to-open).

Regressions (same venv, all OK):

- `test_updates_phase1_gui`: 12 passed.
- `test_updates_phase2_internal`: 14 passed.
- `test_updates_phase2_quiet`: 35 passed, 3 skipped.
- `test_updates_phase3_engine`: 21 passed.
- `test_updates_phase3_gui`: 22 passed.
- `test_updates_phase4`: 25 passed.
- `test_phase18_update`: 5 passed.

Total across the ten suites: 188 passed, 0 failed,
3 skipped (pre-existing Qt skips). One regression was
caught and fixed during this phase (see §6 — the
what's-new/offer priority); the Phase 2 hides test was
updated to control the new QSettings dependency
(`tests/test_updates_phase2_quiet.py`), not to hide a
failure. The full Settings About card / full Home window
still may not build in this cell (sounddevice) — the
mixin-level tests above are what headless can prove.

## 11. Still owed / owner steps (not done by this phase)

- **Live feed publish is an OWNER step.** No publish to
  `gh-pages`, no GitHub push, no seed handling happened
  here and none may happen from this branch. Owner steps,
  in order: (1) publish the signed 6.3.0 up-to-date
  manifest first (Step 0 of the runbook — the staging
  copy in `docs/update-feed/` is still unsigned, no `.sig`
  exists, because only the offline seed can make it);
  (2) run the installer workflow to get a green build and
  a frozen tree; (3) build the update zip from that tree
  and attach it to the GitHub Release; (4) publish the
  first offered version to the `internal` cohort only and
  verify from the owner's build.
- Real-Windows field check for everything (V-U-01…17):
  the loopback proof is the proof this phase can give; a
  real update on a real PC — check, download, apply,
  what's-new once, rollback — is still owed.
- Building from a real frozen tree is unverified (none
  exists in this cell); the zip-size estimate (~27 MB)
  is from a source-tree build.
- Crash-marker mechanism: deferred (see §8); needs the
  clean-exit record + healthy signal first.
- W-11 bundled interpreter (installer track) before the
  frozen-build smoke import can be re-enabled.

## 12. What the updates track delivered, Phases 0–5

- **Phase 0:** reconciled plan vs code (U-17 internal
  cohort unreachable, U-11 metered sensor absent, U-09
  no work needed); zip-size estimate.
- **Phase 1:** GUI handler with one branch per check()
  state, canonical voice wording; stale-offer fix.
- **Phase 2:** internal cohort solved (local marker, feed
  cannot grant it); quiet daily check (09:00, silent when
  up to date); Home one-liner; early opt-in (Settings +
  voice).
- **Phase 3:** disk preflight, download progress/pause/
  cancel, honest metered line (no fake detector), voice
  progress tool, drift guard.
- **Phase 4:** first-boot health gate, bad-version store,
  rollback reasons in plain words.
- **Phase 5:** release pipeline — zip builder, pre-publish
  verifier (with the install-manifest check the proof
  forced), validated manifest rollout fields, changelog to
  6.3.0 with the what's-new line, the single release
  checklist, the loopback end-to-end proof, and the
  crash-marker deferral with reasoning.

The pipeline is provably ready for the owner to run the
final steps. The feed itself is still not live: the
configured URL 404s, no `.sig` exists, and nothing has
been published.
