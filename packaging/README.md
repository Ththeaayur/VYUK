# Packaging — signing the update feed

VYUK's update feed is authenticated, not merely checksummed:
the update zip's SHA-256 travels inside the manifest, so the
manifest itself must be signed or a compromised feed host could
serve a hostile zip plus its matching hash. One offline Ed25519
release key signs the feed manifest, the shipped plugin manifest
and the install manifest. Its public half is pinned in
`core/health/updater_verify.py`; the private seed lives OFFLINE
with the owner and never enters this repo, CI, or any GitHub
secret.

## The tool

`packaging/sign_manifest.py` — stdlib plus `core/skill_signing.py`
for the Ed25519 implementation (the same RFC 8032 signing the
updater's verifier checks). It signs a manifest file's EXACT
bytes and writes the base64 detached signature to
`<manifest>.sig`.

```bat
python packaging/sign_manifest.py docs/update-feed/updates.json --seed-file C:\path\outside\the\repo\vyuk-update-seed.hex
```

The seed can also come from the environment
(`VYUK_UPDATE_SIGNING_SEED`, 64 hex chars). The script refuses
to sign when the seed's public key does not match the pinned
release key — a feed signed with the wrong key would be
distrusted by every shipped build, so the refusal is loud and
early. `--allow-dev-key` exists for tests only and prints
DEV-ONLY; a release feed must never be signed with it.

## New keypair (only if the original seed is lost)

```bat
python packaging/sign_manifest.py --generate-keypair
```

Prints a fresh seed + public key and writes NOTHING to disk;
the operator stores the seed offline. A new key is NOT a
drop-in replacement: its public half must be pinned in
`core/health/updater_verify.py` and shipped inside an app
update first — builds in the field distrust every feed signed
with it until that build is installed. Rotation is a
two-release job: ship the new pin, then sign feeds with the
new key only after the pin-carrying build is the oldest in
the field. The old key keeps signing feeds until then.

## The feed itself

The staging copy lives in `docs/update-feed/`; the live feed is
https://ththeaayur.github.io/VYUK/updates.json on the `gh-pages`
branch. The full publish procedure (manifest shape, signing,
copying to `gh-pages`, verifying from an old build) is in
`docs/update-feed/README.md`.
