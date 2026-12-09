"""Run #35 (audit G2+G3): the frozen Kokoro-child dispatch in main.py.

The launcher (core/desktop/kokoro_isolate.py KokoroChild._spawn)
runs [sys.executable, <...>/core/desktop/kokoro_child.py]; in a
frozen build sys.executable IS vyuk.exe, so that invocation must
reach kokoro_child.main() through main.py's dispatch instead of
launching a second VYUK GUI. These tests run main.py as a
subprocess — the same shape as the bridge_host dispatch test in
tests/test_browser_extension_wiring.py — with the real child
script: a ping proves the child entry is actually serving the
JSON-line protocol, and EOF proves it exits 0. No Kokoro assets
are needed: a ping never imports kokoro-onnx (kokoro_child.py
imports it only inside main(), on the first render).
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TREE = Path(__file__).resolve().parent.parent
CHILD_PATH = TREE / "core" / "desktop" / "kokoro_child.py"

_PING = json.dumps({"command": "ping", "protocol": 1}) + "\n"


def _run_main(argv, stdin_text):
    return subprocess.run(
        [sys.executable, str(TREE / "main.py"), *argv],
        input=stdin_text, capture_output=True, text=True,
        timeout=60, cwd=str(TREE))


class TestMainKokoroDispatch(unittest.TestCase):
    def test_path_form_serves_ping_not_gui(self):
        # The exact argv the launcher produces: [exe, <path>/kokoro_child.py].
        proc = _run_main([str(CHILD_PATH)], _PING)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        reply = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(
            reply, {"ok": True, "protocol": 1, "command": "ping"})

    def test_path_form_exits_zero_on_stdin_eof(self):
        proc = _run_main([str(CHILD_PATH)], "")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_dash_m_form_serves_ping(self):
        # Belt-and-braces form, same shape as the bridge_host dispatch.
        proc = _run_main(["-m", "core.desktop.kokoro_child"], _PING)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        reply = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(
            reply, {"ok": True, "protocol": 1, "command": "ping"})

    def test_same_named_file_elsewhere_is_not_the_child(self):
        # Unfrozen, only the real tree path matches: a stray file
        # called kokoro_child.py elsewhere must not be hijacked
        # into the child (e.g. a Send-to-VYUK handover). It falls
        # through to the GUI path instead — which either exits
        # non-zero here (no display/Qt) or sits in its event loop
        # until the timeout — but it must NOT answer the ping.
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            stray = Path(tmp) / "kokoro_child.py"
            stray.write_text("# not the Kokoro child\n", encoding="utf-8")
            try:
                proc = subprocess.run(
                    [sys.executable, str(TREE / "main.py"), str(stray)],
                    input=_PING, capture_output=True, text=True,
                    timeout=30, cwd=str(TREE))
            except subprocess.TimeoutExpired as exc:
                stdout = exc.stdout or ""
                if isinstance(stdout, bytes):
                    stdout = stdout.decode("utf-8", "replace")
                self.assertNotIn('"command": "ping"', stdout)
                return
            self.assertNotEqual(proc.returncode, 0,
                                "stray kokoro_child.py was dispatched")
            self.assertNotIn('"command": "ping"', proc.stdout)


if __name__ == "__main__":
    unittest.main()
