# VYUK release checklist — installer side

The per-release checklist for shipping a VYUK installer. Do the steps
in order; each step names its owner and its blocker, if any. Nothing
here is a substitute for the updates track's checklist — that one
lives in `docs/update-feed/README.md` (feed go-live, building the
update zip, signing, publishing) and this one does not repeat it.
Step 7 below points at it instead.

This checklist lives in `installer/` in the repo, per D-INST-15 (a):
a release checklist that lives outside the repo drifts from the
release it governs.

## Decisions this checklist records

- **D-INST-02 — download page hosting: (a) GitHub Pages site.**
  The one download place is https://ththeaayur.github.io/VYUK/
  (decided-within-plan; the owner has not locked D-INST-02). The
  README points there and nowhere else. The installer itself is a
  GitHub Release asset; the page links to it once it exists.
- **D-INST-15 — release checklist home: (a) `installer/` in the
  repo.** This file. (Decided-within-plan; the owner has not locked
  D-INST-15.)
- **D-INST-10 — WAIT for Google verification before any public
  release.** No public release, no published draft, until
  verification passes. See step 2 and Launch blockers.
- **D-INST-11 is superseded by D-UPD-02 (updates track).** The
  plan's D-INST-11 recommendation was (a) "everyone gets it at
  once, rollback covers failures". The updates track replaced it
  with a stepped rollout — internal → early → 25% → 50% → 100%,
  at least 48 hours per step — recorded in step 7 and specified
  in `docs/update-feed/README.md`. A first publish at 100% is
  forbidden by that checklist.

## Honest-entry rule

No size, SHA-256, or VirusTotal link in this file or on the
download page is real until it is measured from a real release
asset. Placeholders below are marked TBD and must never be
presented as measured values. Phase 1 is NOT done in the plan's
sense — no green runner run, no measured sizes U-1/U-2/U-3, no
draft Release asset — so steps 1, 3 and 4 are blocked on it.

## The checklist

### 1. Green installer workflow run on the release branch

- **Owner:** the workflow (`.github/workflows/build-installer.yml`),
  triggered by the owner — the workflow file cannot land or run
  from this cell; the owner pushes the branch and triggers the run
  manually.
- **Do:** a green run on the release branch, then record the
  measured sizes U-1/U-2/U-3 (installer, frozen app, Whisper
  snapshot) from that run's output.
- **Blocker: BLOCKED-ON-PHASE-1.** No green runner run exists yet,
  so U-1/U-2/U-3 are TBD. Do not copy sizes from any earlier build
  (the 1.57 GB build #11 figure is stale and unreproducible).
- **Gate:** the run must pass the workflow's own gates, including
  the 2 GiB per-asset cap check — an installer at or over 2 GiB
  cannot be published as a Release asset at all.

### 2. Draft Release published by a human — only after Google verification passes

- **Owner:** a human (the owner). The workflow never publishes.
- **Do:** the workflow's Release step (verified present in
  `.github/workflows/build-installer.yml`: `softprops/action-gh-release@v3.0.4`,
  tag `v6.3.0`, `draft: true`) creates a DRAFT Release with the
  installer as an asset. A human publishes that draft — and only
  after Google verification passes (D-INST-10).
- **Blocker:** Google verification (see Launch blockers). Until it
  passes, the draft stays a draft.
- **Gate:** confirm the published Release carries the installer
  asset from the green run in step 1, not an older build.

### 3. VirusTotal scan per release, link on the download page

- **Owner:** a human (the owner).
- **Do:** scan the release installer on VirusTotal and put the
  result link on the download page.
- **Blocker: BLOCKED — no real asset exists yet.** There is no
  VirusTotal link to quote; do not invent one and do not link a
  scan of any other file.

### 4. SHA-256 + size on the download page, from the real asset

- **Owner:** a human (the owner), from the published Release asset.
- **Do:** take the SHA-256 and size from the real published
  installer and put both on the download page, next to the
  download button.
- **Blocker: BLOCKED — no real asset exists yet.** Both values are
  TBD until step 2 publishes. Do not quote the v6.2.0 rollback
  hash in `RELEASE_v6.3.0.md` here — that hash is the v6.2.0
  source tree, not this installer.

### 5. SmartScreen screenshots refreshed when the installer changes

- **Owner:** a human (the owner), on real Windows.
- **Do:** on a real Windows 10/11 machine, install from the
  release asset and refresh the SmartScreen screenshots on the
  download page (the "Windows protected your PC" → "More info" →
  "Run anyway" sequence in `docs/installing-vyuk.md`) whenever the
  installer changes.
- **Blocker: OWED — real-Windows task.** No release asset exists
  to screenshot yet, and no screenshot has been taken on real
  Windows.

### 6. Changelog updated

- **Owner:** the release author.
- **Do:** confirm `RELEASE_v6.3.0.md` is current for the release
  being shipped, and add a short addendum if it is not.
- **State at Phase 5:** `RELEASE_v6.3.0.md` exists, names v6.3.0,
  and is current for the 6.3.0 feature set as built in the lab
  (gaps arc GAPS-1–30, retention, click-anywhere, social Phase 1,
  tool count 654 → 755). It does NOT yet record the delivery
  vehicle — the Slim installer, the 4-step wizard, first-run
  downloads, or the update feed — so at release time add a short
  addendum covering those, plus the measured installer size and
  SHA-256 from step 4 once they exist. Its "Still owed" section
  (field check, Groq key, offline signing-key copy) stays as is
  until those items close.

### 7. Feed publish — per `docs/update-feed/README.md`, Steps 0–2

- **Owner:** a human (the owner) — the signing step runs on the
  release machine with the offline release seed; it is never in
  CI, never in a GitHub secret, never committed.
- **Do:** follow `docs/update-feed/README.md` "Publishing a new
  release": build the update zip, attach it to the GitHub Release,
  write the new manifest, sign it, copy `updates.json` AND
  `updates.json.sig` to the root of the `gh-pages` branch, and
  verify from a machine running the OLD build.
- **Rollout (D-UPD-02, supersedes D-INST-11):** internal (owner
  only) → early (opt-in users) → general in steps of 25% → 50% →
  100%, at least 48 hours per step, each step gated on no new
  crash signature in the feedback reports ("no signal" is not
  "no problem" — the owner looks before each step). Each step is
  a feed publish; no auto-promotion, ever. `rollout_pct: 100` is
  only ever published after the stepped sequence.
- **Blocker:** the feed's `.sig` does not exist yet (it can only
  be made with the offline seed), and the update zip does not
  exist yet — both wait on a real release build (step 1). The
  staging feed in `docs/update-feed/` must NOT be copied to
  `gh-pages` until the `.sig` exists.

### 8. Dry run, then release build

- **Owner:** a human (the owner) on real Windows, with the
  workflow.
- **Do:** the launch sequence is dry run → release build → Google
  verification → store listings → public release. This phase owns
  the dry run and the release build: install the release build on
  a clean Windows machine, run the field checklist, and record
  the demo-video take from that build (the video is a
  verification input — see Launch blockers).
- **Blocker: BLOCKED-ON-PHASE-1.** No release build exists to dry
  run until step 1 greens.

## Launch blockers — recorded, not built

These are not build tasks. They gate the public release and they
are owned by the owner, not by any phase. Their current states:

### Google verification

- **State:** consent screen homepage/privacy URLs set; Gmail,
  Calendar and Generative Language APIs enabled; 7 scopes saved,
  none Restricted (Sensitive: `gmail.send`, `calendar.events.readonly`,
  `calendar.events`, `generative-language.retriever`;
  Non-sensitive: `userinfo.email`, `userinfo.profile`, `openid`).
- **Still owed:** Publish app out of Testing, submit verification,
  demo video. The demo video must be recorded on a release build
  after a dry run (step 8) — it cannot be recorded from a source
  checkout. The submission checklist lives in
  `docs/google-verification/console-checklist.md`.
- **Gate (D-INST-10):** nothing is published until verification
  passes — not the draft Release (step 2), not the download page
  button, not the feed (step 7).

### Store listings (browser extension)

- **State:** none exist yet. The extension ships inside the
  installer; the listings are a distribution step, not a build
  step. Chrome Web Store is a $5 one-time fee; Edge and Firefox
  listings are $0.
- **Still owed:** create the listings. Until they exist, the
  extension is sideloaded by the installer and Chrome can disable
  it — the download page must not claim otherwise.
