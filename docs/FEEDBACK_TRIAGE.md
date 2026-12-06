# Feedback triage — the owner-side intake

*Phase 19 item 7 (D4). The owner-side list is a process, not a
server: exported reports land in one place, each with a status.
At volume it will need a real tracker, and this document says so
rather than pretending a file scales. $0: no hosted tracker.*

## Intake

1. A user exports a report (bug report or feature request) from
   VYUK — a file, built locally, previewed (redacted) and approved
   by the user before anything leaves. Nothing is auto-sent.
2. The user attaches the file to an email, or opens a GitHub issue
   with it attached (issue template: `.github/ISSUE_TEMPLATE/
   feedback.md` — the report's category + redacted words + version).
3. The owner copies the report into the triage table below with
   status **new**.

## Triage table

| ID | Date | Kind | Category | Summary (redacted words) | Version | Status | Notes |
|---|---|---|---|---|---|---|---|
| _—_ | _—_ | _—_ | _—_ | _—_ | _—_ | _—_ | _No reports yet._ |

Statuses: **new** → **confirmed** (reproduced, or agreed as a real
request) → **fixed** (the fix's commit named) → **won't fix** (the
reason named, in writing). A report never sits without a status,
and a status never changes without a note.

## What a report contains (and does not)

- Structured facts: category (wrong answer / did the wrong thing /
  did nothing / crashed / too slow) + which task (from the recent
  turn list) — no free text needed.
- The user's own words, redacted first (emails, IPs, paths, key
  shapes → type tags) and approved by the user — what they approved
  is exactly what ships, nothing more.
- No-content attachments: turn hash, crash signature, version.
- A report the user did not approve does not exist: the opt-in
  (`feedback_reporting_enabled`, default off) gates *recording*,
  not just sending.

## The redaction limit (honest)

A redaction engine is not perfect: a determined user can still type
a secret into a report and approve it (it is *their* secret, *their*
approval — the job is to make the leak visible before it ships, not
to make it impossible). Treat every incoming report as if it may
contain a secret anyway: never paste a report into a public issue
without re-checking it.
