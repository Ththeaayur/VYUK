# VYUK Updates — Phase 0 reconciliation note

**Base:** remote `main` @ `8820386`, branch `updates-phase01` (read-only verification; no code changed).
**Status:** §1.1–§1.6 spot-checks pass except the amendments below. Linux-only verification;
real-Windows field check still owed — nothing here claims it.

## (a) Amendments to plan §1 (code wins)

- **A1 — `main.py` line drift.** Plan says `apply_staged()` runs at `main.py:110`. It runs at
  `main.py:195` (`_update_result = updater.apply_staged()`, before the main window constructs).
- **A2 — GUI handler line drift.** `_on_update_check_completed` is at
  `gui/window_brain_services.py:442` (branches :453–481), not :440–500;
  `_refresh_update_buttons` (rollback/discard) is at :525, not :489–500. Behaviour as planned.
- **A3 — U-11 strengthened.** The metered detector fails open on real Windows — and `winrt` is not
  a declared dependency at all: it appears in `requirements.txt` only as a comment (~:708,
  "absence reports those probes unavailable") and is absent from `requirements.lock`. The sensor
  is missing, not merely unbundled.
- **A4 — U-17 resolved: no mechanism exists (see below).** The plan's "unverified" is now a
  confirmed gap: nothing in code can ever place an install in the `internal` cohort.
- **A5 — U-09 already answered in code (see below).** `apply_staged()` already refuses a
  non-newer marker. The Phase 4 rule is confirm-and-document, not build.
- **A6 — voice line drift.** `download_update` is at `core/wave4f_voice_tools.py:697` (plan: :705);
  `join_early_updates` exists at `core/wave4e_voice_tools.py:294`. Behaviour as planned.
- **Confirmed correct, no amendment:** feed default `https://ththeaayur.github.io/VYUK/updates.json`
  (`core/install_polish.py:50`, `core/config_spec.py:379`); staging manifest
  `docs/update-feed/updates.json` is version 6.3.0, canonical bytes, and `updates.json.sig` is
  absent (directory holds only `README.md` + `updates.json`); timeouts 8 s / 30 s
  (`core/health/updater_paths.py:23-24`); manifest cap 256 KiB (`updater_check.py`, `resp.read(256*1024)`);
  signature cap 4 KiB (`core/health/updater_verify.py:166`); pinned key `84f32c05…`
  (`updater_verify.py:38-39`); `build_update_manifest()` takes no rollout parameters
  (`core/install_polish.py:287-303`); changelog `ENTRIES` ends at 5.64.1 (`core/changelog.py:53`)
  while `VERSION` is 6.3.0 (`core/version.py:16`); only callers of `updater.check()` are the
  Settings card (`gui/window_brain_services.py:432`) and the two voice tools — no automatic check exists.

## (b) The three Phase 0 questions

### U-11 — Policy gate: what refuses, and does it reach the updater's own downloader?

`_policy_refusal()` (`core/health/updater_policy.py:160`) calls `power_policy.current_policy()`
fresh each time, then `updates_allowed()` for kind `"update"` (:187) or `downloads_allowed()` for
kind `"download"` (:188–190). Both return False **exactly when the connection is positively
detected as metered** (`core/power_policy.py:262-278`; `pause_downloads`/`pause_updates` are set
only from `metered is True`, :230–231). **Battery never refuses anything** — it only throttles
watchers/local inference (docstring, `updater_policy.py:176-182`). **There is no user-pause
concept anywhere in the updater policy** — "paused" means only the power/network policy pause;
no `user_paused` flag, setting, or function exists in `core/health/updater*.py`. An unreadable
policy fails OPEN (allowed, `updater_policy.py:183-186`).

The gate **does** reach the updater's own downloader. `download_and_stage()` calls
`_policy_refusal("download")` at the top of `_download_and_stage()` (`core/health/updater_stage.py:163-166`),
before any socket opens, and `_download_resumable()` (:23) is the updater's own `urllib`
downloader, not `local_assets.download_file`. `check()` likewise gates on `_policy_refusal("update")`
before reading the feed (`core/health/updater_check.py:34-37`).

**What remains unproven:** the metered *detection* itself. `_windows_metered_via_winrt()`
(`core/power_policy.py:117-145`) needs the WinRT Cost API via a `winrt` binding that is not a
dependency (A3), so on real Windows today it returns `None` (unknown) → policy fails open →
metered downloads are allowed. The gate is wired end to end; the sensor is absent. Phase 3 must
either ship a detector or surface the honest "couldn't tell if this connection is metered" line
(plan §2.1 step 3 already anticipates this). Real-Windows proof still owed (V-U-12).

### U-17 — How does an install ever become the `internal` cohort? It cannot.

**No mechanism exists in code.** `rollout_eligible()` (`core/health/updater_policy.py:99-155`)
has exactly two paths to eligibility: (1) the install opted into a cohort listed in the feed
(:141–148), or (2) the install-id hash bucket falls under `rollout_pct` (:149–153). `check()`
passes `opted_in_cohorts()` directly (`core/health/updater_check.py:97-99`) — nothing else.
`set_cohort_opt_in()` explicitly refuses `internal` (`updater_policy.py:79-82`: "the internal
cohort is the owner's only"), and a repo-wide search finds no owner install-id registry, no
`VYUK_INTERNAL` / owner env var, no build-time registration file, and no other caller that could
inject `internal` into the opted-in list. `docs/update-feed/README.md:47-62` promises
"`internal` is the owner's cohort only" and a rollout sequence starting `internal → early → …`,
but that promise has no implementation behind it.

**This is a genuine engine gap, not a wording issue:** step 1 of the locked rollout sequence
(D-UPD-02) is dead as written — a feed publishing `cohorts: ["internal"]` offers the version to
nobody, including the owner. Phase 2 must invent the mechanism (e.g. owner install id registered
at build time on the release machine, never by user identity) before the first stepped rollout;
until then the sequence effectively starts at `early`.

### U-09 — Staged marker whose version is NOT newer than the running build

**It is refused cleanly: discarded, never applied, no crash.** `_apply_staged()`
(`core/health/updater_apply.py:316`) checks the journal first (recovery before staleness, so a
crash after the version file was copied is not misread as stale), then at :347–351:

```python
if not version_newer(version, VERSION):
    _clear_staging()
    _log(f"discarded stale staging for {version} (running {VERSION})")
    return {"state": "none", "detail": "stale staging discarded"}
```

So a keep-data reinstall of a newer build over a staged older update discards the staging on
next startup and reports `"none"`. The plan's §1.6 worry is already handled; Phase 4 should
write the rule down (staged survives reinstall only while still newer) and prove it (V-U-13),
not build new refusal logic. Note `download_and_stage()` has the same guard at stage time
(`updater_stage.py:173-177`: refuses a non-newer version before downloading).

## (c) Opt-in UI + voice restart seam

- **`set_cohort_opt_in` has NO GUI caller.** Zero hits in `gui/`. The only production caller is
  the voice tool `join_early_updates` (`core/wave4e_voice_tools.py:294-309`, writes `"early"` via
  `set_cohort_opt_in("early", …)`). Phase 2's "Join early updates" Settings surface (D-UPD-07)
  does not exist yet — it is build work, not wiring.
- **No restart seam exists for the voice update path.** Voice can check (`core/update_voice_tools.py:24`),
  stage (`core/wave4f_voice_tools.py:697`), and request rollback (:734) — all three only ever say
  "restart VYUK to install/finish it". Repo-wide search finds no `restart_app` / app-relaunch /
  `QApplication.quit` seam reachable from any voice tool (only Chrome restart and Wi-Fi adapter
  restart exist, unrelated). The GUI has no "restart VYUK" button either. **Restart after staging
  is always manual** (user quits and relaunches); Phase 1/2 must not assume a voice "restart now".

## (d) Update-zip size — ESTIMATE, not a measurement

No frozen tree exists (`dist/` absent), so no real frozen-tree zip could be measured.
Closest honest equivalent, measured on this tree (`origin/main` @ `8820386`):

| Zip | Bytes | Files |
|---|---|---|
| Source tree, excluding `data/`, `.git`, `__pycache__` (`zip -r`, deflate) | **28,478,704** | 2,261 |
| Same, excluding also `tests/`, `docs/`, `wave0-evidence/`, `browser_extension/` (app-code-ish) | **23,709,490** | 1,504 |
| `git archive HEAD` (reference) | 28,373,736 | — |
| Uncompressed source tree (excl. `data/`, `.git`, `__pycache__`) | 65,893,582 | — |

**Label: ESTIMATE.** A real frozen-tree app-code zip will differ: `.pyc`-compiled code instead of
`.py` sources, `tests/`/`docs/`/evidence excluded, `assets/` (5.2 MB uncompressed) included, and
the exact frozen layout is whatever the installer spec stages. Treat **~24–28 MB** as the
planning range for an app-code-only update zip until Phase 5 builds a real one. (Largest
non-app chunk in the tree is `tests/` at 17.8 MB uncompressed — it must not ship in the zip.)

## (e) What Phase 1 must know

1. **U-17 is the one genuine engine bug found: the `internal` cohort is unreachable.** Do not
   start the stepped rollout until Phase 2 lands a mechanism; a first publish with
   `cohorts: ["internal"]` would offer the update to nobody.
2. **The metered gate is wired but blind** (U-11): the refusal logic is correct and reaches the
   downloader, but the detector has no binding on real Windows. Phase 3's honest "couldn't tell"
   line is not a nice-to-have — it is the current behaviour's only truthful surface.
3. **GUI offers a download the engine will refuse (U-13, confirmed):** `_on_update_check_completed`
   (`gui/window_brain_services.py:442-481`) renders "Download VYUK {version}" for any `"available"`
   without reading `applies`, and drops `not_offered` / `revoked` / `error` into one generic
   "Couldn't check for updates — <detail>" (:473–481). The voice tool already speaks all of these
   correctly (`core/update_voice_tools.py:33-76`, incl. the stepping-stone line at :40–44) — its
   wording is the canonical copy per D-UPD-03. `download_update` also walks into the staging
   refusal without checking `applies` first (`core/wave4f_voice_tools.py:697-731`).
4. **No restart seam, no early-opt-in UI** (see §c) — Phase 1 must not design around either.
5. **Feed is still not live** (plan §1.2 stands): staging manifest is 6.3.0, unsigned, no `.sig`;
   a 6.3.0 install checking today gets `"error"`, not `"up_to_date"`. Phase 5's signed 6.3.0
   manifest-first publish (D-UPD-06) remains the pipe proof.
6. **Changelog is stale** (5.64.1 vs 6.3.0) with no GUI display surface — Phase 5 work, unchanged.
