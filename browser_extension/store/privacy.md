# VYUK Browser Bridge — privacy disclosure

Single purpose: connect the user's own browser to VYUK, the
on-device voice assistant on the same PC, so VYUK can read and
act on pages at the user's direction.

## What the add-on collects

Nothing. The add-on collects no personal data, no browsing
history, no page content and no credentials, and it sends
nothing to any server — there is no server. What VYUK knows
about a page lives in VYUK on the user's PC, not in the add-on,
and only while the user asked VYUK to do something there.

## What leaves the user's PC

Nothing for the add-on to work. The add-on talks only to VYUK
on the same PC: the browser launches a small local program
(the native-messaging host), which talks to VYUK over the PC's
own loopback connection (127.0.0.1). No browsing data, no page
content and no personal data is transmitted to VYUK's maker or
to any third party by the add-on.

## What the add-on can see, and when

Only while a VYUK task is running, and only on sites the user
allowed, one site at a time. The add-on reads the page the user
is on (links, buttons, text) so VYUK can act on it, and it
never reads the value of any input, password or form field —
only the field's name, never what was typed into it.

## What the add-on never does

- Never reads or types a password.
- Never solves or bypasses a captcha.
- Never sends a message, pays, deletes or downloads anything
  without the user being asked first.
- Never runs when VYUK is not running.

## Data retention and deletion

The add-on stores only the list of sites the user allowed, on
the user's own PC (browser storage). Removing the add-on
removes that list. There is nothing stored anywhere else to
delete, because nothing was ever sent anywhere.
