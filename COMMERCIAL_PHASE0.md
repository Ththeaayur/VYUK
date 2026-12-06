# Commercial Phase 0 — what changed, what is still unknown

Branch: `commercial-phase0` (from main `4c29ecb`). Nothing pushed.
Hard constraints: $0 (no cost to the user, no ongoing cost to
Aayur), no embedded Chromium, no VYUK account / Stripe / licence.
Full plan: `~/workspace/VYUK-commercial-plan-revised.md`.

## What Phase 0 changed

- **Dead buttons are gone.** The onboarding "Connect Gmail and
  Calendar" button and the wizard "Continue with Google" button
  are hidden when the codes they need are not in the build at
  all — a button that can only return `_NO_CODES` is a dead
  button. The status lines say the connection is coming in a
  release update, and Skip / Continue-without-signing-in still
  work.
- **BYOK is Advanced-only.** The Client ID / Client secret paste
  boxes and the Cloud Console guide in Settings → Your world now
  live behind an "Advanced: use your own Google Cloud project"
  toggle, collapsed by default. The Connect button stays in the
  normal UI. The Advanced text says mail reading works only
  through your own project today.
- **Packaging injection.** `installer/vyuk.spec` reads
  `GEMINI_OAUTH_CLIENT_ID` / `GEMINI_OAUTH_CLIENT_SECRET` from
  the build machine's environment and bundles them as
  `_internal/vyuk_oauth_codes.json`; `core/packaged_oauth.py`
  reads them at runtime in frozen builds only, and
  `core/gemini_oauth.py` falls back to them. With
  `VYUK_REQUIRE_OAUTH_CODES=1` the freeze FAILS loudly when
  either code is missing. `installer/check_oauth_codes.py
  --require` is the pre-freeze gate. `doctor.py` gains
  `check_oauth_codes` (FAIL on a frozen build without codes,
  WARN on a source run without them).
- **Plaintext gap closed.** `GEMINI_OAUTH_CLIENT_SECRET` added
  to `SECRET_ENV_KEYS` (`core/config_env.py`).
- **Real auth errors.** Google auth failures now surface the
  full error text (`_auth_detail`, `core/google_services_
  helpers.py`) instead of a 120-char cut — in
  `google_services_token.connect()`, the credential-load detail,
  and `gemini_oauth.connect()` / `validate_token()`.
- **Honest copy.** README no longer claims "No API key to fetch"
  or "sign in with Google … no key to paste". `core/privacy_copy.py`
  (WORLD_CARD, GOOGLE_SERVICES_SUBTITLE, new MAIL_NOT_INCLUDED):
  mail reading isn't part of the free product. The Home MESSAGES
  glance says so instead of "Nothing unread." when Google is not
  connected. `PRIVACY.md` written (no "no training" claim — see
  below).
- **Quota claim corrected.** `core/gemini_oauth.py` no longer
  claims quota stays on the user's own Google account.

## Decisive unknown 1 — Gemini quota attribution

**What the code + docs establish (no user credentials used):**
Gemini API quotas are per Google Cloud PROJECT, not per user,
key, or account (Google's official quotas docs; corroborated
on discuss.ai.google.dev: "limits are actually applied per
project, not per API key or account"). VYUK's OAuth client is
one shared project (`vyuk-515320`), and `build_bearer_client()`
(`core/gemini_oauth.py`) sends only `Authorization: Bearer` —
no `x-goog-user-project` header anywhere in `core/` or `gui/`.
So every user's cloud usage very likely draws from ONE shared
free-tier pool. The old "same free tier as a key" claim is
therefore removed from the code and the UI.

**What still needs the user (empirical test, ~15 minutes):**
1. Create a throwaway Google Cloud project with the Gemini API
   enabled, and a second Google account (or ask a friend) —
   two accounts, one project.
2. Sign VYUK's cloud brain in as account A, run ~10 cloud
   turns; then sign in as account B, run ~10 more.
3. Watch the project's usage in Google AI Studio / Cloud
   Console (APIs & Services → Dashboard → Generative Language
   API → Quotas): if both accounts' usage lands in the ONE
   project counter, attribution is shared — confirmed.
   If each account shows its own counter, attribution is
   per-user and the $0 cloud story stands as originally hoped.
4. Do NOT run this test against the real `vyuk-515320` project
   with real users until the result is known — a shared pool
   can be drained by one heavy user.

**If shared (expected):** local brain is the real product,
cloud is a best-effort bonus; Phase 4 adds the
quota-exhaustion → local fallback. No code in Phase 0 changes
the quota behaviour.

## Quota attribution test — protocol (Phase 18 §5c, design only — do not run it)

This protocol supersedes the sketch above (steps 1–4): the
setup is decided — the test runs against the real `vyuk-515320`
project with test users A and B (owner decision, 2026-12-03;
B enrolled, 2 test users / 100 cap). The sketch's caution
stands for REAL users: no public users until verification
passes — a shared pool can be drained by one heavy user. This
plan designs the test; no agent runs it, and no agent signs
in as the owner (D-QUOTA-5).

### D-QUOTA-1 — the hypothesis, written down before the run

- **H0 (shared):** 10 turns as A + 10 turns as B consume ONE
  pool — the project's Generative Language API counter rises
  by ~20 turns' worth regardless of who signed in.
- **H1 (per-user):** each account's usage is counted
  separately — the counter distinguishes the accounts.
- **The distinguishing counter:** Cloud Console → APIs &
  Services → Dashboard → Generative Language API → Quotas,
  the project's request counter (before/after, below). Honest
  limit, stated in advance: if Console shows only a project
  counter with no per-account split, H1 is unfalsifiable from
  that counter alone and the result reads as H0-by-instrument —
  the test then proves "one pool is all we can see", which is
  enough to run the product as local-first.

### D-QUOTA-2 — the controlled run

- Same scripted turns for A and B (same prompts, same model),
  same Pacific day, no other usage of the project during the
  run (no other test user, no demo, no background turn).
- **Model (pinned):** the default live model, `gemini-3.8-live`
  (config `model_name`). Live and text models have separate
  quotas — the script uses one model family only.
- **Script (10 turns, identical for A and B):** short spoken
  turns, one per line — "What is two plus two?", "What is the
  capital of France?", "Say hello in three languages.",
  "What day is it today?", "Count from one to five.",
  "What is the largest planet?", "Translate 'thank you' to
  Hindi.", "What is five times six?", "Name one colour of the
  rainbow.", "What is water made of?"
- **Instrument:** the app's own cost ledger (Phase 18 §4a) —
  per-turn token counts from `data/cost_ledger.sqlite3`, or
  record token counts by hand if the ledger is unavailable.
  Record before/after counters from the Cloud Console for the
  project. 10 turns each is enough to see a pool move, small
  enough not to burn the day's allowance.

### D-QUOTA-3 — the confounds, named in advance

- Token counts differ per turn (a long answer costs more than
  a short one) — the script fixes the prompts.
- Live vs text quotas differ — the script uses one model
  family (`gemini-3.8-live` only).
- The free tier resets at midnight Pacific — the run stays
  inside one Pacific day.
- Testing-mode refresh tokens die after 7 days
  (`invalid_grant`, `core/google_services_token.py`) —
  re-sign-in before the run if needed, and record it.

### D-QUOTA-4 — the decision the result drives

- **If shared (H0):** mitigation is local-first + rate
  limits + the BYOK escape hatch (§4a–§4b) — and the
  first-run copy must never promise "your own free allowance".
- **If per-user (H1):** the copy can say so, and the cap
  design (§4a) still stands (BYOK users need caps regardless).
- Either way the result is written into this file and the
  privacy screen (§4f) with the date and the counters — a
  measurement, not a claim.

### D-QUOTA-5 — who runs it

The owner, on their Windows PC, with accounts A
(phoenixaayu05@gmail.com) and B (knowledgep2008@gmail.com).

### Results (fill in after the run)

| | Before | After | Delta |
|---|---|---|---|
| Project request counter (Generative Language API) | — | — | — |
| Ledger tokens, A (10 turns) | — | — | — |
| Ledger tokens, B (10 turns) | — | — | — |
| Pacific date of run | — | | |
| Verdict (H0 shared / H1 per-user) | — | | |

## Decisive unknown 2 — scope tier tags

Read these off Cloud Console (APIs & Services → OAuth consent
screen → Scopes) when the scope is added — the tag Console
assigns is binding; web pages disagree.

| Scope | Assumed tier | If the tag differs |
|---|---|---|
| `gmail.send` | Sensitive | If Restricted: sending mail needs CASA too — drop it, product becomes calendar-only |
| `gmail.readonly` | RESTRICTED (dropped from the $0 default) | If Sensitive after all: mail reading is back on the table for Phase 1 — revisit |
| `calendar.events.readonly` | Sensitive | If Restricted: calendar reads need CASA — ship send-only + local calendar |
| `calendar.events` | Disputed (Sensitive per some, Restricted per others) | If Restricted: ship calendar read-only first; evaluate `calendar.events.owned` as the write fallback |
| `generative-language.retriever` | Unverified | If Restricted: the Gemini sign-in itself needs CASA — the cloud brain cannot ship at $0 |

## What Phase 1 needs from the user

1. **Google Cloud project access** — owner access to the VYUK
   Cloud project (`vyuk-515320`) or a new dedicated project, to
   add the scope set and read the tier tags above.
2. **The empirical quota test** (unknown 1) — or an explicit
   decision to proceed as local-first without it.
3. **A privacy-policy URL** — `PRIVACY.md` from Phase 0 hosted
   on GitHub Pages ($0), plus a homepage; Google verification
   requires both.
4. **A demo video** (screen recording) for the verification
   submission.
5. **Decision:** the $5 Chrome Web Store one-time fee is Phase 3,
   not Phase 1 — no money needed now.

## Still unverified (hard rule)

- No Windows visual check of the changed UI surfaces
  (onboarding pages, world card Advanced toggle, Home MESSAGES
  glance) — Linux offscreen Qt tests only; the user must see
  them on real Windows before any merge.
- No frozen-build check: the injection path (`vyuk.spec` +
  `check_oauth_codes.py --require`) has never run on a Windows
  build machine — the spec hook is AST/source-verified only.
- The empirical quota test (unknown 1) has NOT been run.
- Scope tier tags (unknown 2) have NOT been read off Console.
