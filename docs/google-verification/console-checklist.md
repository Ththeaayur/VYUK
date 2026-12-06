# Google Cloud Console checklist — Phase 1 verification

Do these steps in Google Cloud Console, signed in as the owner
of the VYUK Cloud project. The code in this branch is already
written for the outcome; these steps are what only a human
with Console access can do. Do them in order — the tier tag
read in step 3 decides whether step 4's scope set survives.

## 0. Project

- Open Google Cloud Console → select the project.
  Current project: **`vyuk-515320`** (the Gemini OAuth client
  already lives here). If a dedicated project is preferred
  instead, create it first and move the OAuth client — do not
  run two VYUK OAuth clients in parallel.
- Confirm the project is set to **External** user type
  (APIs & Services → OAuth consent screen → User Type).
  Internal would lock sign-in to the owner's Workspace.

## 1. Enable the APIs

APIs & Services → Library, enable each of these (all free,
per-user quota):
- Gmail API
- Google Calendar API
- Generative Language API (Gemini)

## 2. The OAuth client

APIs & Services → Credentials → the existing Desktop-app
OAuth client (project `vyuk-515320`). Confirm:
- Application type: **Desktop app**.
- The client ID is the one the release build injects
  (`GEMINI_OAUTH_CLIENT_ID` at freeze time, Phase 0).
- Do NOT create a second client, and do NOT create a Web
  application client — the loopback flow needs a Desktop
  client, and a Web client fails with `invalid_client`.

## 3. Add the scopes and READ THE TIER TAG FOR EACH ONE

APIs & Services → OAuth consent screen → Scopes → Add scopes.
Add exactly these, then read the tier tag Console assigns to
each scope (Sensitive / Restricted). **The tag is binding** —
web pages disagree, Console does not. Record the tags here:

| Scope | Assumed tier | If the tag differs |
|---|---|---|
| `https://www.googleapis.com/auth/generative-language.retriever` | Unverified | If Restricted: the Gemini sign-in itself needs CASA — the cloud brain cannot ship at $0. Stop and re-plan. |
| `https://www.googleapis.com/auth/userinfo.email` | Non-sensitive | — |
| `https://www.googleapis.com/auth/userinfo.profile` | Non-sensitive | — |
| `openid`, `email`, `profile` | Non-sensitive | — |
| `https://www.googleapis.com/auth/calendar.events.readonly` | Sensitive | If Restricted: calendar reads need CASA — ship send-only + local calendar. |
| `https://www.googleapis.com/auth/calendar.events` | Disputed | If Restricted: ship calendar read-only first; evaluate `calendar.events.owned` as the write fallback. |
| `https://www.googleapis.com/auth/gmail.send` | Sensitive | If Restricted: sending mail needs CASA too — drop it, product becomes calendar-only. |
| `https://www.googleapis.com/auth/gmail.readonly` | Restricted | Phase 14 (14a, 2026-12-05): the owner reversed the exclusion — ADD it. Public release needs the annual CASA assessment; Testing-mode use is $0. |
| `https://www.googleapis.com/auth/gmail.compose` | Restricted | Phase 14 (14a): ADD it — drafts.create needs it (gmail.send alone does not reach drafts). Same CASA gate as gmail.readonly. |

Do NOT add `gmail.metadata`: RESTRICTED, and nothing in VYUK
needs headers-only reads.
Do NOT add `calendar.readonly`: replaced by the narrower
`calendar.events.readonly`.

## 4. Consent-screen details (needed for verification)

OAuth consent screen → Edit app, fill in:
- App name: **VYUK**
- User support email: the owner's email.
- App logo: the VYUK mark (assets/).
- Application home page: the GitHub Pages homepage URL
  (publish `docs/google-verification/homepage.md` first).
- Application privacy policy link: the GitHub Pages URL of
  `PRIVACY.md` (`privacy-policy.md`).
- Authorized domains: `github.io` (the Pages domain).
- Developer contact email: the owner's email.

## 5. Publish the app out of Testing (bootstrap, time-boxed)

OAuth consent screen → Publishing status: **Publish app**.
This escapes the 7-day Testing refresh-token expiry, but it
has two irreversible costs — read them before clicking:
- The app shows the "Google hasn't verified this app"
  warning until verification passes.
- A **100-new-user lifetime cap** applies to unverified
  published apps, and it is irreversible for this project.
This is a fuse, not a strategy: only publish once the
verification submission (step 6) is already in flight.

## 6. Submit for verification

OAuth consent screen → Submit for verification, with:
- The scope list from step 3 and a justification for each
  scope (one sentence each: calendar read for the briefing
  and the day view; calendar write for adding events the
  user approves; mail send for sending mail the user
  approves; Gemini + identity for the cloud brain sign-in).
- The YouTube demo video link (record from
  `demo-video-script.md`).
- The homepage and privacy-policy URLs from step 4.
Sensitive-scope verification is a free review; Google's
timeline is days to a few weeks. If Google asks for changes,
answer in the same submission thread — do not create a new
project.

## 7. After approval

- Re-record the demo video if Google asked for a clean take
  without the unverified-app warning.
- Tell the code side: the tier tags from step 3 are now known
  — if any scope came back Restricted, the $0 scope set in
  `core/google_signin.py` (VYUK_SCOPES) must be re-cut
  before the release build.
- The 100-user cap lifts once verification passes.

## Outcome (2026-12-03 — done in Console, user-approved)

- APIs enabled: Gmail, Calendar, Generative Language
  (Gemini API was already enabled).
- 7 scopes saved, NONE Restricted: Sensitive =
  `gmail.send`, `calendar.events.readonly`,
  `calendar.events`, `generative-language.retriever`;
  Non-sensitive = `userinfo.email`, `userinfo.profile`,
  `openid`. `gmail.readonly` / `calendar.readonly`
  NOT added.
- Decisive: `calendar.events` is Sensitive, not
  Restricted — calendar write survives at $0, and the
  $0 scope set in `core/google_signin.py` needs no
  re-cut.
- Still open from this checklist: step 4 (homepage +
  privacy URLs on GitHub Pages), step 5 (publish),
  step 6 (submit verification + demo video).
