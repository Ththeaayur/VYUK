# VYUK homepage — staging copy (NOT live until published)

This folder holds the STAGING copy of the homepage. Nothing here
is live: the site visitors see is https://ththeaayur.github.io/VYUK/,
served from the `gh-pages` branch. Publishing is a deliberate,
manual OWNER step at release time — copy `index.html` to the root
of the `gh-pages` branch, never automatic, never from a dev branch.

## What is here

- `index.html` — the full new homepage, built from
  `~/workspace/VYUK-website-content.md` (hero, what it does /
  does not do, privacy, download, FAQ, contact, footer). Dark
  first with a teal accent; a light theme follows the visitor's
  system setting. The page shows the visitor's own system first
  (small script reorders the download cards; without JavaScript
  Windows is shown first).
- The copy follows the spec's "Things that must stay true": the
  homepage and privacy-policy addresses are unchanged, and the
  stale "It cannot read your email" line is NOT carried over —
  the page says VYUK can read and reply to email when you
  approve it.

## What is still a placeholder (and what unblocks each)

- **Windows download file, size, SHA-256** — there is no real
  Release asset yet (installer Phase 1 has no green runner run,
  no measured sizes, no draft Release). The Windows card says
  so explicitly and its button is an in-page anchor, not a
  download link. Unblocked by: a green Phase 1 runner run and
  a draft Release with the real `VYUK-Setup-6.3.0.exe`, its
  measured size and SHA-256. Do NOT fill in "about 800 MB" —
  that was plan arithmetic, never a measurement.
- **VirusTotal link** — no link is invented. The page says a
  scan will be linked with the release. Unblocked by: the
  release build being scanned and the real report URL.
- **SmartScreen / Gatekeeper screenshots** — the walkthrough
  TEXT is real ("More info" → "Run anyway"; Mac right-click →
  "Open"), but the screenshots are marked "coming with the
  release". Unblocked by: a real-Windows (and real-Mac) run
  that captures the actual warning screens.
- **Mac download** — honest "coming soon", no dead link. The
  Mac .dmg does not exist yet. Unblocked by: the Mac installer
  track producing a real .dmg, size and SHA-256.
- **Hero image** — the spec names `renders/home-orb-512.png`
  (rendered from the app's own home-orb painter), but that file
  does not exist anywhere in the repo. The page currently uses
  a pure-CSS circle as a temporary visual stand-in and carries
  an HTML comment marking the slot. Unblocked by: rendering
  the real home-orb image into `renders/home-orb-512.png` and
  referencing it from the page. Do NOT hotlink an image.
- **Privacy-policy link** — the page links the LIVE policy at
  https://ththeaayur.github.io/VYUK/privacy-policy.html. At
  publish time, change it to the relative `privacy-policy.html`
  (same branch, same address). Note: the live policy itself is
  STALE on email reading — it still says "Mail reading is NOT
  part of the free product: VYUK cannot read, search, or
  summarise your mail", while the app (Phase 14) reads and
  replies to mail with approval. The policy must be corrected
  and republished BEFORE the homepage goes live or Google
  verification is submitted; the homepage must not go live
  pointing at a policy that contradicts it. (The worktree
  `PRIVACY.md` is only half-fixed: its body now describes mail
  reading, but its scopes section still says "It does NOT ask
  to read your mail".)

## Publishing (owner step, at release time)

1. Confirm every placeholder above is filled from the real
   release (or consciously left as an honest placeholder).
2. Copy `index.html` to the root of the `gh-pages` branch.
   Change the two privacy-policy links to relative
   `privacy-policy.html`.
3. Verify the live page: both download buttons point at real
   release files, the version/size/SHA-256 match the Release,
   and no placeholder text survives except the ones the owner
   has explicitly accepted.

## Gates

`tests/test_install_phase5_page.py` asserts: the page parses
as HTML; no stale email line; no invented size or SHA-256 and
no VirusTotal link; the placeholders are present; every `href`
resolves to a real file, a live URL, or a labelled in-page
placeholder — never a dead link.
