import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from google.auth.credentials import AnonymousCredentials

import core.google_services_services as services


class _SlowHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(0.25)
        try:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        except OSError:
            pass

    def log_message(self, *_args):
        pass


class GoogleServicesTransportTests(unittest.TestCase):
    def test_service_build_uses_bounded_authenticated_transport(self):
        creds = AnonymousCredentials()
        built = {}

        def capture_build(api, version, **kwargs):
            built.update(api=api, version=version, **kwargs)
            return object()

        with (
            mock.patch.object(services, "is_connected", return_value=True),
            mock.patch.object(
                services, "_load_credentials_detailed",
                return_value=(creds, "ok", "")),
            mock.patch(
                "googleapiclient.discovery.build",
                side_effect=capture_build,
            ),
        ):
            service, state, detail = services._resolve_service("gmail", "v1")

        self.assertIsNotNone(service)
        self.assertEqual((state, detail), ("ok", ""))
        self.assertEqual((built["api"], built["version"]), ("gmail", "v1"))
        self.assertFalse(built["cache_discovery"])
        self.assertNotIn("credentials", built)
        self.assertEqual(
            built["http"].http.timeout, services.GOOGLE_API_TIMEOUT_SECONDS)

    def test_stalled_local_response_times_out(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with mock.patch.object(services, "GOOGLE_API_TIMEOUT_SECONDS", 0.05):
                http = services._authorized_http(AnonymousCredentials())

            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                http.request(
                    f"http://127.0.0.1:{server.server_port}/")
            self.assertLess(time.monotonic() - started, 0.5)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=1)


if __name__ == "__main__":
    unittest.main()
