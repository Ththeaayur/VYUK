import sys
import threading
import types
import unittest
from unittest import mock

import core.mcp_client_bus as bus_module


class _StillAliveThread:
    def __init__(self):
        self.join_timeout = None

    def is_alive(self):
        return True

    def join(self, timeout=None):
        self.join_timeout = timeout


class McpBusLifecycleTests(unittest.TestCase):
    def setUp(self):
        config = {"server": {
            "name": "server",
            "command": "server-command",
            "args": [],
            "enabled": True,
        }}
        with (
            mock.patch.object(
                bus_module, "load_config", return_value=(config, {})),
            mock.patch.object(bus_module, "_load_hashes", return_value={}),
        ):
            self.bus = bus_module.MCPBus()

    def test_bulk_ensure_restarts_a_dead_ready_bus(self):
        state = self.bus._states["server"]
        state.status = "ready"
        self.bus._thread = threading.Thread()
        fake_anyio = types.ModuleType("anyio")
        fake_anyio.run = lambda *args, **kwargs: None
        fakes = {
            "anyio": fake_anyio,
            "fastmcp": types.ModuleType("fastmcp"),
            "mcp": types.ModuleType("mcp"),
        }

        with mock.patch.dict(sys.modules, fakes):
            self.bus.ensure_all_enabled(timeout=0)
            thread = self.bus._thread
            if thread is not None and thread.ident is not None:
                thread.join(timeout=1)

        self.assertEqual(state.status, "idle")
        self.assertIn("server", self.bus._wanted)

    def test_timed_out_shutdown_keeps_live_thread_and_is_not_reported_ready(self):
        state = self.bus._states["server"]
        state.status = "ready"
        thread = _StillAliveThread()
        self.bus._thread = thread

        with self.assertLogs(bus_module.__name__, level="WARNING") as logged:
            self.bus.shutdown()

        self.assertIn("restart is blocked", logged.output[0])
        self.assertEqual(thread.join_timeout, 5.0)
        self.assertIs(self.bus._thread, thread)
        self.assertTrue(state.queue.empty())
        ok, reason = self.bus.ensure_server("server")
        self.assertFalse(ok)
        self.assertIn("shutting down", reason.lower())
        self.assertIs(self.bus._thread, thread)


if __name__ == "__main__":
    unittest.main()
