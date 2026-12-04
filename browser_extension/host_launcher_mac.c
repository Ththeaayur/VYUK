/* VYUK browser host launcher for macOS (Mac Phase 5).
 *
 * Own code — nothing adopted. The Mac twin of
 * browser_extension/host_launcher.c (Windows): same shape, same
 * protocol, same named errors — POSIX instead of Win32.
 *
 * Chrome's native-messaging manifest has a single "path" field —
 * one executable, no slot for a script path (Chrome appends its
 * own arguments after it, so "python3 -m ..." cannot be
 * expressed). This stub is that one executable. It:
 *
 *   1. reads the interpreter path from
 *      ~/Library/Application Support/VYUK/browser_host.json
 *      value "python_path" (written by VYUK at install,
 *      re-written on every VYUK start — see
 *      core/browser/install_register.py). Absent file/key ->
 *      exits with the named error "host not registered".
 *   2. derives the install layout from its own path:
 *      - frozen .app: this binary lives in
 *        <app>/Contents/Resources/browser_extension/ (Phase 7
 *        layout) or <app>/Contents/MacOS/browser_extension/
 *        (fallback); the frozen binary is
 *        <app>/Contents/MacOS/vyuk. When it exists and is
 *        executable it is spawned as
 *        "<vyuk> -m core.browser.bridge_host" — main.py honours
 *        that argv dispatch before any Qt import, so the frozen
 *        exe itself serves as the bridge host (same as Windows,
 *        Tier 5 C-H7). No PYTHONPATH is needed; the binary is
 *        self-contained.
 *      - from source: this binary lives in
 *        <root>/browser_extension/; "<python_path>" is spawned
 *        as "<python> -m core.browser.bridge_host" with working
 *        directory = <root>, env PYTHONPATH=<root> and
 *        PYTHONUNBUFFERED=1 (the stdio relay must not block on
 *        buffering — the 4-byte length-prefixed protocol).
 *   3. relays stdio both ways, reading the 4-byte little-endian
 *      length-prefixed framing and forwarding each message whole
 *      (never parsing the JSON — the Python host owns the
 *      protocol). 1 MB browser->host cap, same as Windows.
 *
 * Chrome's appended argv (origin + --parent-window) is passed
 * through to the Python host, which logs the origin and
 * otherwise ignores it. No signing is required for a locally-
 * built host (signing is a cost-gated follow-up, not a launch
 * feature).
 *
 * The file is POSIX-only (posix_spawn, pipe, pthread) so the
 * same source compiles on a Mac (clang, universal2) and on
 * Linux (cc — the relay logic is exercised by the Phase 5
 * tests, which compile it here; the macOS-only parts are the
 * executable-path lookup, behind __APPLE__). The Mach-O
 * binary itself is a Phase 7 packaging step.
 *
 * Build (Mac): see host_launcher.README.md.
 */

#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#include <pthread.h>

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

#define MAX_NATIVE_MESSAGE (1024 * 1024)  /* 1 MB browser->host cap (M-13) */
#define MAX_PATH_LEN 4096

extern char **environ;

static volatile sig_atomic_t g_failed = 0;

static void log_error(const char *what) {
    fprintf(stderr, "vyuk host_launcher: %s (errno %d)\n", what, errno);
}

/* Read exactly `count` bytes, or return false on EOF / error. */
static bool read_exact(int fd, unsigned char *buf, size_t count) {
    while (count > 0) {
        ssize_t got = read(fd, buf, count);
        if (got <= 0) {
            return false;
        }
        buf += got;
        count -= (size_t)got;
    }
    return true;
}

/* Write exactly `count` bytes, or return false on error. */
static bool write_exact(int fd, const unsigned char *buf, size_t count) {
    while (count > 0) {
        ssize_t put = write(fd, buf, count);
        if (put <= 0) {
            return false;
        }
        buf += put;
        count -= (size_t)put;
    }
    return true;
}

typedef struct {
    int from;  /* read end */
    int to;    /* write end */
    /* Close `to` when this direction ends: the stdin direction
     * must, or the child never sees EOF on its stdin and the
     * launcher waits on it forever (the launcher's main thread
     * only closes the pipe after the child exits). The stdout
     * direction must not — its `to` is the launcher's stdout. */
    bool close_to;
} RelayArgs;

/* One direction of the relay: read a 4-byte little-endian length
 * prefix, validate it against the 1 MB cap, forward prefix +
 * payload whole. Returns on EOF or on a framing error. */
static void *relay_thread(void *param) {
    RelayArgs *args = (RelayArgs *)param;
    unsigned char header[4];
    for (;;) {
        if (!read_exact(args->from, header, 4)) {
            break;  /* clean EOF: the other side closed */
        }
        unsigned long length = (unsigned long)header[0]
            | ((unsigned long)header[1] << 8)
            | ((unsigned long)header[2] << 16)
            | ((unsigned long)header[3] << 24);
        if (length == 0 || length > MAX_NATIVE_MESSAGE) {
            fprintf(stderr,
                    "vyuk host_launcher: bad native-message length %lu\n",
                    length);
            g_failed = 1;
            break;
        }
        unsigned char *payload = (unsigned char *)malloc(length);
        if (!payload) {
            g_failed = 1;
            break;
        }
        bool ok = read_exact(args->from, payload, length)
            && write_exact(args->to, header, 4)
            && write_exact(args->to, payload, length);
        free(payload);
        if (!ok) {
            break;
        }
    }
    if (args->close_to) {
        close(args->to);
    }
    return NULL;
}

/* Own executable path (absolute). macOS: _NSGetExecutablePath;
 * elsewhere (Linux test builds): /proc/self/exe. */
static bool own_exe_path(char *out, size_t out_size) {
#ifdef __APPLE__
    uint32_t size = (uint32_t)out_size;
    if (_NSGetExecutablePath(out, &size) != 0) {
        return false;
    }
    char resolved[MAX_PATH_LEN];
    if (realpath(out, resolved) == NULL) {
        return false;
    }
    if (strlen(resolved) + 1 > out_size) {
        return false;
    }
    strcpy(out, resolved);
    return true;
#else
    ssize_t n = readlink("/proc/self/exe", out, out_size - 1);
    if (n <= 0) {
        return false;
    }
    out[n] = '\0';
    return true;
#endif
}

/* Strip the last path component in place ("a/b/c" -> "a/b"). */
static bool strip_last(char *path) {
    char *slash = strrchr(path, '/');
    if (!slash || slash == path) {
        return false;
    }
    *slash = '\0';
    return true;
}

/* Extract the string value of "python_path" from a small JSON
 * file. A scanner, not a parser: it finds the key, then reads
 * the quoted string after the colon, honouring \" and \\
 * escapes. Returns false when the file/key cannot be read. */
static bool read_python_path(char *out, size_t out_size) {
    const char *home = getenv("HOME");
    if (!home || !*home) {
        return false;
    }
    char config_path[MAX_PATH_LEN];
    if (snprintf(config_path, sizeof(config_path),
                 "%s/Library/Application Support/VYUK/browser_host.json",
                 home) >= (int)sizeof(config_path)) {
        return false;
    }
    FILE *f = fopen(config_path, "rb");
    if (!f) {
        return false;
    }
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (size <= 0 || size > 65536) {
        fclose(f);
        return false;
    }
    char *text = (char *)malloc((size_t)size + 1);
    if (!text) {
        fclose(f);
        return false;
    }
    if (fread(text, 1, (size_t)size, f) != (size_t)size) {
        free(text);
        fclose(f);
        return false;
    }
    text[size] = '\0';
    fclose(f);

    bool found = false;
    const char *key = strstr(text, "\"python_path\"");
    if (key) {
        const char *colon = strchr(key + 13, ':');
        if (colon) {
            const char *quote = strchr(colon + 1, '"');
            if (quote) {
                const char *p = quote + 1;
                size_t n = 0;
                while (*p && *p != '"' && n + 1 < out_size) {
                    if (*p == '\\' && p[1] == '"') {
                        out[n++] = '"';
                        p += 2;
                    } else if (*p == '\\' && p[1] == '\\') {
                        out[n++] = '\\';
                        p += 2;
                    } else {
                        out[n++] = *p++;
                    }
                }
                if (*p == '"' && n > 0) {
                    out[n] = '\0';
                    found = true;
                }
            }
        }
    }
    free(text);
    return found;
}

static bool is_executable_file(const char *path) {
    struct stat st;
    return stat(path, &st) == 0 && S_ISREG(st.st_mode)
        && access(path, X_OK) == 0;
}

int main(int argc, char **argv) {
    /* A closed pipe must end the relay with EPIPE, never kill
     * the launcher with SIGPIPE (Chrome closing is a clean end). */
    signal(SIGPIPE, SIG_IGN);

    char python_path[MAX_PATH_LEN];
    if (!read_python_path(python_path, sizeof(python_path))) {
        /* Named error: the extension route reports
         * "host not registered". */
        fprintf(stderr,
                "vyuk host_launcher: host not registered "
                "(~/Library/Application Support/VYUK/browser_host.json "
                "is absent or has no python_path — run VYUK once so "
                "it registers the browser host)\n");
        return 2;
    }

    char exe[MAX_PATH_LEN];
    if (!own_exe_path(exe, sizeof(exe))) {
        log_error("could not determine the launcher path");
        return 2;
    }

    /* exe = <base>/browser_extension/host_launcher. Strip the
     * file name -> browser_extension dir; strip again -> base
     * (<install root> from source, or Contents/Resources or
     * Contents/MacOS inside a .app). */
    char launcher_dir[MAX_PATH_LEN];
    if (strlen(exe) + 1 > sizeof(launcher_dir)) {
        return 2;
    }
    strcpy(launcher_dir, exe);
    if (!strip_last(launcher_dir)) {
        log_error("could not derive the launcher directory");
        return 2;
    }
    char base_dir[MAX_PATH_LEN];
    if (strlen(launcher_dir) + 1 > sizeof(base_dir)) {
        return 2;
    }
    strcpy(base_dir, launcher_dir);
    if (!strip_last(base_dir)) {
        log_error("could not derive the install root");
        return 2;
    }

    /* Frozen candidates: <base>/../MacOS/vyuk (Resources layout)
     * and <base>/vyuk (MacOS layout). Contents dir is base/..
     * in both cases. */
    char frozen_vyuk[MAX_PATH_LEN];
    char contents_dir[MAX_PATH_LEN];
    bool frozen = false;
    if (snprintf(frozen_vyuk, sizeof(frozen_vyuk), "%s/../MacOS/vyuk",
                 base_dir) < (int)sizeof(frozen_vyuk)
        && is_executable_file(frozen_vyuk)) {
        frozen = true;
    } else if (snprintf(frozen_vyuk, sizeof(frozen_vyuk), "%s/vyuk",
                        base_dir) < (int)sizeof(frozen_vyuk)
               && is_executable_file(frozen_vyuk)) {
        frozen = true;
    }
    if (frozen) {
        if (snprintf(contents_dir, sizeof(contents_dir), "%s/..",
                     base_dir) >= (int)sizeof(contents_dir)) {
            return 2;
        }
        /* Normalise the frozen path (drop the "/.." so the child
         * argv and any error message show a clean path). */
        char resolved[MAX_PATH_LEN];
        if (realpath(frozen_vyuk, resolved) != NULL) {
            if (strlen(resolved) + 1 > sizeof(frozen_vyuk)) {
                return 2;
            }
            strcpy(frozen_vyuk, resolved);
        }
        if (realpath(contents_dir, resolved) != NULL) {
            if (strlen(resolved) + 1 > sizeof(contents_dir)) {
                return 2;
            }
            strcpy(contents_dir, resolved);
        }
    }

    /* Child argv: "<exe>" -m core.browser.bridge_host <chrome argv...> */
    int child_argc = 3 + (argc - 1);
    char **child_argv = (char **)malloc(
        (size_t)(child_argc + 1) * sizeof(char *));
    if (!child_argv) {
        return 2;
    }
    const char *child_exe = frozen ? frozen_vyuk : python_path;
    child_argv[0] = (char *)child_exe;
    child_argv[1] = "-m";
    child_argv[2] = "core.browser.bridge_host";
    for (int i = 1; i < argc; i++) {
        child_argv[3 + i - 1] = argv[i];
    }
    child_argv[child_argc] = NULL;

    /* Environment for the child. From source the install root
     * goes on PYTHONPATH so `core.browser.bridge_host` is
     * importable, and stdio is unbuffered so the relay never
     * blocks. Frozen needs neither — the binary is
     * self-contained. The child's working directory is the
     * install root (source) or the .app Contents dir (frozen);
     * chdir here — the launcher itself needs its cwd for nothing
     * after this point. */
    if (frozen) {
        if (chdir(contents_dir) != 0) {
            log_error("could not chdir to the .app Contents dir");
            return 2;
        }
    } else {
        if (chdir(base_dir) != 0) {
            log_error("could not chdir to the install root");
            return 2;
        }
        setenv("PYTHONPATH", base_dir, 1);
        setenv("PYTHONUNBUFFERED", "1", 1);
    }

    int to_child[2], from_child[2];
    if (pipe(to_child) != 0 || pipe(from_child) != 0) {
        log_error("could not create stdio pipes");
        return 2;
    }
    /* The parent ends must not be inherited by the child
     * (otherwise the child's stdin never sees EOF). */
    fcntl(to_child[1], F_SETFD, FD_CLOEXEC);
    fcntl(from_child[0], F_SETFD, FD_CLOEXEC);
    /* The child ends are closed in the child via file actions;
     * mark them close-on-exec too so no other exec inherits them. */
    fcntl(to_child[0], F_SETFD, FD_CLOEXEC);
    fcntl(from_child[1], F_SETFD, FD_CLOEXEC);

    posix_spawn_file_actions_t fa;
    if (posix_spawn_file_actions_init(&fa) != 0) {
        log_error("could not init spawn file actions");
        return 2;
    }
    posix_spawn_file_actions_adddup2(&fa, to_child[0], STDIN_FILENO);
    posix_spawn_file_actions_adddup2(&fa, from_child[1], STDOUT_FILENO);
    posix_spawn_file_actions_addclose(&fa, to_child[0]);
    posix_spawn_file_actions_addclose(&fa, from_child[1]);

    pid_t pid = 0;
    int spawn_rc = posix_spawn(&pid, child_exe, &fa, NULL,
                               child_argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    free(child_argv);
    if (spawn_rc != 0) {
        errno = spawn_rc;
        log_error("could not spawn the Python browser host");
        return 2;
    }
    close(to_child[0]);
    close(from_child[1]);

    RelayArgs to_child_args = { STDIN_FILENO, to_child[1], true };
    RelayArgs from_child_args = { from_child[0], STDOUT_FILENO, false };
    pthread_t t1, t2;
    bool have_t1 = pthread_create(&t1, NULL, relay_thread,
                                  &to_child_args) == 0;
    bool have_t2 = pthread_create(&t2, NULL, relay_thread,
                                  &from_child_args) == 0;

    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
        /* interrupted: wait again */
    }

    /* The child is gone: close the pipes so the relay threads finish. */
    close(to_child[1]);
    close(from_child[0]);
    if (have_t1) {
        pthread_join(t1, NULL);
    }
    if (have_t2) {
        pthread_join(t2, NULL);
    }
    if (g_failed) {
        return 2;
    }
    if (WIFEXITED(status)) {
        return WEXITSTATUS(status);
    }
    return 2;
}
