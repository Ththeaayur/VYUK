> **Proprietary — not open source.** VYUK is the commercial product of Aayur Gattani. This repository is published for reference only: you may read the code, but you may not copy, modify, distribute, or reuse any part of it. See LICENSE and EULA.txt.

# VYUK — Stop clicking. Start talking.

**Virtual, yet Universally Knowledgeable.** One voice that runs your whole computer — apps, browser, files, clicks. The on-device brain needs no key and no account — it works with nothing to set up.

Windows-only. The first public release is not published yet — Google
verification is still pending, so there is nothing to download today.

## What it does

- **Control** — your whole desktop by voice. Open apps, drive your real Chrome, click anywhere on screen, type, manage windows and files.
- **Remember** — it learns what you teach it and keeps it on your machine: facts, a day journal, and your documents, linked in a knowledge graph.
- **Speak** — nine languages at native grade. It answers in the language you speak: English (US + UK), Hindi, Japanese, Mandarin, Spanish, French, Italian, Portuguese.
- **Work for you** — calendar through Google, email sending with your approval, multi-step plans, routines, reminders, and a morning briefing. (Mail reading isn't part of the free product — see PRIVACY.md.)
- **Ask first** — sending, deleting, and spending wait for your yes. Every tool call is written to a tamper-proof ledger.

770+ tools. One voice.

## Get VYUK

**Download:** https://ththeaayur.github.io/VYUK/ — the one download
page. It goes live with the first public release. Until then there is
no installer to download and no download link anywhere else: the
first release is held until Google verification passes
(see `installer/RELEASE_CHECKLIST.md`, D-INST-10), so do not expect
a working download button today.

When it is live: Windows 10/11, free, no subscription, no account.
The installer is `VYUK-Setup-6.3.0.exe` (planned filename — no asset
exists yet, so there is no size or SHA-256 to quote here; both are
published on the download page from the real asset at release time).
Windows SmartScreen will ask about it — that is expected, VYUK is
not code-signed; see `docs/installing-vyuk.md` for the "More info →
Run anyway" steps.

## Run it from source (developers)

**Requirements:** Windows 10/11, Python 3.10+.

Run these commands from the repository root. The source launcher supports
the repository's `VYUK` folder name; no rename to `voice_assistant` is
needed.

```bash
pip install -r requirements.txt
python main.py
```

On first run, the on-device brain works with nothing to set up — no key to paste, no account to create. The cloud brain signs in with Google (Continue with Google) in the release build; from a source checkout that sign-in isn't set up yet. Gmail and Calendar connect through your own Google Cloud project for now (Settings → Your world → Advanced); one-tap sign-in is coming.

VYUK can think on your PC (offline pack, picked in Settings) or in the cloud. Your memory stays on your device either way.

## Editing this code?

Start with these three — they exist so anyone can find an issue and fix it without reverse-engineering the whole project:

- **[ARCHITECTURE.md](ARCHITECTURE.md)** — what VYUK is, a map of every file, the three data flows, and the project's invariants.
- **[TROUBLESHOOTING.md](TROUBLESHOOTING.md)** — symptom → likely file → how to check → fix.
- **`doctor.py`** — run `python doctor.py`. A stdlib-only health check that prints a `fix:` hint naming the file for every failure.

## Legal

VYUK's own code is **proprietary**, licensed to end users under `EULA.txt` (see `LICENSE`) — not MIT or any other open-source licence. Third-party components keep their own licences, and they are **not** all permissive: PySide6 and pynput are LGPL, pyttsx3 is MPL-2.0, and espeak-ng (bundled via espeakng-loader for the Kokoro voice) is GPL-3.0. The full per-component disclosure is in `THIRD_PARTY_LICENSES.md` — read it before commercial distribution.

## Links

- YouTube: https://www.youtube.com/@VYUKAssistant
- LinkedIn: https://www.linkedin.com/company/vyuk/

## For contributors — where the decision history lives

The plans that record *why* decisions were taken live outside the
repo, in `~/workspace/` (Phase 19 item 1, D5 — R-19-1 default: they
stay there, linked from here, not moved without a reason):

- `~/workspace/VYUK-code-gaps-plan.md` — the master plan (Phases
  10–21, waves, the Phase 10 merge record in §15).
- `~/workspace/VYUK-code-gaps/` — the per-phase plans, including
  `phase13-plan.md` (four complex-task proofs) and
  `phase19-plan.md` (product survival, safety & the file flow).
- `~/workspace/VYUK-installer-plan.md` — the installer plan
  (slim installer, first-run-is-the-wow, the 15-item field checklist
  in §5, the capability matrix in §3).
- `~/workspace/VYUK-debug/` — the debug sweep records
  (`VYUK_DEBUG_SWEEP_FINAL_REPORT.md`, `TIER{1..8}_FINDINGS.md` /
  `FIXES.md`).

Start with `CONTRIBUTING.md` (clean-machine build → run → test, the
hard rule, the branch/worktree rules) and `SURVIVABILITY.md` (what
happens if the owner stops).

---

<details>
<summary>A note on names — the naming keep-list (for editors)</summary>

The product is **VYUK** (renamed from its two earlier product names in v5.15/v5.36; the v5.50 packaging-truth sweep finished the rename in code comments and docs). The identifiers below deliberately KEEP their pre-rename spelling — they are plumbing, not product naming, and renaming them would orphan existing installs' settings, files and habits (the v5.36 rename contract). Do not "fix" these:

- `nova_stop.flag` — the failsafe drop-file name in `data/` (`core/failsafe.py`); users and docs already know this filename.
- `NOVA_APP_ROOT` — the app-root override env var (`core/updater.py`); likewise `NOVA_START_MINIMIZED`, `NOVA_ASSETS_DIR` and the other `NOVA_*` env names.
- `nova.*` logger names (`nova.tools`, `nova.browser`, `nova.failsafe`, `nova.confirm_gate`, `nova.session_epoch`, `nova.audit`, …) — log-channel identifiers, not branding.
- `QSettings("NovaAI", "Nova")` and the Windows auto-start Run value `"Nova"` (`core/presence.py`) — renaming them would lose every existing install's settings and auto-start entry.
- Data folders and file prefixes on the user's own machine: `~/Pictures/Nova`, `~/Music/Nova`, `nova_*.png` / `nova_*.wav` filename prefixes, the `_nova_trash` folder and the `Nova_instance.lock` single-instance lock file.
- Outbound identifiers other software already sees: the `User-Agent: Nova` / `NovaVoiceAI/1.0` header values and the `voice_assistant` package name.
- Lowercase `visor-*` / `visor_*` deterministic seed salts, thread names, probe sentinels and file prefixes inside the skills (e.g. `visor-meals|…` seeds, `visor_env_backup_…` files) — internal constants whose values are load-bearing (a changed salt changes generated output). The plain English word "visor" used as an example (e.g. `nato_spell(word='visor')`) is not the old product mark and also stays.

</details>
