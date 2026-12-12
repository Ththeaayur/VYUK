# VYUK Privacy Policy

Free product, $0 — no subscription, no VYUK account, no paid tier.
This policy describes what VYUK does with your data in the
current build. It is hosted on GitHub Pages (free) for the Google
OAuth verification process; the same wording lives in
`core/privacy_copy.py`, which is the single source for every
user-facing privacy sentence in the app.

## The short version

- **There is no VYUK server.** VYUK runs on your PC. There is
  nothing for us to leak, breach, or hand over — your data is
  not sent to Aayur, and there is no account to sign into.
- **Your memory stays on your device.** Settings, memories,
  notes, milestones, tokens, keys, receipts and the cost ledger
  live in VYUK's data folder on your PC and nowhere else.
- **By default, cloud features go to Google** — the Gemini
  cloud brain, Gmail, and Google Calendar, and only when you
  use a feature you chose. If you add your own provider key
  (BYOK), use research, or send a message such as WhatsApp,
  that request goes to the provider, site, or service you
  chose instead. Model and update downloads come from the
  hosts named in this policy.
- **Sending mail or adding a calendar event always needs your
  approval first** — in a popup, or by voice in a session you
  have proved. VYUK can never delete your mail or events.

## What stays on your device

Settings, memories, notes, your day journal, documents you
teach VYUK about, the knowledge graph, the tamper-proof audit
ledger of tool calls, and the cost ledger. Your voice stays on
this PC with the on-device (local) brain: speech is recognised
on-device and no audio or words go to a cloud brain to think.

OAuth tokens (Google sign-in, Gmail/Calendar) are stored on
your device in a protected envelope (Windows DPAPI where
available), never in plain text.

## What leaves your device, and where it goes

- **A cloud-brain turn** sends your words to Google's Gemini
  API to be understood, together with the facts VYUK needs to
  answer (from your on-device memory), a continuity digest, and
  anything you asked VYUK to read in that turn — screen, file,
  calendar, clipboard. Your name travels the same way when VYUK
  needs it to greet you or brief you.
- **Gmail and Calendar live at Google.** VYUK reads your
  calendar from Google and sends mail through Google, only
  after your approval. Mail reading works while the app is in Testing
  (or with your own Cloud project): VYUK can read, search, and
  summarise your mail when you ask, and save drafts. Public release
  needs Google verification first.
- **The local brain sends nothing to a cloud brain.** (Mail and
  calendar still live at Google and are read from there when
  you ask about them; anything you ask VYUK to send still goes
  where you send it.)

## About Google's use of your data — read this

**We do not promise that Google never uses your data to train
or improve its products.** Google's free-tier Gemini API terms
have historically allowed service-improvement use of API data,
unlike the paid tier. We have not verified Google's current
terms, and this policy will not claim "no training" until that
verification is done. What is true today: on a free Google
account, Google may use conversations to improve its products
and its reviewers may read some of them; a Google account with
billing turned on is not used that way. That is Google's
policy, not ours — and it is why the on-device brain exists:
with the local brain, your words never go to Google at all.

## Google sign-in and scopes

VYUK signs in with Google through Google's own OAuth flow, in
your browser. The free product asks for: your Google identity
(`openid`, `email`, `profile`), Gemini (`generative-language.
retriever`), calendar read/write (`calendar.events.readonly`,
`calendar.events` — subject to Google's tier ruling; see
COMMERCIAL_PHASE0.md), and sending mail (`gmail.send`).
It does NOT ask to read your mail.

## Revoking access

Sign out any time in Settings (or the first-run wizard): VYUK
deletes the local token and asks Google to revoke it. You can
also revoke VYUK's access at any time at
myaccount.google.com/permissions — that is the authoritative
revocation, and it works even if this PC is lost.

## Changes

This policy will change as VYUK changes — most importantly
when the one-tap Google sign-in (Phase 1) and the browser
extension (Phase 3) land. Changes will be noted here with a
date. Nothing in this policy is a promise about a feature that
does not exist yet.
