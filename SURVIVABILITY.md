# What happens if the owner stops

*Dated: 2026-12-05. Phase 19 item 1 (D4). This page contains no
secret — it says where custody is, never the values.*

## What keeps working

The app on users' PCs keeps working: it is a local app, and nothing
it does day-to-day depends on the owner being alive. GitHub Releases
keeps serving the last installer, the GitHub Pages site keeps serving
the download page and the privacy policy, and the update feed keeps
answering "up to date" — all $0 infrastructure with no server to
switch off. The Google OAuth client keeps working until Google
changes it or the verification lapses; the local brain, Whisper,
and all on-device features keep working indefinitely.

## What stops

- **New releases.** Building and signing a release needs the owner
  (the release key's seed lives offline with the owner — see
  `LICENCE_CUSTODY.md` for the custody model, not the values).
- **Google verification renewals.** The OAuth consent screen and
  verification are tied to the owner's Cloud project.
- **Store listings.** Chrome Web Store / Edge / Firefox accounts
  are the owner's.
- **Support and triage.** The feedback loop is a manual triage file
  (see `docs/FEEDBACK_TRIAGE.md`) — nobody reads it unless someone
  picks it up.

## What a stranger needs in week one

1. `CONTRIBUTING.md` — the clean-machine build → run → test
   sequence, verified by running it.
2. `docs/CODE_HEALTH.md` — the three fragile seams, with
   file:line evidence.
3. `ARCHITECTURE.md` — the map (correction pass dated 2026-12-05;
   sections flagged UNVERIFIED need a Windows PC to verify).
4. The decision history: `~/workspace/VYUK-code-gaps-plan.md` and
   `~/workspace/VYUK-code-gaps/` (linked from the README).
5. The accounts: the owner holds the Google Cloud project, the
   GitHub organisation, the store accounts, and the offline release
   seed. Their custody is recorded in `LICENCE_CUSTODY.md` and the
   installer plan — where they live, not the values.

## What is deliberately NOT promised

No second maintainer, no foundation, no paid support, no handover
to a named person. This page makes the project *survivable* by a
stranger; it does not recruit anyone. If nobody picks it up, the
last release keeps working on users' PCs, and that is the honest
answer — not a promise of continuity, but a statement of what
does not break.
