# VYUK Browser Bridge — store listing copy

Same text for Edge Add-ons, Firefox AMO and the Chrome Web Store
(adjust only the store's own field lengths).

## Name

VYUK Browser Bridge

## Short description (132 chars max)

Lets VYUK, your on-device voice assistant, see the page you are
on and click what you ask for — in the browser you already use.

## Full description

VYUK is a voice assistant that lives on your PC. This add-on is
how VYUK works in your browser — the one you already use, with
your tabs, logins and extensions right where you left them.

Tap "Connect to VYUK" once. After that, when you ask VYUK to do
something in the browser — open a page, click a button, fill in
a form, read what's on the page — the add-on does it in the tab
you are looking at. Nothing restarts, nothing signs out, no
separate browser.

What it does:

- Reads the page you are on, only when you ask VYUK to do
  something there.
- Clicks, types and navigates at your direction, in your tabs.
- Asks you first, on each new site, before working there — you
  allow sites one at a time, and you can take a site back any
  time in the browser's own extensions page.

What it never does:

- It never reads a password, never types one, and never reads
  what you typed into any field.
- It never solves a captcha — that click is always yours.
- It never sends a message, pays, deletes or downloads anything
  without asking you first.
- It never runs when VYUK is not running, and it holds no data
  between your requests: what VYUK knows lives in VYUK on your
  PC, not in the add-on.

The add-on talks only to VYUK on your own PC (a local program,
over your PC's own loopback connection). No browsing data, no
page content and no personal data leaves your PC for the add-on
to work. See the privacy disclosure for the full statement.

## Single purpose

Connect the user's own browser to VYUK, the on-device voice
assistant on the same PC, so VYUK can read and act on pages at
the user's direction.

## Permission justifications (paste into each store's
## justification field)

- `nativeMessaging` — the whole bridge: the add-on talks to
  VYUK on the same PC through the local native-messaging host.
  Without it there is no VYUK link at all. No data leaves the
  machine; the host is local-only.
- `scripting` — read the page (observe) and click/fill (act) on
  demand, per command. No persistent content scripts: injection
  is on-demand, per command, which is the least-privilege shape.
- `tabs` — list, switch, create and close tabs, and get the
  active tab to act on. `tabs` alone does not read page content.
- `activeTab` — act on the tab the user is looking at right now
  after they ask VYUK, without a broad host grant.
- `alarms` — keep the add-on awake across idle gaps during a
  task (1-minute wake, created at task start, cleared at task
  end, never all day).
- `storage` — remember which sites the user allowed, so a
  restart rebuilds that list instead of losing it.
- `optional_host_permissions` (`https://*/*`, `http://*/*`) —
  requested per site, at first use, only when the user asks VYUK
  to act on that site. The add-on never asks for a site the user
  is not using. The install warning stays minimal (no "all
  websites" warning at install).
- Not requested: `cookies` (pages are already signed in — the
  add-on never needs to read cookie values), `history` (tab
  titles cover what the user is looking at), `debugger` (never —
  the add-on drives pages through the DOM, not the debugger).
