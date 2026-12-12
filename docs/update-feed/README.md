# VYUK update feed — staging copy (NOT live until published)

This folder holds the STAGING copy of the update feed. Nothing
here is live: the feed the app actually reads is
https://ththeaayur.github.io/VYUK/updates.json, served from the
`gh-pages` branch. Publishing is a deliberate, manual step at
release time — never automatic, never from a dev branch.

## What is here

- `updates.json` — the feed manifest for the CURRENT release
  (1.0.0). Its bytes are canonical (sorted keys, tight
  separators) so the signature covers exactly these bytes.
  While its version is the current one, the updater reports
  "up to date" and needs no download URL or hash in it.
- `updates.json.sig` — the detached Ed25519 signature (base64),
  created on the release machine with the offline release key.
  **Not present yet**: it can only be made with the offline
  seed (see below), so this folder ships unsigned and the feed
  must NOT be copied to `gh-pages` until the `.sig` exists.

## The feed contract (what check() expects)

```json
{"version": "1.0.0", "notes": "..."}
```

For a NEWER version the manifest must also carry:

- `"url"` — HTTPS URL of the update zip (a GitHub Release asset).
- `"sha256"` — the update zip's SHA-256 (64 hex chars).
- `"min_version"` (optional) — the oldest build the update can
  be applied from.

## Staged rollout (Phase 19 item 9) — never everyone at once

The manifest may also carry three rollout fields, all inside the
signed bytes (a tampered cohort assignment fails verification
exactly like a tampered URL):

- `"rollout_pct"` (0–100, default 100) — the percentage of installs
  offered this version. Eligibility is deterministic per install:
  `SHA-256(install_id) mod 100 < rollout_pct`, where `install_id`
  is a random value created once per install and stored in the data
  dir (`data/update_install_id`) — never derived from the user's
  identity, and it must not identify the user.
- `"cohorts"` (list, e.g. `["internal", "early"]`) — named groups.
  An install that opted into a listed cohort (Settings, or "Join
  the early updates" by voice) is offered the version whatever the
  percentage says. `internal` is the owner's cohort only and cannot
  be opted into.
- `"revoked"` (bool) or `"revoked_versions"` (list) — pull-back. A
  revoked version is never offered; a staged-but-not-applied copy
  is discarded automatically at the next check; a client that
  already applied it is offered the existing rollback, with the
  reason. Pull-back is a feed publish, not a code deploy — it must
  work when the release itself is broken, because the check path is
  the *old* client's code reading a new feed.

### The rollout sequence (process — the release checklist)

`internal` (owner only) → `early` (opt-in users) → `general` in
steps (25% → 50% → 100%, at least 48 hours per step, each step
gated on no new crash signature in the feedback reports — "no
signal" is not "no problem": the owner looks before each step).
Each step is a feed publish (manual, signed, as today) — no
auto-promotion, ever. `rollout_pct: 100` is only ever published
after the stepped sequence; a first publish at 100% is forbidden
by this checklist, not by code — a mistaken publish is still a
*deliberate* publish, and the process is the guard.

### Mac

The Mac updater (Phase 7, `core/health/updater_mac.py`) reuses the
same feed fields — the same signed manifest gates both platforms.
If a Mac build predates the rollout fields, it treats a manifest
without them as `rollout_pct: 100` (the old behaviour) until it is
updated; it never invents a cohort.

The updater verifies the `.sig` against the public key pinned
in `core/health/updater_verify.py` BEFORE parsing any field —
an unsigned, missing or wrong signature means "untrusted" and
nothing in the manifest is acted on. HTTPS only.

## The release checklist (the single checklist — follow in order)

Every release — including every rollout step — goes through
these steps, in this order, by hand, on the release machine.
Nothing here is automated, and no step is skipped because the
previous release went smoothly.

**Step 0 — go-live, first publish only (D-UPD-06).** The very
first live feed is a signed 1.0.0 manifest with NO newer
version in it: the current build, up to date. Publish that
first and verify an install on 1.0.0 reports "up to date"
before any newer version is ever offered. This proves the
signing and serving pipe with nothing at stake. Only then
does a newer version enter the feed.

**Step 1 — build the installer.** Run the installer workflow
(`.github/workflows/build-installer.yml`); it freezes the app
and builds the installer. The frozen app tree it produces is
`dist\vyuk`. That tree is NOT an update-zip source: it has no
`core/version.py`, so the zip builder refuses it, and an
installed frozen Windows copy cannot apply a tree update in
place anyway — it refuses honestly and tells the user to
download the new installer from
https://ththeaayur.github.io/VYUK/ and run it. For frozen
Windows installs the installer from this step IS the update;
publish it as the Release asset and point the feed at it.

**Step 2 — build the update zip (source-tree installs only).**
The tree zip serves source-checkout installs, whose package
root is a real source tree. Build it from the source checkout
for the release (with its signed install manifest in place),
never from `dist\vyuk`. From the repo root, on the release
machine:

```bat
python scripts\build_update_zip.py --tree . --out releases\ --verify
```

`--verify` runs the pre-publish verifier
(`scripts/verify_update_zip.py`) on the built zip before
printing the manifest fields, and **refuses to emit them
when verification fails** — zip-slip, credential paths,
`data/` contents, version mismatch, or a missing/unsigned/
wrong-key install manifest. A zip that fails verification
cannot reach the signing step: there are no manifest fields
to sign without it. The verifier also writes a record next
to the zip (`vyuk-update-<version>.zip.verify.json`); keep
it — Step 5 checks it. Record the printed `url` and `sha256`.

The zip shape is a bare tree (`core/version.py` at the zip
root, no wrapper folder) — that is what the extractor
expects. The builder writes the manifest fields for its
output; the URL is a feed field, not baked into the zip, so
re-running the builder with the real asset URL (Step 3)
does not change the zip bytes or its SHA-256.

**Step 3 — attach the zip to the GitHub Release.** Upload
`vyuk-update-<version>.zip` as a Release asset (D-UPD-05:
the update zip travels as a GitHub Release asset, never
from anywhere else). Copy the asset's HTTPS URL. If the URL
was not known at Step 2, re-run the builder with
`--url <asset URL> --verify` to get the final fields — the
zip itself is unchanged, so its SHA-256 stays the one from
Step 2.

**Step 4 — write the manifest.** Build it with
`core/install_polish.py: build_update_manifest()` — never
hand-edit the JSON and hope the bytes are canonical:

```bat
python -c "import json; from core.install_polish import build_update_manifest, update_manifest_bytes; m = build_update_manifest('1.1.0', url='<asset URL>', sha256='<sha256 from Step 2>', notes='One plain-language line about this release.', cohorts=['internal']); open('docs/update-feed/updates.json','wb').write(update_manifest_bytes(m))"
```

`update_manifest_bytes()` is the only canonicaliser (sorted
keys, tight separators) — the signature covers exactly the
bytes it writes. Rollout fields are validated, never
silently defaulted: a malformed `rollout_pct`, an unknown
cohort, or a non-bool `revoked` raises instead of becoming
a broken feed. The first publish of a version carries
`cohorts=['internal']` only — the owner first, nobody else.
Each later step re-runs this step with the next rollout
fields (`cohorts=['early']`, then `rollout_pct=25`, `50`,
`100`) and re-signs (Step 6).

**Step 5 — check the verification record.** Open
`vyuk-update-<version>.zip.verify.json` and confirm every
check passed, including `manifest_signed`. Do not sign a
manifest for a zip whose record is missing or failing —
the gate is this checklist plus the builder's refusal in
Step 2, not the signer: `packaging/sign_manifest.py` signs
whatever file it is given, so the record check here is
what stops a bad zip from reaching it.

**Step 6 — sign on the release machine (offline seed).** The
seed lives OFFLINE with the owner and is used by path only:

```bat
python packaging\sign_manifest.py docs\update-feed\updates.json --seed-file C:\path\outside\the\repo\vyuk-update-seed.hex
```

The script refuses unless the seed's public key matches the
pinned release key. The seed is never committed, never in CI,
never in a GitHub secret. This writes
`docs/update-feed/updates.json.sig` next to the manifest.

**Step 7 — publish to `gh-pages`.** Copy `updates.json` AND
`updates.json.sig` to the root of the `gh-pages` branch
(https://ththeaayur.github.io/VYUK/updates.json). Nothing
else on that branch changes. Publishing is an owner step —
no workflow, script, or agent ever publishes the feed.

**Step 8 — verify from an old build.** From a machine running
the OLD build: the update check must report the new version
as "available" with the right URL and SHA-256. From a
machine on the NEW version: the check must report "up to
date". If either is wrong, the feed is wrong — fix it by
re-publishing a corrected signed manifest, not by touching
the app. After a rollout step, also confirm the Home line
shows the offer (or stays silent for installs outside the
step) and that the "What's new" line appears once after the
update is applied.

**Step 9 — roll out, one signed publish per step.** Repeat
Steps 4–8 for each rollout step (`internal` → `early` →
25% → 50% → 100%, at least 48 hours per step, owner looks
before each step). No auto-promotion, ever.

## After a bad rollout — the bad-version-store constraint

If a version turns out bad in the field, pulling it back is a
feed publish (`revoked: true`, Step 4–8). But re-publishing
the SAME bytes afterwards buys nothing: the bad-version
store is keyed by (version, zip SHA-256), so a client that
already marked that version bad refuses the identical zip
again, and `apply_staged()` refuses a same-version rebuild.
**A fixed build ships as a NEW version** (1.1.0 → 1.1.1),
never as a re-published 1.1.0. The new version's zip has a
different SHA-256, so it is offered and applies normally.

## Key-rotation drill (loopback only — U-16)

The drill proves the rotation path works WITHOUT touching
the real key. It runs on loopback with a throwaway dev
keypair, and it is automated as part of the Phase 5 proof
(`tests/test_updates_phase5_e2e.py::test_key_rotation_drill`):

```bat
python packaging\sign_manifest.py --generate-keypair
```

That prints a dev seed and its public key and writes nothing.
Then, on loopback only: sign a test feed with the dev key
(`packaging/sign_manifest.py <manifest> --allow-dev-key`),
serve it, and check with the OLD pin (the feed must report
"untrusted") and with the NEW pin (it must report "up to
date"). A tampered feed under the new pin must still report
"untrusted". The signer refuses any key but the pinned one
unless `--allow-dev-key` is passed, and `--allow-dev-key`
prints DEV-ONLY — a release feed is never signed that way.

The real rotation, when it is ever needed, is a two-release
job: ship the new public pin inside an app update first, and
sign feeds with the new key only after that build is the
oldest in the field. Builds in the field distrust every feed
signed with the new key until the pin ships inside them.

## Key custody

The release key's private seed lives OFFLINE with the owner.
It is not in this repo, not in CI, not in any GitHub secret,
and no procedure here will ever ask for it to be pasted into
chat, a ticket or a file inside the tree. If the seed is lost,
a NEW keypair can be generated (`packaging/sign_manifest.py
--generate-keypair`), but a new key is useless until its public
half is pinned in `core/health/updater_verify.py` and shipped
inside an app update — builds in the field distrust every feed
signed with it until then. Rotation is therefore a two-release
job: ship the new pin first, sign feeds with the new key only
after that build is the oldest in the field. See
`packaging/README.md`.
