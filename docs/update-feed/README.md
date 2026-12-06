# VYUK update feed — staging copy (NOT live until published)

This folder holds the STAGING copy of the update feed. Nothing
here is live: the feed the app actually reads is
https://ththeaayur.github.io/VYUK/updates.json, served from the
`gh-pages` branch. Publishing is a deliberate, manual step at
release time — never automatic, never from a dev branch.

## What is here

- `updates.json` — the feed manifest for the CURRENT release
  (6.3.0). Its bytes are canonical (sorted keys, tight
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
{"version": "6.3.0", "notes": "..."}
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

## Publishing a new release (release machine only)

1. Build the update zip for the new version and attach it to
   the GitHub Release. Record its URL and SHA-256.
2. Write the new manifest with
   `core/install_polish.py: build_update_manifest()` — or edit
   this file and re-canonicalise it (sorted keys, tight
   separators, no trailing newline drift: the signature covers
   the exact bytes).
3. Sign it with the offline release seed:

   ```bat
   python packaging/sign_manifest.py docs/update-feed/updates.json --seed-file C:\path\outside\the\repo\vyuk-update-seed.hex
   ```

   The script refuses unless the seed's public key matches the
   pinned release key. The seed is never committed, never in CI,
   never in a GitHub secret.
4. Copy `updates.json` AND `updates.json.sig` to the root of the
   `gh-pages` branch (https://ththeaayur.github.io/VYUK/
   updates.json). Nothing else on that branch changes.
5. Verify from a machine running the OLD build: the update check
   must report the new version as "available" with the right
   URL and SHA-256 — and an install on the new version must
   report "up to date".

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
