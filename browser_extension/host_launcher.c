/* VYUK browser host launcher (click-anywhere Batch 1, Plan 9 §1.2, M-10/Q-16).
 *
 * Own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).
 *
 * Chrome's native-messaging manifest has a single "path" field — one
 * executable, no slot for a script path (Chrome appends its own
 * arguments after it, so "python.exe script.py" cannot be expressed).
 * This stub is that one executable. It:
 *
 *   1. reads the interpreter path from HKCU Software\VYUK\BrowserHost
 *      value PythonPath (written by VYUK at install, re-written on
 *      every VYUK start). Absent key -> exits with the named error
 *      "host not registered".
 *   2. spawns "<PythonPath>" -m core.browser.bridge_host with working
 *      directory = the VYUK install root (the directory containing
 *      core/, derived from this exe's own path: it lives in
 *      <install>/browser_extension/), env PYTHONPATH=<install root>
 *      (PREPENDED to any existing PYTHONPATH — Tier 5 C-L25) and
 *      PYTHONUNBUFFERED=1 (the stdio relay must not block on
 *      buffering — the 4-byte length-prefixed protocol). In the
 *      frozen install PythonPath is vyuk.exe itself: main.py
 *      dispatches `-m core.browser.bridge_host` before any Qt
 *      import (Tier 5 C-H7), so no separate interpreter is shipped.
 *   3. relays stdio both ways, reading the 4-byte length-prefixed
 *      framing and forwarding each message whole (never parsing the
 *      JSON — the Python host owns the protocol).
 *
 * Chrome's appended argv (origin + --parent-window) is passed through
 * to the Python host, which logs the origin and otherwise ignores it.
 * No signing is required for a locally-built host (signing is a
 * cost-gated follow-up, not a launch feature).
 *
 * Build: see host_launcher.README.md.
 */

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>

#define MAX_NATIVE_MESSAGE (1024 * 1024)  /* 1 MB browser->host cap (M-13) */

static volatile LONG g_failed = 0;

static void log_error(const wchar_t *what) {
    fwprintf(stderr, L"vyuk host_launcher: %s (error %lu)\n", what,
             (unsigned long)GetLastError());
}

/* Read exactly `count` bytes, or return FALSE on EOF / error. */
static BOOL read_exact(HANDLE h, BYTE *buf, DWORD count) {
    while (count > 0) {
        DWORD got = 0;
        if (!ReadFile(h, buf, count, &got, NULL) || got == 0) {
            return FALSE;
        }
        buf += got;
        count -= got;
    }
    return TRUE;
}

/* Write exactly `count` bytes, or return FALSE on error. */
static BOOL write_exact(HANDLE h, const BYTE *buf, DWORD count) {
    while (count > 0) {
        DWORD put = 0;
        if (!WriteFile(h, buf, count, &put, NULL) || put == 0) {
            return FALSE;
        }
        buf += put;
        count -= put;
    }
    return TRUE;
}

typedef struct {
    HANDLE from;  /* read end */
    HANDLE to;    /* write end */
    /* Close `to` when this direction ends: the stdin direction
     * must, or the child never sees EOF on its stdin and the
     * launcher waits on it forever (ported from the Mac twin,
     * host_launcher_mac.c — Wave 4d, W-66; the Windows stub had
     * the same shape and the same latent hang). The stdout
     * direction must not — its `to` is the launcher's stdout. */
    BOOL close_to;
    /* Single-owner claim for the close above: 0 until exactly
     * one side closes `to` (this thread, or wmain after the
     * child exits), 1 after. Without it the relay thread and
     * wmain could both CloseHandle the same handle — a
     * double-close is ERROR_INVALID_HANDLE at best and a
     * recycled-handle close at worst. Both sides claim with
     * InterlockedExchange, so exactly one of them closes. */
    volatile LONG closed_to;
} RelayArgs;

/* One direction of the relay: read a 4-byte little-endian length
 * prefix, validate it against the 1 MB cap, forward prefix + payload
 * whole. Returns on EOF or on a framing error. */
static DWORD WINAPI relay_thread(LPVOID param) {
    RelayArgs *args = (RelayArgs *)param;
    BYTE header[4];
    for (;;) {
        if (!read_exact(args->from, header, 4)) {
            break;  /* clean EOF: the other side closed */
        }
        DWORD length = (DWORD)header[0]
            | ((DWORD)header[1] << 8)
            | ((DWORD)header[2] << 16)
            | ((DWORD)header[3] << 24);
        if (length == 0 || length > MAX_NATIVE_MESSAGE) {
            fwprintf(stderr,
                     L"vyuk host_launcher: bad native-message length %lu\n",
                     (unsigned long)length);
            InterlockedExchange(&g_failed, 1);
            break;
        }
        BYTE *payload = (BYTE *)malloc(length);
        if (!payload) {
            InterlockedExchange(&g_failed, 1);
            break;
        }
        BOOL ok = read_exact(args->from, payload, length)
            && write_exact(args->to, header, 4)
            && write_exact(args->to, payload, length);
        free(payload);
        if (!ok) {
            break;
        }
    }
    /* Wave 4d (W-66): the stdin direction closes the child's
     * stdin write end when it ends, so a child that reads stdin
     * to EOF sees the EOF and exits instead of the launcher
     * waiting on it forever. Exactly one side closes (see
     * RelayArgs.closed_to) — wmain claims the same flag after
     * the child exits. */
    if (args->close_to
        && InterlockedExchange(&args->closed_to, 1) == 0) {
        CloseHandle(args->to);
    }
    return 0;
}

static BOOL read_python_path(wchar_t *out, DWORD out_chars) {
    HKEY key = NULL;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, L"Software\\VYUK\\BrowserHost",
                      0, KEY_READ, &key) != ERROR_SUCCESS) {
        return FALSE;
    }
    DWORD type = 0;
    DWORD bytes = out_chars * sizeof(wchar_t);
    LONG rc = RegQueryValueExW(key, L"PythonPath", NULL, &type,
                               (LPBYTE)out, &bytes);
    RegCloseKey(key);
    if (rc != ERROR_SUCCESS || type != REG_SZ) {
        return FALSE;
    }
    /* Tier 5 C-L24: RegQueryValueExW does not guarantee a NUL
     * terminator when the stored value exactly fills the buffer
     * — force one at the last slot so the path is never read
     * past the buffer. (A value longer than the buffer fails
     * above with ERROR_MORE_DATA.) */
    out[out_chars - 1] = L'\0';
    return TRUE;
}

static BOOL install_root_from_exe_path(wchar_t *out, DWORD out_chars) {
    wchar_t exe[MAX_PATH];
    DWORD got = GetModuleFileNameW(NULL, exe, MAX_PATH);
    /* Tier 5 C-L24: when the path does not fit, GetModuleFileNameW
     * returns nSize with the string TRUNCATED and no error — a
     * truncated install root would spawn the host from the wrong
     * directory. Treat a full buffer as a failure, not a path. */
    if (got == 0 || got >= MAX_PATH) {
        return FALSE;
    }
    /* exe = <install>\browser_extension\host_launcher.exe — strip the
     * file name, then strip browser_extension\. */
    wchar_t *slash = wcsrchr(exe, L'\\');
    if (!slash) {
        return FALSE;
    }
    *slash = L'\0';
    slash = wcsrchr(exe, L'\\');
    if (!slash) {
        return FALSE;
    }
    *slash = L'\0';
    if (wcslen(exe) + 1 > out_chars) {
        return FALSE;
    }
    wcscpy(out, exe);
    return TRUE;
}

int wmain(int argc, wchar_t **argv) {
    wchar_t python_path[MAX_PATH];
    if (!read_python_path(python_path, MAX_PATH)) {
        /* Named error: the extension route reports "host not registered". */
        fwprintf(stderr,
                 L"vyuk host_launcher: host not registered "
                 L"(HKCU\\Software\\VYUK\\BrowserHost\\PythonPath is absent — "
                 L"run VYUK once so it registers the browser host)\n");
        return 2;
    }

    wchar_t install_root[MAX_PATH];
    if (!install_root_from_exe_path(install_root, MAX_PATH)) {
        log_error(L"could not derive the VYUK install root from the exe path");
        return 2;
    }

    /* Environment for the child (inherited by CreateProcess): the
     * install root on PYTHONPATH so `core.browser.bridge_host` is
     * importable, and unbuffered stdio so the relay never blocks.
     * Tier 5 C-L25: PREPEND to an existing PYTHONPATH, never
     * clobber it — a user (or another tool) may already have
     * entries there, and replacing the variable broke them. */
    {
        wchar_t existing[32767];
        DWORD existing_len = GetEnvironmentVariableW(
            L"PYTHONPATH", existing, 32767);
        wchar_t pythonpath[32767];
        if (existing_len > 0 && existing_len < 32767) {
            size_t need = wcslen(install_root) + 1 + wcslen(existing) + 1;
            if (need <= 32767) {
                wcscpy(pythonpath, install_root);
                wcscat(pythonpath, L";");
                wcscat(pythonpath, existing);
                SetEnvironmentVariableW(L"PYTHONPATH", pythonpath);
            } else {
                /* Too long to prepend safely: keep the install
                 * root alone rather than a truncated variable. */
                fwprintf(stderr,
                         L"vyuk host_launcher: existing PYTHONPATH too "
                         L"long to prepend — using the install root only\n");
                SetEnvironmentVariableW(L"PYTHONPATH", install_root);
            }
        } else {
            SetEnvironmentVariableW(L"PYTHONPATH", install_root);
        }
    }
    SetEnvironmentVariableW(L"PYTHONUNBUFFERED", L"1");

    /* Command line: "<python>" -m core.browser.bridge_host <chrome argv...> */
    size_t cmd_chars = wcslen(python_path) + 64;
    for (int i = 1; i < argc; i++) {
        cmd_chars += wcslen(argv[i]) + 3;
    }
    wchar_t *cmdline = (wchar_t *)malloc(cmd_chars * sizeof(wchar_t));
    if (!cmdline) {
        return 2;
    }
    wcscpy(cmdline, L"\"");
    wcscat(cmdline, python_path);
    wcscat(cmdline, L"\" -m core.browser.bridge_host");
    for (int i = 1; i < argc; i++) {
        wcscat(cmdline, L" \"");
        wcscat(cmdline, argv[i]);
        wcscat(cmdline, L"\"");
    }

    HANDLE child_stdin_read = NULL, child_stdin_write = NULL;
    HANDLE child_stdout_read = NULL, child_stdout_write = NULL;
    SECURITY_ATTRIBUTES sa;
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    sa.lpSecurityDescriptor = NULL;
    if (!CreatePipe(&child_stdin_read, &child_stdin_write, &sa, 0)
        || !CreatePipe(&child_stdout_read, &child_stdout_write, &sa, 0)) {
        log_error(L"could not create stdio pipes");
        return 2;
    }
    /* The parent ends must not be inherited by the child. */
    SetHandleInformation(child_stdin_write, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(child_stdout_read, HANDLE_FLAG_INHERIT, 0);
    STARTUPINFOW si;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = child_stdin_read;
    si.hStdOutput = child_stdout_write;
    si.hStdError = GetStdHandle(STD_ERROR_HANDLE);  /* tracebacks surface */
    PROCESS_INFORMATION pi;
    ZeroMemory(&pi, sizeof(pi));
    if (!CreateProcessW(NULL, cmdline, NULL, NULL, TRUE, 0, NULL,
                        install_root, &si, &pi)) {
        log_error(L"could not spawn the Python browser host");
        return 2;
    }
    free(cmdline);
    CloseHandle(child_stdin_read);
    CloseHandle(child_stdout_write);

    RelayArgs to_child = { GetStdHandle(STD_INPUT_HANDLE),
                           child_stdin_write, TRUE, 0 };
    RelayArgs from_child = { child_stdout_read,
                             GetStdHandle(STD_OUTPUT_HANDLE), FALSE, 0 };
    HANDLE t1 = CreateThread(NULL, 0, relay_thread, &to_child, 0, NULL);
    HANDLE t2 = CreateThread(NULL, 0, relay_thread, &from_child, 0, NULL);

    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD exit_code = 0;
    GetExitCodeProcess(pi.hProcess, &exit_code);

    /* The child is gone: close the pipes so the relay threads finish.
     * The stdin write end is closed by exactly one side — the
     * relay thread already closed it if the stdin direction ended
     * first (Wave 4d, W-66), so wmain claims the same flag before
     * closing instead of closing unconditionally. */
    if (InterlockedExchange(&to_child.closed_to, 1) == 0) {
        CloseHandle(child_stdin_write);
    }
    CloseHandle(child_stdout_read);
    /* Tier 5 C-L26: join the relay threads BEFORE returning —
     * the old code waited 5 s and then closed the thread handles
     * while a thread could still be running on the stack
     * RelayArgs above (use-after-free once wmain returned).
     * The threads exit promptly now that the pipes are closed
     * (the reads/writes fail), so an unbounded wait cannot hang
     * here; a thread that somehow survives is waited out, not
     * abandoned. */
    if (t1) WaitForSingleObject(t1, INFINITE);
    if (t2) WaitForSingleObject(t2, INFINITE);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    if (t1) CloseHandle(t1);
    if (t2) CloseHandle(t2);
    if (g_failed) {
        return 2;
    }
    return (int)exit_code;
}
