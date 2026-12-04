# Commercial Phase 1 — one Google consent

Branch: `commercial-phase1` (from `commercial-phase0` ee9e4ac).
Nothing pushed. Hard constraints: $0, no embedded Chromium,
no VYUK account / Stripe / licence. Full plan:
`~/workspace/VYUK-commercial-plan-revised.md`.

## What Phase 1 changed

### 1. One consent (core/google_signin.py, new)
There was one "Connect to Google" button per flow, doing
different things: Gemini sign-in (VYUK's own client, six
scopes, `data/gemini_token.json`) and Gmail/Calendar sign-in
(the user's own Cloud project, four scopes,
`data/google_token.json`). Now there is one entry point —
`google_signin.connect_all()` — one browser consent against
VYUK's own Desktop-app client (project `vyuk-515320`), one
combined $0 scope set, saved to BOTH token files at once.
The two token files stay separate: signing out of the cloud
brain (`gemini_oauth.disconnect`) never disconnects Calendar,
and disconnecting Calendar (`google_services.disconnect`)
never signs out the brain.

The $0 scope set (`VYUK_SCOPES`): the six Gemini scopes +
`calendar.events.readonly` + `calendar.events` + `gmail.send`.
`gmail.readonly` is RESTRICTED (paid annual CASA) and stays
OUT of the default — the one-tap sign-in cannot read or search
mail. `calendar.readonly` is replaced by the narrower
`calendar.events.readonly`. The old four-scope set lives on
as `BYOK_SCOPES`, Advanced only.

`gemini_oauth.connect()` now delegates to the merged consent
(lazy import — the sign-in module imports it), so no future
caller can resurrect the second flow by accident.

### 2. Loopback PKCE flow (core/google_services_token._run_flow)
The library already did the hard part: google-auth-oauthlib
1.5.0 (pinned) auto-generates a per-attempt `code_verifier`
and sends the S256 `code_challenge` in `authorization_url()`,
then passes the verifier in `fetch_token()`. The flow now
calls `run_local_server(host="127.0.0.1", port=0,
prompt="consent", include_granted_scopes="true")`:
redirect is `http://127.0.0.1:<ephemeral port>/`,
`access_type=offline` (set by `authorization_url()` — it is
what makes Google issue a refresh token; without it the
sign-in works once and dies at the first expiry),
`prompt=consent` (the user always sees the consent screen
and can pick the account), `include_granted_scopes=true`
(a reconnect adds scopes to the old grant instead of
replacing it).

The client secret: the pinned library's `fetch_token()`
reads `client_config["client_secret"]`, so a secretless
desktop config does not work with this library version — the
secret is bundled with the release build exactly as Phase 0
set up (freeze-time injection, never in the repo). A desktop
OAuth client secret is extractable from any desktop binary
by design; Google's desktop-app model treats it as public.
No server is built to "hold" it — there is no server.

### 3. Token lifecycle
- Refresh-on-load (30s timeout) — unchanged.
- Unrecoverable refresh failure (`invalid_grant` — revoked,
  or a Testing-mode token past its 7 days) now DELETES the
  token file and says so in the detail
  (`_is_unrecoverable_refresh_error`,
  `_delete_token_file`). The old behaviour kept the dead
  file, so Settings kept showing "Connected" while every
  load failed the same way forever. Network/timeout/5xx
  failures are NOT unrecoverable — the file stays.
- `reconnect()` (core/google_signin.py): re-runs the consent
  only — no revoke, no delete first. Distinct from Disconnect
  (revoke + delete). The world card has a Reconnect button.
- Account replacement: no multi-account support. The world
  card warns BEFORE starting the flow (a QMessageBox naming
  the account that would be replaced), and `connect_all()`
  names the replaced account in its returned message.
- Auth errors: the 120-char `_short()` cut is gone from all
  remaining auth paths (`_load_credentials_detailed`,
  `_resolve_service`). Calendar/Gmail tool errors still use
  `_short()` — those are spoken API errors, not auth, and
  the truncation there is deliberate.

### 4. UI — one Connect, everywhere
- Onboarding sign-in page: "Continue with Google" now runs
  the merged consent; the "What this unlocks" list adds the
  calendar/mail sending. Codes check is the merged
  sign-in's.
- Onboarding Google-services page: the button is now
  "Connect Google" and runs the same merged consent; the
  connected line names what is on (calendar + mail sending,
  no mail reading).
- Settings → Your world: "Connect Google" runs the merged
  consent (with the replace-account warning); new
  "Reconnect" button; "Disconnect" still disconnects
  Calendar/Mail only. The Advanced box has its own
  "Connect with my own project" button (BYOK flow,
  BYOK_SCOPES, mail reading included).
- Settings cloud-brain row: "Continue with Google" also
  runs the merged consent; its Sign out stays Gemini-only.
- Copy (core/privacy_copy.py): CONNECTED_OK no longer
  promises mail reading; WORLD_CARD and
  GOOGLE_SERVICES_SUBTITLE say one-tap sign-in is here,
  not coming.

### 5. Verification assets (prepared, NOT submitted)
- `docs/google-verification/homepage.md` — homepage content
  for GitHub Pages ($0); publish as `index.md` with
  `PRIVACY.md` beside it as `privacy-policy.md`.
- `docs/google-verification/demo-video-script.md` — shot
  list for the verification video (consent screen, calendar
  read, calendar write with approval, mail send with
  approval, what it does NOT do).
- `docs/google-verification/console-checklist.md` — the
  exact Console steps, including the scope table and what
  each tier-tag ruling means.

## What still needs the user (Console — nothing here
## can do it)

### RESOLVED 2026-12-03 — scopes + APIs (user-approved,
### done in Console while the code work was running)

- **APIs enabled**: Gmail API, Calendar API, Generative
  Language API (26 APIs total now). Gemini API was
  already enabled.
- **7 scopes saved, NONE Restricted** — the $0 scope set
  survives as designed:
  - Sensitive: `gmail.send`, `calendar.events.readonly`,
    `calendar.events`, `generative-language.retriever`
  - Non-sensitive: `userinfo.email`, `userinfo.profile`,
    `openid`
  - `gmail.readonly` / `calendar.readonly` NOT added.
- **Decisive result: `calendar.events` is Sensitive, not
  Restricted** — calendar write survives at $0. The
  "disputed" tag from Phase 0 is settled.
- The 7 saved scopes are exactly the 9 requested scopes
  in `core/google_signin.py::VYUK_SCOPES`, with Google
  collapsing the aliases (`email` → `userinfo.email`,
  `profile` → `userinfo.profile`).

### Still open

1. **Consent-screen details + publish**: homepage and
   privacy-policy URLs (GitHub Pages — the homepage
   draft is in `docs/google-verification/homepage.md`),
   then publish out of Testing (note the irreversible
   100-user cap) and **submit for verification** with
   the demo video.
2. **The empirical quota test** (COMMERCIAL_PHASE0.md
   unknown 1): two Google accounts, one project, watch
   AI Studio usage. Code + docs say the pool is shared
   per project; the test settles it. Do NOT run it against
   the real project with real users until the result is
   known.
3. **Record the demo video** from the script in step 5.
4. **Client secrets**: the "VYUK Desktop" OAuth client
   still has TWO enabled client secrets (Console warned
   to disable/delete the old one; nothing was changed
   during the walkthrough). Decide which one the frozen
   build injects and disable the other.

## Still unverified (hard rule)

- No Windows visual check of the changed UI surfaces
  (onboarding pages, world card Reconnect/BYOK buttons,
  cloud-brain row) — Linux offscreen Qt tests only.
- The PKCE loopback flow has never run against a real
  Google account: no live consent has been completed with
  this code, and the `prompt=consent` /
  `include_granted_scopes` behaviour is library-verified
  (tests assert the URL parameters) not live-verified.
- Scope tier tags are RESOLVED (above, 2026-12-03);
  the quota test is still open. The verification itself
  has not been submitted.
- The freeze-injection path still has never run on a real
  Windows build machine (Phase 0, unchanged).

## Regression notes (this branch)

- The combined regression run
  (`test_commercial_phase0` + `test_commercial_phase1` +
  `test_r3oauth_build` + `test_loophole_batch8` +
  `test_google_services_transport`, 122 tests) has exactly
  the same failures as the Phase 0 baseline (97 tests):
  3 `OAuthValidateTests` (the venv has no
  `google-generativeai`, so `validate_token` always
  returns kind `library`), 1 order-dependent
  `test_done_page_legacy_key_claims_cloud` flake, and
  2 `test_google_services_transport` errors (the venv
  has no `google_auth_httplib2`). All pre-existing,
  none caused by Phase 1.
- Two tests were updated to the Phase 1 seam move (the
  behaviour changed by design, the test followed):
  `test_r3oauth_build.test_signin_flow_mocked_browser_step`
  now mocks `gst._run_flow` (the merged consent's browser
  step) instead of `gemini_oauth._run_flow`;
  `test_r3wizard_expand`'s Google-connect tests now gate
  on VYUK's own codes (`gemini_oauth_client_id`) and the
  "release build" copy; `test_commercial_phase0`'s
  auth-detail test now asserts the detail lives in
  `core/google_signin.py` with `gemini_oauth` delegating.
