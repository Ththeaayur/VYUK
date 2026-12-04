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
