# Demo video script — Google OAuth verification (Phase 1)

Google's sensitive-scope verification requires a YouTube demo
video showing the app using the requested scopes. This is the
script/shot list for that recording. Record on a clean Windows
machine, with the release build, in one continuous take where
possible; narrate plainly, no music, no jump cuts that hide a
step. Length target: 3–5 minutes. Upload as Unlisted to
YouTube and paste the link into the verification form.

## What the video must show (Google's checklist)

1. The app, the sign-in, and each requested scope being used
   in the app — not a slide deck, not a website mockup.
2. The OAuth consent screen as the user sees it (the scopes
   listed, the app name, the account picker).
3. Every scope in the submission, used on screen.

## Shot list

### 0:00–0:20 — The app, fresh
- VYUK open on Home. Narrate: "This is VYUK, a free voice
  assistant for Windows. There is no VYUK account and no
  subscription."
- Show Settings → Your world, "Not connected".

### 0:20–1:00 — One-tap sign-in (the consent screen)
- Click **Connect Google**.
- The system browser opens to Google's consent screen.
  Hold on it: show the app name (VYUK), the account picker,
  and the scope list — calendar, mail reading, mail sending.
- Pick the account, approve. Narrate: "One sign-in, once.
  VYUK asks for calendar access, permission to read my mail
  while the app is in Testing, and permission to send mail
  when I approve it."
- Back in VYUK: "Connected to Google as …" — show the
  status line.

### 1:00–2:00 — Calendar read (`calendar.events.readonly`)
- Say (or click): "What's on today?"
- VYUK reads the calendar and speaks/shows today's events.
  Narrate: "It reads my calendar to answer."
- Show the morning briefing listing today's schedule.

### 2:00–3:00 — Calendar write (`calendar.events`)
- Say: "Add a meeting tomorrow at 10 with Priya."
- The approval popup appears — approve it on screen.
  Narrate: "Adding an event always needs my approval first."
- Show the event on the calendar (open Google Calendar in
  the browser to prove it landed).

### 3:00–4:00 — Mail read (`gmail.readonly`)
- Say: "Read my latest email from Priya."
- The browser opens to Gmail and the inbox list is visible
  on screen. The message from Priya is opened — the reviewer
  can see the sender, the subject, and the message body.
- VYUK reads the message aloud and shows a short written
  summary of it on screen, in its own words.
  Narrate: "VYUK can read my mail when I ask. It shows me
  the message and reads me a summary — and it never deletes
  anything."
- The reviewer must be able to see: the Gmail inbox list
  with the message visible in it; the opened message itself
  (sender, subject, body); VYUK's spoken summary and the
  written summary on screen; and that nothing was deleted,
  moved, or changed.

### 4:00–5:00 — Mail send (`gmail.send`)
- Say: "Send an email to Priya saying I'll be there at 10."
- The approval popup appears — approve it on screen.
  Narrate: "Sending mail always needs my approval first."
- Show the sent mail in Gmail's Sent folder in the browser.

### 5:00–5:30 — What it does NOT do
- Narrate, over the Home screen: "VYUK can read my mail
  while the app is in Testing — and it can never
  delete mail or events."

## Recording notes

- Use a test Google account with a few real calendar events
  and one real contact; no real personal mail on screen.
- Do NOT show any client secret, API key, or token file.
- If the consent screen shows the "Google hasn't verified
  this app" warning (unverified, pre-verification), record
  anyway and narrate the Advanced → Go flow — but submit
  the verification first and re-record after approval if
  Google asks for a clean take.
- Keep the raw recording; Google may ask for a re-upload
  with a different link, never a re-record of the whole flow.
