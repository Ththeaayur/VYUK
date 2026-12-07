# VYUK Google verification submission pack

Written 2026-12-07. This is the complete writing for the Google OAuth verification submission: every text the form, the website, and the demo video need, in plain words, checked against the code and the live state.

## Read this first — the three things that decide whether this pack is correct

**1. It assumes the restricted scopes stay in the submission.** The pack covers 9 scopes: `openid`, `userinfo.email`, `userinfo.profile`, `calendar.events.readonly`, `calendar.events`, `gmail.send`, `gmail.readonly`, `gmail.compose`, `generative-language.retriever`. If the scope decision goes the other way and `gmail.readonly` + `gmail.compose` are dropped, delete the two Gmail justifications (§2.7–2.8), the Limited Use attestation (§4, Part 1), the mail-reading sentences in the app description, and the mail-reading video shot (§6).

**2. It asserts nothing about the security assessment.** Whether the CASA assessment applies is for Google's review team to classify at submission, from the architecture described in §3. No sentence in this pack says an assessment is or isn't required. If a line anywhere in the pack seems to imply one, it is a mistake — flag it, don't submit it.

**3. Two items are still to confirm before submission:**
- Whether disconnecting Google also deletes locally stored mail summaries, or whether summaries must be deleted separately from the app's memory controls. The verified disconnect behavior covers tokens only (keyring entries + token files). Until this is confirmed, the pack states neither way.
- The 7-day Testing refresh-token expiry is stated in §3.2. Once the app is verified and published, that expiry goes away.

## How to use this pack

- §1 (app description) and §2 (per-scope justifications) paste into the verification form.
- §3 (architecture and data flows) pastes into the form's architecture / data-flow description.
- §4 (Limited Use attestation + retention/deletion) pastes into the form's restricted-scope sections. Part 1 applies only if the restricted scopes stay.
- §5 (website copy) replaces the stale lines on the live site — same URLs, same paths.
- §6 (video shot) is inserted into `docs/google-verification/demo-video-script.md` after the calendar-write shot.
- §7 is the Console checklist addendum — the one owner step the pack adds.

---

# 1. App description for the verification form

Paste verbatim into the verification form's app description field.

> VYUK (Virtual, yet Universally Knowledgeable) is a free voice assistant for Windows. It lets anyone control their computer by speaking: opening apps, clicking, finding files, and managing email and calendar — in 9 languages. There is no VYUK account and no subscription.
>
> VYUK uses Google sign-in so the user can connect their own Google account once. With permission, it reads the calendar to answer questions and prepare the daily briefing, adds calendar events only after the user approves, reads mail when the user asks (or as part of the daily briefing if that is turned on), saves drafts, and sends mail only after the user approves. The user's words are sent to Google's Gemini API to be understood. VYUK never deletes mail or calendar events. There is no VYUK server; sign-in tokens stay on the user's own computer.

---

# 2. Per-scope justifications

Written for the 9 scopes VYUK currently requests. If `gmail.readonly` and `gmail.compose` are removed from the submission, delete sections 2.7 and 2.8. Nothing in this section states whether any additional review step applies; that classification is for the review team.

## 2.1. openid

**What it is:** the scope that proves the user signed in with Google.

**Why VYUK needs it:** one-tap sign-in. The user taps "Continue with Google", signs in in the browser, and VYUK receives proof of that sign-in — no VYUK account to create, no VYUK password, no subscription.

**Data it touches:** only the OpenID identifier for the signed-in Google account, used to link the sign-in session to the profile on this device.

**What VYUK never does:** never uses it to track the user, never shares it with anyone, never uses it for advertising. Sign-in tokens are stored on the device in a protected envelope (Windows DPAPI where available), never in plain text.

## 2.2. userinfo.email

**What it is:** the email address of the signed-in Google account.

**Why VYUK needs it:** so the app can show who is signed in — "Connected to Google as …" — and address the user by their own account instead of asking for a separate login.

**Data it touches:** only the account's email address, used on this device to identify the signed-in account. It is used for nothing except identifying the signed-in account on this device.

**What VYUK never does:** never shares it with any other party, never uses it for marketing, and never stores it on any server — no VYUK server exists.

## 2.3. userinfo.profile

**What it is:** the basic profile of the signed-in Google account — display name and profile picture.

**Why VYUK needs it:** to personalize the app: greeting the user by name and showing who is signed in, so the user can see at a glance which account VYUK is connected to.

**Data it touches:** only the display name and profile photo. It is used for nothing except personalizing the app on this device.

**What VYUK never does:** never shares the profile with anyone, never uses it for advertising, and never stores it on any server — no VYUK server exists. The profile is shown on this device only.

## 2.4. calendar.events.readonly

**What it is:** read-only access to the user's Google Calendar events.

**Why VYUK needs it:** to answer questions about the day — "What's on today?" — and to build the daily briefing, which lists the day's schedule.

**Data it touches:** event titles, times, attendees, and descriptions on the user's calendars, for the dates the user asks about.

**What VYUK never does:** never changes, creates, or deletes any event with this scope; never shares calendar data with anyone; never uses it for advertising. Calendar data is fetched from Google to this device when the user asks about it, and is not sent to any VYUK server — none exists.

## 2.5. calendar.events

**What it is:** permission to create and change Google Calendar events.

**Why VYUK needs it:** for the voice command "Add a meeting tomorrow at 10 with Priya". Without it, VYUK could read the calendar but never add anything to it.

**Data it touches:** only the event the user asks to create or change — its title, time, and attendees.

**What VYUK never does:** never deletes any event; never creates or changes an event the user did not approve — adding or changing an event always needs the user's approval first, shown on screen before anything is written; never shares calendar data with anyone. Reading the calendar is done under the separate `calendar.events.readonly` scope.

## 2.6. gmail.send

**What it is:** permission to send mail through the user's Gmail account.

**Why VYUK needs it:** for the voice command "Send an email to Priya saying I'll be there at 10". VYUK writes the message and sends it.

**Data it touches:** only the message the user dictates — the recipient, the subject, and the body.

**What VYUK never does:** never sends mail the user did not ask for; never sends without the user's approval first, shown on screen before anything is sent; never reads the inbox with this scope — reading mail is covered by `gmail.readonly`; never deletes any mail.

## 2.7. gmail.readonly

**What it is:** read-only access to the user's Gmail inbox.

**Why VYUK needs it:** so the user can ask about mail by voice — "Summarize my unread mail" — and so the daily briefing can include recent mail, if the user has the briefing turned on.

**Data it touches:** the messages the user asks about or the briefing summarizes — senders, subjects, and bodies. When VYUK reads or summarizes mail, that mail content is sent to Google's Gemini API to be understood; under Google's free-tier terms, Google may use those prompts for product improvement.

**What VYUK never does:** never deletes any mail; never sends mail with this scope; never shares mail content with anyone except Google's Gemini API.

## 2.8. gmail.compose

**What it is:** permission to create drafts in the user's Gmail account.

**Why VYUK needs it:** for the voice command "Draft an email to Priya saying I'll be there at 10". VYUK prepares the draft for the user to review. `gmail.send` alone cannot reach drafts, so without this scope VYUK could send mail but never prepare a draft first.

**Data it touches:** only the draft the user asks for — its recipient, subject, and body.

**What VYUK never does:** never sends a draft with this scope — sending needs `gmail.send` and the user's approval; never reads the inbox with this scope; never deletes any mail.

## 2.9. generative-language.retriever

**What it is:** access to Google's Gemini API — VYUK's cloud brain.

**Why VYUK needs it:** to understand the user's spoken words and answer questions, including questions about mail or calendar content the user asks about.

**Data it touches:** the user's words, and the facts needed to answer — including mail or calendar content in that turn, when the user asks about it. This brain runs at Google, not on the device.

**What VYUK never does:** never sells this data, and shares it with no one except Google's Gemini API; under Google's free-tier terms, Google may use prompts for product improvement. VYUK never fetches mail or calendar with this scope — it only receives what the user asks about.

---

# 3. Architecture and data flows

Draft text for the verification form's architecture / data-flow description. Written for the product as it exists today: the default sign-in path, the default brain, and the current scope set. It describes facts only. It makes no statement about whether a security assessment applies; that classification is for Google's review team.

## 3.1. Overall shape — a desktop app, no server

VYUK is a free voice assistant that runs as a desktop application on the user's own Windows PC. There is no VYUK account and no subscription.

There is no VYUK server. Nothing in VYUK sends user data to a VYUK server, because no such server exists. Every Google service VYUK talks to is a Google service, reached directly from the user's PC:

- the user's PC ↔ Google's authorization and token servers (sign-in);
- the user's PC ↔ the Gmail API (mail);
- the user's PC ↔ the Google Calendar API (calendar);
- the user's PC ↔ the Generative Language API, Google's Gemini API (the cloud brain).

No third-party sub-processor receives user data in the default path. No other company's server is involved at any point. The only endpoints in any flow below are the user's PC and Google.

## 3.2. Sign-in and token storage

Sign-in is one tap in the app: "Continue with Google". The app opens the user's system browser to Google's consent screen. The user signs in to Google and approves the requested scopes there. Google returns an authorization code to a loopback listener running on the user's own PC (PKCE flow). VYUK exchanges that code, using its baked-in Desktop-app OAuth client ID and secret, for an access token (about one hour) and a refresh token. The refresh token lets VYUK renew access silently; the user is not asked to sign in again for normal use.

While the app is in Testing, refresh tokens expire after 7 days, so the user signs in again weekly. Once the app is verified and published, that expiry goes away.

Tokens are stored on the user's device only, in a protected envelope (Windows DPAPI where available), never in plain text. The token files are `data/google_token.json` and `data/gemini_token.json` on the user's PC. Tokens are never sent anywhere except to Google's own servers, and never copied to any other machine or service.

On disconnect, VYUK removes the sign-in completely from the device: disconnect deletes the keyring entries, overwrites and unlinks the token files, and verifies the deletion. The user can also revoke VYUK's access from their Google account at any time.

## 3.3. Gmail data flow (API path)

When VYUK reads mail through the Gmail API, the flow is:

- the user's PC → Gmail API (Google): VYUK requests the messages the user asked about.
- Gmail API (Google) → the user's PC: the message content comes back to the device and is read or summarized there.

Mail is read when the user asks for it — for example, asking VYUK to read, search, or summarize mail — and as part of the daily briefing, if the user has that turned on. It is not read at any other time.

Sending mail and saving drafts work the same way in reverse: the user's PC → Gmail API (Google), and only after the user has approved that specific send or draft. Sending mail always needs the user's approval first. VYUK never deletes mail.

If the user asks VYUK about mail in a cloud-brain turn (see §3.5), the mail content for that turn is sent from the user's PC to Google's Gemini API, as described there. That is the only other place mail content goes: to Google, never to a third party.

## 3.4. Calendar data flow

The calendar flow is the same shape as mail:

- the user's PC → Google Calendar API (Google): VYUK requests the events the user asked about.
- Google Calendar API (Google) → the user's PC: the event details come back to the device.

Reading the calendar happens when the user asks — for example, "What's on today?" or the daily briefing, if the user has that turned on. Adding a calendar event goes the other way, the user's PC → Google Calendar API (Google), and only after the user has approved that specific event. Adding an event always needs the user's approval first. VYUK never deletes calendar events.

As with mail, if the user asks VYUK about calendar events in a cloud-brain turn (see §3.5), the relevant event details for that turn are sent from the user's PC to Google's Gemini API. That is the only other place calendar content goes: to Google, never to a third party.

## 3.5. Gemini / cloud-brain data flow

VYUK has two brains. Voice is transcribed on the device (Whisper), and routine turns can run on the local brain on the PC. When a turn needs the cloud brain, the flow is:

- the user's PC → Generative Language API, Google's Gemini API (Google): VYUK sends the user's words for that turn, together with the facts it needs to answer — selected facts from the on-device memory, a continuity digest, and anything the user asked VYUK to read in that turn (screen, file, calendar, or mail).
- Generative Language API (Google) → the user's PC: Gemini's reply comes back to the device, and VYUK speaks or shows it.

This means mail content does leave the device, and it is important to be exact about where it goes: when VYUK reads or summarizes mail in a cloud-brain turn, that mail content is sent from the user's PC to Google's Gemini API. It goes to Google. It does not go to any third party, and it does not go to any VYUK server, because none exists.

On Google's use of this data, we state the position plainly and make no promise we cannot keep: **we do not promise that Google never uses your data to train or improve its products.** Under the free tier, Google's terms allow use of prompts for product improvement. That is Google's use under Google's terms, not VYUK's use, and VYUK has no control over it.

## 3.6. Browser path — a secondary route to mail

VYUK can also read mail through the user's own Chrome, using its MV3 browser extension. This is a separate route from the Gmail API, and it is important to state that clearly: **this path uses no OAuth scope at all.** It is not covered by the OAuth scopes in this submission, and it does not depend on them.

How it works: the extension reads the rendered page in the user's own browser — one site at a time, only on sites the user allows, and only while a browser task is running. No page is read without a task, and no input, password, or form value ever leaves the page. The flow is:

- the user's Chrome (rendered page) → VYUK on the user's PC: the page content is read on the device.
- If the user then asks VYUK about that content in a cloud-brain turn, the relevant content is sent from the user's PC to Google's Gemini API, as in §3.5. Otherwise it stays on the device.

The user must already be signed in to the mail site in their own browser. VYUK never submits a login on the user's behalf.

## 3.7. What never leaves the device

The following never leave the user's PC:

- Voice audio and the transcribed words of a local-brain turn. Speech is recognized on-device, and for a local turn no audio or words go to any cloud brain.
- OAuth tokens (§3.2). They are stored on the device and sent only to Google's own servers.
- The on-device memory: the user's notes, preferences, and history that VYUK remembers. That store lives on the PC. Only selected facts from it are sent to Google's Gemini API as part of a cloud-brain turn, as described in §3.5, and only to answer that turn.

For a cloud-brain turn, the user's words and anything the user asked VYUK to read in that turn do go to Google's Gemini API (§3.5). For a local-brain turn, they do not go anywhere.

## 3.8. What happens on disconnect

Disconnecting Google in VYUK removes the connection from the device: the keyring entries are deleted, the token files are overwritten and unlinked, and the deletion is verified. After disconnect, VYUK holds no Google tokens and makes no further calls to the Gmail or Calendar APIs.

The user can also revoke VYUK's access from their Google account at any time, which stops access from Google's side regardless of what is on the device.

Locally stored material — the on-device memory, notes, and summaries VYUK has kept on the PC — stays on the user's PC, under the user's control, and can be deleted from inside the app's memory controls. Whether disconnecting Google also deletes locally stored mail summaries is not stated here either way — see the to-confirm item at the top of this pack.

---

# 4. Limited Use attestation and retention & deletion

This section covers the restricted scopes in the submission: `gmail.readonly` and `gmail.compose`. If those scopes are dropped from the submission, delete Part 1; Part 2 still applies to the remaining scopes.

## 4.1. Limited Use attestation

VYUK uses restricted Google user data — mail read through `gmail.readonly`, and drafts saved through `gmail.compose` — only for the user-facing features described in this submission: reading, searching, and summarizing the user's mail when the user asks about it; the daily briefing, if the user has it turned on; and saving drafts the user asks VYUK to write. The data is used for nothing else.

VYUK does not sell restricted Google user data. It does not use it for advertising, and it does not use it to build advertising profiles.

No human at VYUK reads restricted Google user data. There is no VYUK server and no support access to user data. The only exceptions are if disclosure is required by law, or if the user consents to it.

Restricted data is not transferred to any other party except as needed to provide the feature itself. The only transfer is to Google's own Gemini API, which processes the user's request — for example, summarizing a message the user asked about. Mail content is not sent to any other service. Content sent to Gemini is handled under Google's own terms for the free tier, which allow Google to use prompts to improve its products.

## 4.2. Retention and deletion

VYUK retains Google user data only on the user's own PC. Sign-in tokens are stored on the device in a protected envelope (Windows DPAPI where available), never in plain text. Mail summaries, on-device memory, and ledgers are stored locally on the PC. There is no VYUK server, so nothing is retained on any server.

Tokens are kept until the user disconnects. Other locally stored data is kept until the user deletes it from the app's memory controls. There is no fixed retention period, and no automatic expiry beyond the user ending the connection.

To delete it, the user disconnects Google in Settings. Disconnect deletes the keyring entries, overwrites and unlinks the token files (`data/google_token.json` and `data/gemini_token.json`), and verifies the deletion. The user can also revoke VYUK's access from their Google account at any time, which stops VYUK from reaching their Google data. Locally stored memory, summaries, and ledgers can be deleted from the app's memory controls.

---

# 5. Corrected website copy

## 5.1. Homepage line

The stale line on the live homepage (`gh-pages` branch, `index.html` — replace this):

> It cannot read your email. Mail reading is not part of the free product.

Replacement text (paste verbatim):

> It can read your email while the app is in Testing. VYUK can read, search and summarise your inbox when you ask, and save drafts. Public release needs Google verification first.

Change note: the first two sentences are the repo's already-written wording from `docs/google-verification/homepage.md`, kept verbatim. The last sentence is changed from that file's "public release needs Google verification and a security assessment first" — the security-assessment clause is removed because whether an assessment is required is undecided until Google's reviewers classify the app at submission; the replacement asserts nothing about it either way.

Where to apply it: replace the stale line on the live homepage. The homepage URL itself must not change — it is registered on the OAuth consent screen.

## 5.2. Privacy-policy paragraph

Replacement paragraph (paste verbatim into the live privacy policy, replacing the pre-Phase-14 mail-reading lines):

> **Gmail and Calendar live at Google.** VYUK reads your calendar from Google and sends mail through Google, only after your approval. Mail reading works while the app is in Testing (or with your own Cloud project): VYUK can read, search, and summarise your mail when you ask, and save drafts. Public release needs Google verification first.

Free-tier disclosure (unchanged — keep exactly as it stands in `PRIVACY.md`):

> **We do not promise that Google never uses your data to train or improve its products.**

Change note: the paragraph follows the repo's `PRIVACY.md` wording verbatim, with one change — "Public release needs Google verification and a security assessment first" becomes "Public release needs Google verification first", for the same reason as §5.1: the assessment question is undecided until classification. The free-tier disclosure is quoted unchanged and must stay in the policy alongside this paragraph.

Where to apply it: republish the corrected policy to the live site (`gh-pages` branch, `privacy-policy.html`). The URL and path must not change — they are registered on the OAuth consent screen.

---

# 6. Missing demo-video shot

Insert this shot into `docs/google-verification/demo-video-script.md` **after the calendar-write shot and before the mail-send shot**. It is the shot the script is currently missing: mail reading is only narrated in the closing section, never shown on screen, and Google requires every scope in the submission to be shown used on screen. This shot demonstrates the `gmail.readonly` scope in use.

## The shot

**Timestamp: 3:00–4:00 — Mail read (`gmail.readonly`)**

On screen, in one continuous take with no cuts:

1. VYUK is on the Home screen. The user says: "Read my latest email from Priya."
2. The browser opens to Gmail and the inbox list is visible on screen. The message from Priya is opened — the reviewer can see the sender, the subject, and the message body.
3. VYUK reads the message aloud and shows a short written summary of it on screen, in its own words.

**Exact narration line** (spoken while the message is open on screen):

> "VYUK can read my mail when I ask. It shows me the message and reads me a summary — and it never deletes anything."

**What the reviewer must be able to see in this shot:**

- The Gmail inbox list, with the message visible in it.
- The opened message itself — sender, subject, and body on screen.
- VYUK's spoken summary of the message, and the written summary shown on screen.
- That the mail was read in response to the user's spoken request, and that nothing was deleted, moved, or changed.

Note on what this shot proves: the message is shown open in Gmail as proof it exists, and VYUK's own spoken and written summary as proof it read it. That is the honest demonstration of mail reading as the user experiences it.

## Renumbering note

Inserting this shot shifts the shots after it by one minute: the mail-send shot becomes 4:00–5:00 and the closing "what it does not do" section becomes 5:00–5:30. Update those timestamps in the script when inserting. The script's recording notes still apply — use the test Google account with no real personal mail on screen, and do not show any client secret, API key, or token file.

---

# 7. Console checklist addendum — the one owner step the pack adds

Before submitting, in Google Cloud Console (project `vyuk-515320`):

1. **Add the two restricted scopes to the Console scope list** (APIs & Services → OAuth consent screen → Scopes), so the submission covers them: `https://www.googleapis.com/auth/gmail.readonly` and `https://www.googleapis.com/auth/gmail.compose`. The Console currently lists 7 scopes; the code requests 9. Read the tier tag Console assigns to each added scope — the tag is binding.
2. **Confirm the consent-screen details are filled in:** app name VYUK, user support email, app logo, homepage URL, privacy policy URL, authorized domains, developer contact email.
3. **Do not click Publish** until the submission is in flight. Publishing an unverified app carries an irreversible 100-new-user lifetime cap.
4. **Submit** for brand verification and data access verification in the Verification Center, with the YouTube demo-video link (Unlisted) and the texts from §1–§4.
5. **Answer follow-ups fast.** Slow replies stretch every timeline. Brand check: minutes if automated, 2–3 business days if a human reviews it. Sensitive scopes: up to ~10 business days. If the reviewers say the assessment applies, that is the point where the keep-or-drop decision on the two restricted scopes gets made with facts instead of guesses.

---

*Pack assembled 2026-12-07 from four parallel sections, checked on assembly: two inconsistencies found and fixed (the Testing 7-day refresh-token expiry was missing from the sign-in description; the disconnect/summaries wording disagreed between sections and is now stated neither way, per the to-confirm item). If the scope decision changes, see the notes at the top of this pack before using any section.*
