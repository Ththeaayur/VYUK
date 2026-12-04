# VYUK for Mac — release notes (template)

> Fill in the `{{...}}` placeholders for each release. Nothing in this
> file is a surprise step: the download size, the Gatekeeper steps,
> and every first-run download are stated here before the user
> installs anything (plan §7 exit: no surprise steps).

## Download

- **Version:** {{VERSION}} (released {{DATE}})
- **File:** `VYUK-{{VERSION}}-mac.dmg` — **{{DMG_SIZE}}** (SHA-256: `{{DMG_SHA256}}`)
- **Works on:** macOS 15 Sequoia and up, on **both** Intel and
  Apple Silicon Macs — one download, universal2. No other download is
  needed for your chip.
- **What it is:** VYUK, the voice assistant that controls your
  whole desktop by voice. Free — no account, no subscription.

## Install (2 minutes)

1. Open the `.dmg` file you downloaded.
2. Drag **VYUK** into the **Applications** folder.
3. Eject the disk image.

## First launch — read this first, it is normal

**VYUK for Mac is not notarized, because notarization costs
$99/year and VYUK is free.** Your Mac will therefore stop the
first launch and say it cannot check VYUK for malicious
software. That is expected — it is your Mac doing its job on an
app it has never seen, not a sign that anything is wrong.

**What to click (the supported way — about 6 steps, no Terminal):**

1. Double-click VYUK in Applications. Your Mac blocks it.
2. Open **System Settings → Privacy & Security**.
3. Scroll down to the **Security** section. You will see a message
   about VYUK being blocked, with an **Open Anyway** button.
4. Click **Open Anyway**, then enter your Mac admin password when
   Apple asks for it. VYUK opens.
5. Done — your Mac remembers this, so VYUK opens normally from
   then on.

Two things to know: the **Open Anyway button only stays there for
about 1 hour** after the blocked launch — if it has disappeared,
double-click VYUK again to make it come back. And the admin
password prompt comes from Apple itself, in the System Settings
flow; VYUK never asks for your admin password.

**If Open Anyway does not work, or the button has expired:**
open Terminal and run this one command, then launch VYUK
normally:

```
xattr -rd com.apple.quarantine /Applications/VYUK.app
```

This removes the download flag from your copy of VYUK only.
It does not change any system setting.

**If you have no admin password:** Open Anyway cannot be
authorised without one, and the steps above will not work for
you. Run VYUK from source instead — it carries no download flag,
so Gatekeeper never fires:

```
git clone https://github.com/Ththeaayur/VYUK.git
cd VYUK
python3 main.py
```

You need Python 3.12. That is the fallback, and it is also how
the app is tested.

**What VYUK will never ask you to do:** never turn Gatekeeper
off system-wide to install VYUK. If any guide tells you to
disable your Mac's security to run an app, do not follow it —
the steps above are the whole install.

## What downloads on first run

- **Whisper (voice hearing, ~484 MB): already inside the .dmg.**
  Nothing to download — VYUK can hear you from the first launch.
- **Local brain model (~1.1 GB): only if you pick the on-this-Mac
  brain.** It downloads once, with a progress bar, when you
  choose it in setup. If you pick the cloud brain instead, it
  never downloads.
- **Voices:** streamed as needed, a few MB at a time.
- **Nothing else downloads without you choosing it.** There are
  no silent downloads after first launch.

## Permissions — your Mac will ask, one at a time

The first time VYUK needs something, macOS asks you — once per
permission, in plain words, at the moment it is needed:

- **Microphone** — so VYUK can hear your voice commands.
- **Screen Recording** — so VYUK can read your screen when you
  ask it about something on it, and click what you name.
- **Accessibility** — so VYUK can drive the keyboard, mouse and
  windows by voice.
- **Incoming network connections** — so your phone can be a remote
  for VYUK over your home network. If you click Deny, the phone
  remote will not work; you can allow it later in
  System Settings → Network → Firewall.

VYUK explains each one in the app before the system prompt
appears, and never asks twice for the same permission in one
session. If you deny one, the feature that needed it says so
plainly and tells you where to turn it on — it never pretends
to work without it.

## Updating

Download the newer `.dmg` and drag VYUK to Applications again,
replacing the old copy. Your data — memory, settings, routines —
lives in `~/Library/Application Support/VYUK/` and is kept when
you replace the app.

## Uninstalling

Drag VYUK from Applications to the Trash. Your data stays in
`~/Library/Application Support/VYUK/` unless you delete that
folder yourself — uninstalling the app never deletes your data.

## If something goes wrong

- **"VYUK is damaged" / the app will not open after Open Anyway:**
  try the `xattr` command above, then launch again. If it still
  will not open, run from source (above) and report what your
  Mac showed.
- **Voice does not hear you:** check System Settings →
  Privacy & Security → Microphone → VYUK is on.
- **Clicks do not land:** check System Settings →
  Privacy & Security → Accessibility → VYUK is on.
- **Screen questions get no answer:** check System Settings →
  Privacy & Security → Screen Recording → VYUK is on.
- **Google sign-in says the app is not verified:** VYUK's Google
  verification is still pending — this is not a Mac problem, and
  it affects Windows too. Local features keep working; sign-in
  opens when verification passes.
- **Crash:** VYUK's opt-in crash report sends only a signature
  of the crash (never your screen, files, or words). Report it
  at https://github.com/Ththeaayur/VYUK/issues with your macOS
  version and chip (Apple menu → About This Mac).
