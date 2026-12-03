# VYUK Browser Bridge — store submissions (commercial Phase 3)

Prepared, not submitted. Nothing here pays anything or uploads
anything. Submitting is the owner's job, in the browser, with the
owner's store accounts.

## What ships where

| Store | Cost | Manifest | Status |
|---|---|---|---|
| Microsoft Edge Add-ons (Partner Center) | $0 | `manifest.edge.json` | Ready to upload once the listing copy below is pasted |
| Firefox Add-ons (AMO) | $0 | `manifest.firefox.json` | Ready to upload once the listing copy below is pasted |
| Chrome Web Store | **$5 one-time** developer registration (Google, per developer account, not per extension, no yearly fee) | `manifest.chrome-store.json` | **Needs the owner**: pay the $5, then upload. Do not pay from any agent run. |

Ship Edge + Firefox first ($0). Chrome is the only money in the
entire browser design, one-time, owner-side, never charged to the
user. Chrome sideload (Load unpacked) is testing/beta only — no
auto-update, dev-mode nags — not the consumer path.

## The extension-id chicken-and-egg (read before uploading)

The native-messaging host manifest (`com.vyuk.browser_host.json`)
admits extensions only by id, in `allowed_origins`:

    "allowed_origins": ["chrome-extension://<id>/"]

The id is only known **after** first publish. Sequence:

1. Upload the store manifest (no `"key"` — the store assigns the
   id; the repo's `browser_extension/manifest.json` keeps its
   pinned `"key"` for unpacked/dev installs only, and store
   builds MUST strip it — `build-host-manifest.py --strip-key`
   does this).
2. Read the assigned id from the store dashboard (Chrome and
   Edge assign different ids; Firefox uses the `gecko.id` in
   `manifest.firefox.json`, known in advance).
3. Bake the id(s) into the installer:
   `python browser_extension/store/build-host-manifest.py --chrome-id <id> --edge-id <id> --out browser_extension/com.vyuk.browser_host.json`
   then re-run `register_browser_host` on every VYUK start (it
   already re-writes the manifest + registry keys each start),
   so an id change propagates without a reinstall.
4. Verify on real Windows: install the store extension in the
   live profile, tap "Connect to VYUK", and confirm VYUK reports
   connected. A wrong id fails silently with "host not registered"-
   style errors — the connect widget surfaces an id mismatch
   distinctly; check the id first when that appears.

Dev/unpacked builds keep the pinned `"key"` and a dev host
manifest with the dev id. Never ship the dev `"key"` to a store:
the store id will not match it.

## Submission checklist (per store)

1. Zip the extension dir with the store manifest as
   `manifest.json` (Edge/Chrome) or the Firefox manifest as
   `manifest.json` (AMO). Do not include `store/` or
   `host_launcher.c` in the zip — the store package is the
   extension only.
2. Paste the listing copy from `listing.md` (name, short +
   full description, permission justifications).
3. Paste the privacy disclosure from `privacy.md` (single
   purpose, local-only). Chrome/Edge/AMO each have their own
   privacy-policy field — the same text goes in all three.
4. Icons: the stores require a 128px icon (Chrome also 16/48).
   **Still owed**: no icon asset exists in the tree yet. Do not
   submit with a placeholder — make one 128px VYUK mark first.
5. Screenshots: one screenshot of the popup ("Connect to VYUK")
   and one of VYUK showing "Connected — VYUK can see your
   browser." Take them on real Windows after step 3 verifies.
6. Expect manual review for `nativeMessaging` + `scripting`
   (budget 1–3 weeks Chrome; Edge/AMO usually faster). Submit
   the minimal v1, add permissions one at a time — never bundle
   a permission the v1 listing does not justify.

## What the extension does NOT do (review + privacy)

No remote code. No cookies, no history, no debugger. No input,
password or form value ever leaves the page. No data leaves the
machine at all for browser control: extension ↔ native host
(stdio) ↔ VYUK on 127.0.0.1. The only network the extension
touches is the page the user is already on.
