# host_launcher — build notes

Own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).

The launcher is a small C stub (`host_launcher.c`): it reads the
interpreter path from `HKCU\Software\VYUK\BrowserHost` (`PythonPath`),
spawns `python.exe -m core.browser.bridge_host` with working directory
= the VYUK install root and `PYTHONPATH=<install root>` +
`PYTHONUNBUFFERED=1`, and relays the 4-byte length-prefixed stdio
both ways. Absent registry key → exit code 2 with the named error
"host not registered".

## Build (cross-compile, MinGW-w64)

```sh
sudo apt install gcc-mingw-w64-x86-64   # provides x86_64-w64-mingw32-gcc
x86_64-w64-mingw32-gcc -O2 -municode -o host_launcher.exe host_launcher.c
```

(`-municode` is required: the stub's entry point is `wmain`, and
without it the linker looks for `WinMain` and fails.)

Run from the `browser_extension/` directory. The output
`host_launcher.exe` is the file the native-messaging host manifest
points at (`"path"`); it lives in `<install>/browser_extension/`
alongside `manifest.json` — the fixed path (Plan 9 §1.2, M-11).

## Lab result

Recorded by the Batch 1 host builder, 2026-11-14: the compiler was
installed in the lab via apt (`gcc-mingw-w64-x86-64` 13.2.0) and the
cross-compile SUCCEEDED on the second attempt — the first attempt
failed at link time (`undefined reference to WinMain`: `wmain` needs
`-municode`; the command above now carries it). Evidence in this
directory: `host_launcher.exe`, 253,017 bytes,
`file` reports "PE32+ executable (console) x86-64, for MS Windows".

## Field items

- Running the stub on his Windows machine (registry read, spawn,
  first native message round-trip) is a FIELD item — the lab has no
  Windows and no Chrome to spawn it under.
- No signing is required for a locally-built host (signing is a
  cost-gated follow-up, not a launch feature).

## Mac twin — `host_launcher_mac.c` (Mac Phase 5)

The same stub, POSIX instead of Win32: it reads the interpreter
path from `~/Library/Application Support/VYUK/browser_host.json`
(`"python_path"`, written by `core/browser/install_register.py`
on every VYUK start), spawns the frozen `.app` binary
(`<app>/Contents/MacOS/vyuk -m core.browser.bridge_host`) when
one sits beside it, else `python3 -m core.browser.bridge_host`
from source (cwd = install root, `PYTHONPATH=<install root>`,
`PYTHONUNBUFFERED=1`), and relays the 4-byte length-prefixed
stdio both ways. Absent config/key → exit code 2 with the named
error "host not registered". One relay detail differs from the
Windows stub on purpose: the stdin relay thread closes its
write end when it ends, or the child never sees EOF and the
launcher waits on it forever (found by the Linux smoke test
below — the Windows stub has the same shape and the same latent
hang; fixing it there is owed, not done here).

### Build (Mac, universal2)

```sh
clang -O2 -arch arm64 -arch x86_64 -o host_launcher host_launcher_mac.c
```

Run from the `browser_extension/` directory. The output
`host_launcher` (no `.exe`) is the file the Mac host manifests
point at (`"path"`); it lands in the `.app` at
`Contents/Resources/browser_extension/` (Phase 7 packaging).

### Lab result (Linux test-compile, 2026-12-04)

The file is POSIX-only so the same source compiles on Linux
(`cc -O2 -pthread -o host_launcher host_launcher_mac.c`) and
the relay logic is exercised there by
`tests/test_mac_phase5_browser.py` (source-layout echo, frozen
`.app`-layout echo with a fake `vyuk`, "host not registered"
exit 2, 2 MB bad-length exit 2 — all passing). The Mach-O
binary itself, and running it under a real Chrome on a Mac,
are Phase 7 / field-check items — the lab has no Mac.
