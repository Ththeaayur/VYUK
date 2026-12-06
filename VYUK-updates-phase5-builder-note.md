# VYUK Updates — Phase 5 (part 1): zip builder + pre-publish verifier + manifest rollout fields

**Base:** branch `updates-phase04` @ `1955f37`; work on
`updates-phase05-builder` (commits below). **Status:** implemented +
headless tests green (30 new tests). Linux-only verification;
real-Windows field check still owed — nothing here claims it.
This is part 1 of Phase 5 only: the zip builder, the verifier,
and the manifest rollout fields (plan §5 items 1–2). Changelog,
runbook, key-rotation drill, and the live feed are NOT in this
part — they belong to the Phase 5 follow-on worker.

## 1. Zip shape — bare tree (the plan left the choice open)

The plan (§5 item 1) lets the builder pick either shape the
extractor handles: one top folder named after the package, or a
bare tree. The builder emits a **bare tree** only
(`core/version.py` at the zip root), and the choice is recorded
in the script docstring. Why, from the code (the code wins over
the plan here): `_extract_staged`
(`core/health/updater_stage.py`) strips a single top folder
only when it equals `_package_root().name` — the RUNNING
install's directory name, which the release machine cannot
know. A zip wrapped in the wrong name stages a stray folder
instead of a package tree. The bare tree has no such dependency
and is the same shape for a source tree and a frozen tree (the
frozen app's package root holds `core/` at its top, exactly
like the source tree). The verifier still accepts the wrapped
shape with the extractor's own prefix rule, so a hand-wrapped
zip verifies — but the builder never emits one.

Measured on this cell: building the real worktree (as 6.3.0,
its own version) produces a 2,235-file, 28,457,257-byte zip
(~27 MB) — inside Phase 0's ~24–28 MB estimate for the source
tree. Verified with `--verify`: 7 checks passed. No frozen
tree exists in this cell, so **building from a real frozen
tree is UNVERIFIED** and stays owed on the release machine;
the builder takes `--tree` as either shape, and the frozen
tree's `core/version.py` is the version proof in both cases.

## 2. Builder — scripts/build_update_zip.py

- `--tree` (required), `--version` (optional — when omitted,
  the tree's own version is used), `--out` (required; a
  directory means `vyuk-update-<version>.zip` inside it),
  `--url` (optional Release-asset URL), `--verify` (flag).
- **U-15:** refuses (exit 1, plain-words message) when the
  tree's `core/version.py` VERSION disagrees with the requested
  version, and when the tree has no readable `core/version.py`.
  The read reuses `updater_paths._read_version_file` — the same
  parser the rollback path trusts, not a second one.
- **Exclusions by construction:** `data/` (never payload);
  credential paths via the updater's own
  `updater_protect._is_protected_rel` (`.env`, `.env.*` except
  the shipped `.env.example`, `google_token.json`,
  `.vyuk_secret_key`, at any depth — the list is reused, not
  re-invented); `.git/` and `__pycache__/` (not payload,
  regenerable). Symlinks escaping the tree are skipped; in-tree
  file symlinks ship as their target's contents. The output zip
  itself is skipped when it sits inside the tree.
- **Deterministic:** sorted file order, fixed 1980-01-01 zip
  timestamps — building the same tree twice gives identical
  bytes and identical SHA-256 (proven by test).
- **Output:** JSON on stdout only — `{version, zip, sha256,
  size_bytes, files, manifest: {version, url, sha256}}`.
  `--url` supplies the feed URL; without it the field carries
  the usual Release-asset URL as an explicit placeholder
  (`https://github.com/Ththeaayur/VYUK/releases/download/
  v<version>/vyuk-update-<version>.zip`) — the feed must never
  carry a URL nobody checked, so the runbook replaces it with
  the real asset URL.
- **`--verify` wiring bug found by test, fixed in code:** the
  first version let the verifier subprocess's `VERIFIED:` line
  leak onto the builder's stdout, corrupting the JSON a caller
  parses for the manifest fields. The verifier's output is now
  captured and forwarded to stderr; stdout stays pure JSON.
- **Observation, not a change:** a source-tree build carries
  the whole checkout shape (`.github/`, docs, `ARCHITECTURE.md`,
  a stray file literally named `=` at the tree root). That is
  bloat, not a bug — the frozen-tree build will not carry it —
  and the exclusion list in the task (data/ + credentials) was
  not widened on a guess. The runbook worker may decide the
  frozen-tree build is the only supported input.

## 3. Verifier — scripts/verify_update_zip.py

- CLI: `--zip` (required), `--version` and/or `--manifest`
  (the expected version; when both are given they must agree),
  `--tree` / `--package-root-name` (the package-root name for
  the extractor's prefix rule), `--record-out` (default
  `<zip>.verify.json` next to the zip).
- Checks, every one run so a single invocation names every
  broken rule: `zip_readable`, `no_zip_slip` (the extractor's
  resolve check on the effective paths, plus outright absolute
  names), `no_protected` (same `_is_protected_rel` rule),
  `no_data_paths`, `version_present`, `version_match` (U-15,
  re-checked before signing), `inventory` (the per-file
  `{relpath: sha256}` the staging marker would carry, hashed
  from the zip bytes in memory — the zip is never extracted to
  disk and the app is never touched).
- **`no_data_paths` is deliberately stricter than the
  extractor:** the extractor silently skips `data/` entries,
  but a zip carrying them was not built by the builder, and
  its staged inventory would silently differ from its
  contents. The codebase's own `_protected_in_inventory`
  agrees (it treats `data/`-rooted rels as bad). Recorded here
  so a future reader does not "fix" it back to the extractor's
  leniency.
- **Verification record (JSON):** zip SHA-256, version, file
  count, inventory SHA-256 (canonical JSON of the inventory,
  so the sign step can compare it against the staged marker
  later), the checks with per-check detail, timestamp, and
  `"ok"`. Written on failure too (`"ok": false`, failed checks
  named) — a zip that was never verified is distinguishable
  from one that failed. Exit code is the verdict: 0 only when
  every check passed.
- **Loopback proof (test):** a builder-built zip is staged by
  the real `_extract_staged` into a fake app root (behind the
  `NOVA_APP_ROOT` seam) and the marker inventory it produces
  is byte-identical to the verifier's inventory (same canonical
  SHA-256, same file count). Builder and verifier agree with
  the extractor, not just with each other.
- The verifier uses no seed and no key: verification is about
  the zip's shape, not its signature (the signature is checked
  by the updater itself, against the feed manifest).

## 4. Manifest rollout fields — core/install_polish.py (U-04)

`build_update_manifest()` takes validated optional kwargs:
`rollout_pct` (int 0–100 only — a bool is not an int here),
`cohorts` (list of names from
`core/health/updater_policy.COHORTS` — `internal` / `early` /
`general`), `revoked` (bool), `revoked_versions` (list of
non-empty version strings). Malformed values raise
`ValueError` — refused, never silently defaulted. A field is
omitted unless passed, so every existing caller is unchanged.
`update_manifest_bytes()` is untouched and stays the only
canonicaliser.

**Correction against the plan's phrasing:** the plan says
"reuse the cohort set if one is defined in
updater_policy.py". It is (`COHORTS`), and it IS reused — but
via a **lazy import inside the function**, not a module-level
one. `install_polish.py`'s own header forbids core imports at
module level (config_spec imports `UPDATE_FEED_URL` from here;
a top-level `updater_policy` import would cycle through
`updater_paths` → `config_spec`). The lazy import follows the
module's stated convention.

## 5. Tests — tests/test_updates_phase5_builder.py (30 tests)

Builder (10): bare-tree shape + manifest fields; data/ and
credential exclusion with `.env.example` shipping; determinism
(same tree twice, same SHA-256); U-15 refusal (function and
CLI); no-version-proof refusal; `--verify` success emits
fields; `--verify` failure (monkeypatched verifier) emits
nothing; tree version used when `--version` omitted; CLI
subprocess smoke (real `--verify` subprocess, real URL).

Verifier (13): good zip verifies with a complete record;
inventory matches the staging marker (loopback proof above);
zip-slip caught for `../evil.py`, `core/../../evil.py`, and
`/tmp/evil.py`; credential path caught for `.env`,
`core/.env`, `google_token.json`, `gui/.env.local`; `data/`
payload caught; version mismatch caught (zip says 9.9.9);
missing `core/version.py` caught; unreadable zip caught;
wrapped single-top-folder zip accepted; top folder of another
name rejected; CLI writes a record and exits 0; CLI failure
names the rule on stderr, exits non-zero, and writes an
`"ok": false` record; `--manifest` supplies the version.

Manifest (7): valid rollout fields accepted and canonicalised;
fields omitted when not passed; `rollout_pct` 101 / -1 /
`"50"` / 50.0 / True raise; cohorts not-a-list / unknown /
non-str raise; `revoked "yes"` / 1 raise; `revoked_versions`
not-a-list / non-str / empty raise; 0 and 100 accepted.

## 6. What is still owed

- Real-Windows field check for everything (hard rule).
- Building from a **real frozen tree** — none exists in this
  cell; the first frozen-tree build (release machine or
  Windows runner) must be verified the same way before it is
  trusted, and the measured frozen zip size recorded (the
  24–28 MB figure is the source tree).
- Phase 5 follow-on (other worker): changelog to 6.3.0,
  post-update display, release runbook (which consumes the
  builder's manifest fields + the verifier's record before
  signing), key-rotation drill, live feed publish.
- The `test_p2_shell_home` / `test_ui_p2` suites were not run
  here (known OOM in this cell, pre-existing) — unrelated to
  this part, noted so the omission is explicit.
