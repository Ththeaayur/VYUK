import os
import socket
import ssl
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from core import senses_wifi
from core.plain_errors import plain_error_text
from core.senses_wifi import (_clean_proxies, _guarded_addresses,
                              _host_bypasses_proxy, _pinned_connect,
                              _proxy_for_url, looks_like_captive_portal,
                              read_capped_deadline)

PROXY_VARS = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
              "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy")
PORTAL = (b"<html><head><title>Sign in to Wi-Fi</title></head>"
          b"<body><form><input type=\"password\"></form></body></html>")


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in PROXY_VARS}
    env.update(extra)
    return mock.patch.dict(os.environ, env, clear=True)


def no_system_proxies():
    return mock.patch.object(urllib.request, "getproxies",
                             return_value={})


class ProxyEnvTests(unittest.TestCase):
    def test_all_proxy_fallback_and_scheme_wins(self):
        with clean_env(ALL_PROXY="http://all.corp:3128"), \
                no_system_proxies():
            self.assertEqual(_clean_proxies(), {
                "http": "http://all.corp:3128",
                "https": "http://all.corp:3128"})
        with clean_env(ALL_PROXY="http://all.corp:3128",
                       HTTPS_PROXY="http://secure.corp:8443"), \
                no_system_proxies():
            clean = _clean_proxies()
            self.assertEqual(clean["https"], "http://secure.corp:8443")
            self.assertEqual(clean["http"], "http://all.corp:3128")

    def test_empty_env_disables_proxy(self):
        with clean_env(HTTPS_PROXY=""), mock.patch.object(
                urllib.request, "getproxies",
                return_value={"https": "http://sys.corp:8080",
                              "http": "http://sys.corp:8080"}):
            clean = _clean_proxies()
            self.assertNotIn("https", clean)
            self.assertEqual(clean["http"], "http://sys.corp:8080")

    def test_pac_and_garbage_dropped(self):
        with clean_env(HTTPS_PROXY="http://corp/proxy.pac",
                       HTTP_PROXY="not a proxy"), no_system_proxies():
            self.assertEqual(_clean_proxies(), {})

    def test_no_proxy_shapes(self):
        with clean_env(NO_PROXY=".corp.example,10.0.0.0/8,"
                                "host.example:8443,[2001:db8::]/32"):
            self.assertTrue(_host_bypasses_proxy("a.corp.example"))
            self.assertTrue(_host_bypasses_proxy("corp.example"))
            self.assertTrue(_host_bypasses_proxy("10.9.8.7"))
            self.assertFalse(_host_bypasses_proxy("11.0.0.1"))
            self.assertTrue(_host_bypasses_proxy("host.example", 8443))
            self.assertFalse(_host_bypasses_proxy("host.example", 443))
            self.assertTrue(_host_bypasses_proxy("2001:db8::1"))
            self.assertFalse(_host_bypasses_proxy("other.example"))
        with clean_env(NO_PROXY="*"):
            self.assertTrue(_host_bypasses_proxy("anything.example"))
        with clean_env():
            self.assertTrue(_host_bypasses_proxy("localhost"))
            self.assertTrue(_host_bypasses_proxy("::1"))
            self.assertFalse(_host_bypasses_proxy("example.com"))

    def test_proxy_for_url_honours_no_proxy(self):
        with clean_env(HTTPS_PROXY="http://proxy.corp:8080",
                       NO_PROXY="direct.example"), no_system_proxies():
            self.assertEqual(
                _proxy_for_url("https://other.example/"),
                "http://proxy.corp:8080")
            self.assertIsNone(
                _proxy_for_url("https://direct.example/"))


class GuardTests(unittest.TestCase):
    def _resolve_to(self, ip):
        infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                  (ip, 443))]
        return mock.patch("core.reach.socket.getaddrinfo",
                          return_value=infos)

    def test_no_proxy_private_and_metadata_refused(self):
        with clean_env(HTTPS_PROXY="http://proxy.corp:8080",
                       NO_PROXY="evil.example"), no_system_proxies():
            with self._resolve_to("192.168.1.1"):
                refusal, _ = _guarded_addresses(
                    "https://evil.example/")
                self.assertIn("not a public", refusal)
            with self._resolve_to("169.254.169.254"):
                refusal, _ = _guarded_addresses(
                    "https://evil.example/")
                self.assertIn("metadata", refusal)

    def test_proxied_unresolved_allowed_private_refused(self):
        with clean_env(HTTPS_PROXY="http://proxy.corp:8080"), \
                no_system_proxies():
            with mock.patch("core.reach.socket.getaddrinfo",
                            side_effect=socket.gaierror("no")):
                self.assertEqual(
                    _guarded_addresses("https://gone.example/"),
                    (None, []))
            with self._resolve_to("10.0.0.5"):
                refusal, _ = _guarded_addresses(
                    "https://sneaky.example/")
                self.assertIn("not a public", refusal)

    def test_direct_public_pinned(self):
        with clean_env(), no_system_proxies():
            with self._resolve_to("93.184.216.34"):
                refusal, addresses = _guarded_addresses(
                    "https://example.com/")
                self.assertIsNone(refusal)
                self.assertEqual(addresses, ["93.184.216.34"])

    def test_ipv6_literals(self):
        with clean_env(), no_system_proxies():
            refusal, addresses = _guarded_addresses(
                "https://[2606:2800:220:1:248:1893:25c8:1946]/")
            self.assertIsNone(refusal)
            self.assertEqual(len(addresses), 1)
            refusal, _ = _guarded_addresses("https://[::1]/")
            self.assertIsNotNone(refusal)
            refusal, _ = _guarded_addresses(
                "https://[fe80::1%25eth0]/")
            self.assertIsNotNone(refusal)

    def test_http_headers_metadata_refused_without_call(self):
        from core import skills_web_research as wr

        opener = mock.Mock()
        with clean_env(), no_system_proxies(), mock.patch.object(
                wr, "_opener", return_value=opener):
            out = wr.http_headers(
                "http://169.254.169.254/latest/meta-data/")
        self.assertIn("Refused", out)
        opener.open.assert_not_called()


class RedirectTests(unittest.TestCase):
    def _req(self, url):
        return urllib.request.Request(url)

    def test_downgrade_and_loop_refused(self):
        handler = senses_wifi._GuardedRedirectHandler(
            lambda target: None)
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(
                self._req("https://a.example/"), None, 302, "",
                {}, "http://a.example/")
        req = self._req("https://a.example/")
        req._vyuk_redirect_chain = ["https://b.example/"]
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(
                req, None, 302, "", {}, "https://b.example/")

    def test_updater_redirect_downgrade_refused(self):
        from core.health.updater_transport import (
            _UpdateRedirectHandler)

        handler = _UpdateRedirectHandler()
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(
                self._req("https://updates.example/feed"), None,
                302, "", {}, "http://updates.example/feed")

    def test_cloud_redirect_cross_host_refused(self):
        from core.voice.cloud_text_helpers import (
            _KeySafeRedirectHandler)

        handler = _KeySafeRedirectHandler()
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(
                self._req("https://api.provider.example/v1"), None,
                302, "", {}, "https://evil.example/collect")


class PlainErrorTests(unittest.TestCase):
    def test_tls_certificate_plain(self):
        exc = ssl.SSLCertVerificationError(
            1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate "
               "verify failed: self-signed certificate (_ssl.c:1000)")
        out = plain_error_text(exc)
        self.assertIn("security certificate", out)
        self.assertNotIn("SSL", out)
        self.assertNotIn("permission", out.lower())

    def test_url_error_unwrapped(self):
        cases = [
            (urllib.error.URLError(
                ssl.SSLCertVerificationError(
                    1, "certificate verify failed: expired")),
             "security certificate"),
            (urllib.error.URLError(
                "Tunnel connection failed: 407 Proxy "
                "Authentication Required"), "proxy"),
            (urllib.error.URLError(
                socket.gaierror(-2, "Name or service not known")),
             "could not find that address"),
            (urllib.error.URLError(ConnectionRefusedError(
                111, "Connection refused")), "refused"),
            (urllib.error.HTTPError(
                "https://x.example", 407,
                "Proxy Authentication Required", {}, None), "proxy"),
            (ssl.SSLError("EOF occurred in violation of protocol "
                          "(_ssl.c:2427)"), "secure connection"),
        ]
        for exc, needle in cases:
            out = plain_error_text(exc)
            self.assertIn(needle, out, out)
            self.assertNotIn("urlopen", out)
            self.assertNotIn("_ssl", out)


class CaptivePortalTests(unittest.TestCase):
    def test_detection(self):
        self.assertTrue(looks_like_captive_portal(PORTAL))
        self.assertFalse(looks_like_captive_portal(
            b"<html><title>News</title><p>hello</p></html>"))
        self.assertFalse(looks_like_captive_portal(
            b'{"current": {"temperature_2m": 30}}'))

    def test_weather_names_portal(self):
        from core.funnel.tools_handlers_data_services import (
            ToolHandlersDataServicesMixin)

        class FakeHTTP:
            headers = {"Content-Type": "text/html"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, n=-1):
                if getattr(self, "done", False):
                    return b""
                self.done = True
                return PORTAL

        with mock.patch("urllib.request.urlopen",
                        return_value=FakeHTTP()):
            handler = ToolHandlersDataServicesMixin._tool_get_weather
            fn = getattr(handler, "__wrapped__", handler)
            out = fn(ToolHandlersDataServicesMixin(), "Delhi")
        self.assertIn("Wi-Fi sign-in", out)
        self.assertNotIn("Expecting value", out)

    def test_download_tool_portal_and_metered(self):
        from core.desktop import control_plus_files as cpf

        class FakeResp:
            headers = {"Content-Type": "text/html",
                       "Content-Length": str(len(PORTAL))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, n=-1):
                if getattr(self, "done", False):
                    return b""
                self.done = True
                return PORTAL

        class FakeOpener:
            def open(self, req, timeout=None):
                return FakeResp()

        with tempfile.TemporaryDirectory() as td:
            dest = str(Path(td) / "setup.exe")
            with clean_env(), no_system_proxies(), mock.patch(
                    "core.senses_wifi._build_guarded_opener",
                    return_value=FakeOpener()), mock.patch(
                    "core.senses_wifi._guarded_addresses",
                    return_value=(None, ["93.184.216.34"])):
                out = cpf.download_file(
                    "https://example.com/setup.exe", dest)
            self.assertIn("Wi-Fi sign-in", out)
            self.assertFalse(Path(dest).exists())
            self.assertFalse(Path(dest + ".part").exists())

        with mock.patch("core.power_policy.current_policy",
                        return_value={"pause_downloads": True,
                                      "reason": "metered"}):
            out = cpf.download_file(
                "https://example.com/setup.exe",
                str(Path(tempfile.gettempdir()) / "vyuk-nope.exe"))
        self.assertIn("paused", out)
        self.assertIn("metered", out)

    def test_model_download_portal_not_promoted(self):
        from core.voice import local_assets_proxy as lap

        class FakeResp:
            status = 200
            headers = {"Content-Type": "text/html",
                       "Content-Length": str(len(PORTAL))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, n=-1):
                if getattr(self, "done", False):
                    return b""
                self.done = True
                return PORTAL

        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "custom-model.gguf"
            lines = []
            with mock.patch.object(
                    lap, "_open_response",
                    return_value=FakeResp()):
                out = lap.download_file(
                    "https://example.com/custom-model.gguf", dest,
                    lines.append, "custom model")
            self.assertIn("Wi-Fi sign-in", out)
            self.assertFalse(dest.exists())
            self.assertFalse(
                dest.with_suffix(".gguf.part").exists())


class SlowLorisTests(unittest.TestCase):
    def test_deadline_reader_stops_trickle(self):
        class Trickle:
            def read1(self, n):
                time.sleep(0.05)
                return b"x"

        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            read_capped_deadline(Trickle(), 100000, 0.12)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_pinned_connect_budgets_dead_first_address(self):
        calls = []

        def fake_connect(address, timeout=None):
            calls.append((address, timeout))
            if address[0].startswith("2001:"):
                raise OSError("unreachable")
            return mock.Mock()

        with mock.patch.object(senses_wifi.socket,
                               "create_connection", fake_connect):
            sock = _pinned_connect(
                ["2001:db8::1", "93.184.216.34"], 443, 10.0)
        self.assertIsNotNone(sock)
        self.assertEqual(len(calls), 2)
        self.assertLessEqual(calls[0][1], 5.0)
        self.assertGreater(calls[1][1], calls[0][1])


class SniffTests(unittest.TestCase):
    def test_loop_and_cert_port_and_proxy_skip(self):
        from core import senses_link

        class FakeOpener:
            def open(self, req, timeout=None):
                raise urllib.error.HTTPError(
                    req.full_url, 302, "Found",
                    {"Location": "https://a.example:8443/loop"},
                    None)

        with clean_env(), no_system_proxies(), mock.patch.object(
                senses_link, "_build_sniff_opener",
                return_value=FakeOpener()), mock.patch.object(
                senses_link, "_guarded_addresses",
                return_value=(None, ["93.184.216.34"])):
            out = senses_link.sniff_link("https://a.example:8443/loop")
        self.assertFalse(out["ok"])
        self.assertIn("loop", out["verdict"])

        class OkOpener:
            def open(self, req, timeout=None):
                resp = mock.MagicMock()
                resp.getcode.return_value = 200
                resp.headers = {"Content-Type": "text/html"}
                resp.geturl.return_value = req.full_url
                resp.__enter__.return_value = resp
                resp.__exit__.return_value = False
                return resp

        seen = {}

        def fake_cert(host, port=443):
            seen["host"], seen["port"] = host, port
            return {"expires": "2030-01-01", "days_left": 100}

        with clean_env(), no_system_proxies(), mock.patch.object(
                senses_link, "_build_sniff_opener",
                return_value=OkOpener()), mock.patch.object(
                senses_link, "_guarded_addresses",
                return_value=(None, ["93.184.216.34"])), \
                mock.patch.object(senses_link, "_cert_expiry",
                                  fake_cert):
            out = senses_link.sniff_link("https://a.example:8443/x")
        self.assertTrue(out["ok"], out)
        self.assertEqual(seen, {"host": "a.example", "port": 8443})

        with clean_env(HTTPS_PROXY="http://proxy.corp:8080"), \
                no_system_proxies(), mock.patch.object(
                senses_link, "_build_sniff_opener",
                return_value=OkOpener()), mock.patch.object(
                senses_link, "_guarded_addresses",
                return_value=(None, [])), mock.patch.object(
                senses_link, "_cert_expiry",
                side_effect=AssertionError("direct cert probe")):
            out = senses_link.sniff_link("https://a.example/x")
        self.assertTrue(out["ok"], out)
        self.assertIn("through a proxy", out["verdict"])


class CurlLaneRedirectTests(unittest.TestCase):
    def test_default_transport_never_follows_redirects(self):
        import sys
        import types

        from core import curl_cffi_lane

        seen = {}

        class FakeCookies:
            def set(self, *args, **kwargs):
                pass

        class FakeSession:
            def __init__(self, impersonate=None):
                self.cookies = FakeCookies()

            def get(self, url, timeout=None, allow_redirects=True):
                seen["allow_redirects"] = allow_redirects
                return types.SimpleNamespace(
                    status_code=302, text="redirect")

            def close(self):
                pass

        fake = types.ModuleType("curl_cffi")
        fake.requests = types.SimpleNamespace(Session=FakeSession)
        with mock.patch.dict(sys.modules, {"curl_cffi": fake}):
            status, text = curl_cffi_lane._default_transport(
                "https://a.example/", [], "chrome", 5.0)
        self.assertEqual((status, text), (302, "redirect"))
        self.assertIs(seen["allow_redirects"], False)


if __name__ == "__main__":
    unittest.main()
