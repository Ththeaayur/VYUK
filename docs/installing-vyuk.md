# Installing VYUK

Download `VYUK-Setup-6.3.0.exe` from the VYUK releases page only:
https://github.com/Ththeaayur/VYUK/releases

No Python, no `pip`, no repo — the installer carries the app, its
dependencies, the OCR data and the Lite on-PC brain pack.

## Windows SmartScreen will ask about this installer — that is expected

VYUK is not code-signed. A signing certificate costs roughly
$200–500 a year and VYUK is free, so there is no certificate and
Windows shows the publisher as "Unknown publisher". The warning
means Microsoft does not recognise the publisher — it does not
mean the file was checked and found harmful. Each new release may
show it again until the installer builds reputation with Microsoft.

1. Double-click `VYUK-Setup-6.3.0.exe`. Windows SmartScreen says
   "Windows protected your PC" and that Microsoft Defender
   SmartScreen prevented an unrecognized app from starting.
2. Click "More info" — small print under the main text.
3. Click "Run anyway". The VYUK installer opens.
4. If you downloaded the file from anywhere other than the VYUK
   releases page, stop — do not click "Run anyway".

In short: click "More info", then "Run anyway".

The installer shows the same note before installing. The file to
expect is `VYUK-Setup-6.3.0.exe`, from the releases page only.

## The install itself

Branded Welcome → licence (EULA) → Installing → Finished with
"Launch VYUK". It installs per-user (no admin rights needed) and
never deletes your data on uninstall unless you explicitly ask
it to — the uninstaller asks first, and keeping your data is the
default.

## First run: the Lite brain, and the bigger brains

The installer bundles the **Lite** brain pack only (about 1.1 GB
for the brain plus the voice and listening pieces) — GitHub
Releases caps a single download at 2 GB, so the bigger brains
cannot ride in the installer. On first run VYUK shows, honestly,
what is downloading, how big it is and how far it has got:

- **Listening** (speech recognition), **Voice**, **Brain** — each
  with real byte counts, e.g. "Downloading — 812 MB of 2.5 GB (32%)".
- A stage whose total size is not known yet says so instead of
  inventing a percentage.
- **You do not have to wait.** VYUK starts with whatever is ready
  and the rest lands in the background. The installer already
  carries the Lite brain, so she can talk from the first launch.

If your PC has more than 10 GB of memory it can run a bigger brain:

- **Balanced** (about 2.5 GB) on PCs with 10–20 GB of memory.
- **Large** (about 5 GB) on PCs with over 20 GB.

Pick one in Settings → Brain. It downloads from Hugging Face in
the background and the Lite brain keeps working until it lands —
it takes over on your next local connect. Picking a bigger brain
never deletes the Lite files; going back to Lite is the same
one-tap pick.

If a download fails, the banner says so in plain words with a
Retry button — a failed download is never silently retried at
every launch, and a download you paused stays paused.

## Updates

VYUK checks for updates against a signed feed at
https://ththeaayur.github.io/VYUK/updates.json

The feed is signed with VYUK's offline release key and the app
verifies the signature before believing a word of it — an
unsigned or wrongly signed feed is ignored, never acted on.
An update is staged beside the live install first, with a
backup, so a bad update rolls back instead of breaking VYUK.
Your data is never part of an update.

If the update check reports no feed, the check simply does not
run — VYUK starts normally either way; an updater failure never
stops VYUK from starting.
