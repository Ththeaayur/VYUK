# Legal gaps — privacy policy vs what VYUK actually does

*Phase 19 item 8. Status: GAP LIST + QUESTIONS, not legal advice.
Nothing in this document is legal advice, and no wording here is
blessed as legally sufficient. Only a lawyer can bless DPDP/GDPR
wording. Dated 2026-12-05, branch `wave2-track-b-phase13-19`.*

## D1 — Sentence-by-sentence check of PRIVACY.md (93 lines)

Evidence: `PRIVACY.md` vs `core/privacy_copy.py` (the single source),
`core/google_services.py` / `core/google_services_calendar.py` /
`core/google_services_gmail.py`, `core/terms.py`, the Phase 18
privacy-ledger design (not yet landed — see the note on G3).

| # | Policy sentence | Verdict | Evidence / fix |
|---|---|---|---|
| S1 | "There is no VYUK server." | **Holds** | No server exists in the tree. Feedback is a user-exported file, not an upload; the update feed is GitHub Pages (see G2). |
| S2 | "Your memory stays on your device." | **Holds** | Settings/memories/tokens live in VYUK's data folder; DPAPI envelope where available. |
| S3 | "What leaves your PC goes to Google, and only to Google." | **Stale** | See G2: the browser extension (native-messaging host, local), the update feed (GitHub Pages — a fetch, not a send, but a destination that is not Google), and any future BYOK provider (Phase 11) are not Google. **Draft fix:** "What leaves your PC goes to Google for cloud features, and to GitHub Pages only to check for updates. Nothing else leaves the machine." (Owner-approved, dated — do not ship unilaterally.) |
| S4 | "Sending mail or adding a calendar event always needs your approval first." | **Holds** | Confirm gate (`core/confirm_gate.py`); `send_email` / calendar writes are in `_CONFIRM_GATE_TOOLS`. |
| S5 | "VYUK can never delete your mail or events." | **STALE — events** | `core/google_services_calendar.py:737` `cancel_event` is a registered tool (`core/funnel/tools_handlers_pack_core2.py:516`) and calls `svc.events().delete(...)` (:794). VYUK CAN delete calendar events (confirm-gated, but it can). Mail: no delete call found in `core/google_services_gmail.py` — that half holds. **Draft fix:** "VYUK can never delete your mail. It can cancel a calendar event only when you approve it." |
| S6 | "A cloud-brain turn sends your words to Google's Gemini API … together with the facts VYUK needs to answer (from your on-device memory), a continuity digest, and anything you asked VYUK to read in that turn — screen, file, calendar, clipboard." | **Unmeasured** | See G3: until the Phase 18 privacy ledger exists, this sentence is a claim, not a measurement. The ledger is the evidence source; re-check this sentence against it when it lands. |
| S7 | "Mail reading is NOT part of the free product: VYUK cannot read, search, or summarise your mail." | **Holds** | `gmail.readonly` is not in the saved scope set (2026-12-03). The read functions still exist in code (`core/google_services_gmail.py`) but are not in the free product's scopes. See G4 for sequencing. |
| S8 | "The local brain sends nothing to a cloud brain." | **Holds** | By design (local STT + local model; mail/calendar still live at Google and are read from there when asked). |
| S9 | Google-training section: "We have not verified Google's current terms… will not claim 'no training' until that verification is done." | **Holds — keep** | The honest posture. The question stays open until Google's current terms are verified — do not "fix" it by asserting an unverified claim. |
| S10 | Scope list: `openid`, `email`, `profile`, `generative-language.retriever`, `calendar.events.readonly`, `calendar.events`, `gmail.send`. "It does NOT ask to read your mail." | **Holds** | Matches the saved Console scope set exactly (7 scopes, 2026-12-03). The plan's G1 worry (a disagreement between the policy and the Console record) does not hold on re-check: both list `calendar.events.readonly` AND `calendar.events`. Recorded so the check is not repeated. |
| S11 | "Sign out any time in Settings … VYUK deletes the local token and asks Google to revoke it." | **Holds** | Token hygiene path exists; revocation at myaccount.google.com is authoritative. |
| S12 | "This policy will change as VYUK changes — most importantly when the one-tap Google sign-in (Phase 1) and the browser extension (Phase 3) land." | **Stale** | Phase 1 and Phase 3 have both landed; the note predates them. **Draft fix:** update the Changes note to name the live destinations (extension + update feed) and the next change (Phase 14 email reading). |

## Gaps to investigate (G1–G7)

- **G1 — scope reconciliation: RESOLVED (holds).** See S10 above.
- **G2 — "only to Google": STALE (S3).** Extension + update feed
  post-date the sentence. Fix drafted in S3; apply only after
  owner approval.
- **G3 — what the cloud turn sends: UNMEASURED (S6).** The Phase 18
  privacy ledger (§18-1) is the evidence source. Until it exists,
  the sentence is a claim. Re-check at the Phase 18 merge.
- **G4 — email reading: SEQUENCED.** The policy says mail reading
  is not part of the free product; Phase 14 reverses the
  `gmail.readonly` exclusion by owner order. The policy must change
  *when* Phase 14 lands — the Phase 14 plan gets a one-line
  "update the policy" hook (S7 → "VYUK can read your mail when you
  ask it to, and only then"), not before, not after.
- **G5 — retention / deletion: MISSING.** The policy says nothing
  about how long memory/audit/crash data is kept or how a user
  deletes it all. The mechanisms exist (Phase 18 §18-7 real
  deletion + §18-14 export/import); the policy must name them.
  **Draft fix (owner-approved):** "Your data stays until you delete
  it. You can export everything in one bundle, and you can ask VYUK
  to delete it all — deletion is verified, not just requested."
- **G6 — children / age: MISSING.** No statement. **Question for
  the owner/lawyer:** is there a minimum age, and what happens if a
  child uses VYUK?
- **G7 — India DPDP specifics: MISSING.** Data principal rights
  (access, correction, erasure, grievance), the Data Protection
  Board, consent-manager shape — none addressed; GDPR rights
  (access, erasure, portability, objection) likewise. See D2.

## D2 — DPDP + GDPR question list (ordered by what bites first)

Sources: the Acts themselves + regulator guidance (not secondary
blog posts). No answer here is legal advice.

| # | Act | What it asks of VYUK | What VYUK does today | Question |
|---|---|---|---|---|
| Q1 | DPDP | Consent must be free, specific, informed, unambiguous | Sign-in consent via Google OAuth; in-app approvals per action | Is OAuth consent + per-action approval enough, or does VYUK need its own consent record? |
| Q2 | DPDP + GDPR | Purpose limitation — data used only for the stated purpose | The privacy flip (Phase 19 item 10) bounds reads to the task's need | Does the allowlist satisfy purpose limitation, or is a written purpose per feature needed? |
| Q3 | DPDP + GDPR | Retention — no longer than necessary; erasure on request | No retention statement (G5); deletion mechanism in Phase 18 | What retention periods do we state, per data kind? |
| Q4 | DPDP | Grievance mechanism + Data Protection Board | None — no grievance contact is named | Who is the grievance contact, and where is it published? |
| Q5 | GDPR | Access, erasure, portability, objection | Export exists (Phase 18 §18-14); erasure is Phase 18 §18-7 | Is the export bundle a sufficient portability answer? |
| Q6 | DPDP + GDPR | Breach notification | None — no breach process exists | What is the breach process for a $0 single-maintainer product? |
| Q7 | DPDP + GDPR | Children's data | None (G6) | Minimum age? What if a child uses VYUK? |
| Q8 | GDPR | Cross-border transfer (India → Google US/EU) | Data goes to Google (US/EU processing) | Does the Google DPA / SCC chain cover VYUK, or is a statement needed? |

## D3 — Liability questions + draft plain-language statement

`core/terms.py` is **STAGED, unwired** (its own docstring says so):
plain-language Terms v1.0 exist as text, acceptance is never
recorded by the GUI, and the GUI never shows the terms. There is
no limitation-of-liability wording anywhere in the repo. The
Phase 18 plan names liability as an item; this is the gap list,
not the wording.

Questions: when the agent does something wrong (sends the wrong
message, deletes the wrong event, books the wrong hotel) — who
bears it? What does the app say in the moment (honest refusal +
audit trail already exist)? What should the public wording say?
Does any of it need a lawyer?

**Draft plain-language statement (labelled: draft, not legal
advice):** "VYUK is an assistant, not a professional. It will
make mistakes, and when it does it will say so and show you what
it did. You are responsible for checking important actions before
you approve them — VYUK asks first for a reason. VYUK is provided
as-is, without warranty. If VYUK causes a loss, our liability is
limited to the amount you paid for VYUK, which is nothing — so
check before you approve."

## D4 — Sequencing note

Policy changes sequenced with the phases that change the product:

- **Phase 14 (email reading):** S7 changes when it lands.
- **Phase 11 (BYOK providers):** S3 ("only to Google") dies the
  day BYOK ships — the policy must name the providers the user
  chose.
- **Phase 18 (ledger, deletion, export):** S6 re-checked against
  the ledger; G5 fixed with the deletion/export wording.
- **Phase 19 (this phase):** S3 + S5 + S12 fixes drafted here,
  applied only after owner approval.

Each future phase plan gets a one-line "update the policy" hook.

## D5 — Owner's call (lawyer)

**Flagged: lawyer needed.** Items needing a lawyer: the DPDP/GDPR
question list (D2), the liability wording (D3), and the S3/S5
policy fixes if the owner wants them blessed rather than drafted.

- **Default (owner said "whatever you feel is best"):** lawyer
  **before public release**, with this gap list + drafts as the
  interim. A one-off lawyer review is the honest price of a public
  release; this plan does not price it precisely — the owner asks
  for quotes.
- **Owner's decision: OWED — not yet recorded.** The owner decides:
  lawyer now, lawyer before public release, or accept the risk in
  writing. That decision is recorded, dated, and signed by the
  owner here — not assumed. Until it is recorded, the S3/S5/S12
  fixes stay drafts in this file and `privacy_copy.py` is unchanged.
