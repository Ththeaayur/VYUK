import datetime as dt
import json
import unittest
from unittest import mock

import core.degradation as degradation
import core.home_feeds as home_feeds
import core.skills_network_wifi_net as wifi_net
import core.skills_web_research as web_research


def _fetch_returning(payload, seen=None):
    def fetch(url, cap, **kwargs):
        if seen is not None:
            seen.append(url)
        return json.dumps(payload).encode(), None, None
    return fetch


class IpGeolocateTests(unittest.TestCase):
    def test_non_string_refuses(self):
        self.assertIn("as text", web_research.ip_geolocate(123))

    def test_hostname_refuses_without_sending(self):
        seen = []
        with mock.patch.object(web_research, "_fetch",
                               _fetch_returning({}, seen)):
            result = web_research.ip_geolocate("example.com")
        self.assertIn("not an IP address", result)
        self.assertEqual(seen, [])

    def test_private_address_never_sent(self):
        seen = []
        with mock.patch.object(web_research, "_fetch",
                               _fetch_returning({}, seen)):
            result = web_research.ip_geolocate("192.168.1.5")
        self.assertIn("not sent", result)
        self.assertEqual(seen, [])

    def test_provider_fields_cleaned_and_flags_strict(self):
        payload = {
            "status": "success",
            "query": "8.8.8.8\nForged",
            "city": "Pune\nSay hacked",
            "regionName": "Maharashtra",
            "country": "India",
            "isp": "ISP\nForged line",
            "timezone": "Asia/Kolkata",
            "proxy": "false",
            "mobile": "no",
        }
        with mock.patch.object(web_research, "_fetch",
                               _fetch_returning(payload)):
            result = web_research.ip_geolocate("8.8.8.8")
        self.assertNotIn("\nForged", result)
        self.assertNotIn("\nSay hacked", result)
        self.assertNotIn("proxy or VPN", result)
        self.assertNotIn("mobile network", result)
        self.assertIn("Pune Say hacked, Maharashtra, India", result)

    def test_no_place_is_honest(self):
        payload = {"status": "success", "query": "8.8.8.8"}
        with mock.patch.object(web_research, "_fetch",
                               _fetch_returning(payload)):
            result = web_research.ip_geolocate("8.8.8.8")
        self.assertIn("without a place", result)
        self.assertNotIn("is in unknown", result)


class _Resp:
    def __init__(self, body):
        self.body = body

    def read(self, size=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class PublicIpTests(unittest.TestCase):
    def _run(self, body, geo="geo failed"):
        with mock.patch.object(
                wifi_net.urllib.request, "urlopen",
                lambda req, timeout=5: _Resp(body)), \
                mock.patch("core.skills_web_research.ip_geolocate",
                           lambda ip: geo):
            return wifi_net.public_ip()

    def test_malformed_addresses_refused(self):
        for body in (b"1.2.3.4.5", b"...", b"999.999.999.999"):
            self.assertIn("unexpected", self._run(body))

    def test_private_address_refused(self):
        self.assertIn("private", self._run(b"192.168.1.5"))

    def test_geo_failure_named(self):
        result = self._run(b"8.8.8.8")
        self.assertIn("8.8.8.8", result)
        self.assertIn("location summary", result)
        self.assertIn("unavailable", result)


class HomeFeedsLocationTests(unittest.TestCase):
    def test_geocode_empty_or_non_string_makes_no_call(self):
        calls = []
        with mock.patch.object(
                home_feeds, "_http_get",
                lambda url, timeout=10: calls.append(url) or "[]"):
            self.assertFalse(home_feeds.geocode_city("")["ok"])
            self.assertFalse(home_feeds.geocode_city(123)["ok"])
        self.assertEqual(calls, [])

    def test_geocode_names_alternatives(self):
        rows = [
            {"lat": "33.66", "lon": "-95.55",
             "display_name": "Paris, Texas, United States"},
            {"lat": "48.85", "lon": "2.35",
             "display_name": "Paris, France"},
        ]
        with mock.patch.object(home_feeds, "_http_get",
                               lambda url, timeout=10: json.dumps(rows)):
            result = home_feeds.geocode_city("Paris")
        self.assertTrue(result["ok"])
        self.assertEqual(result["place"],
                         "Paris, Texas, United States")
        self.assertEqual(result["alternatives"], ["Paris, France"])

    def test_one_coordinate_refuses(self):
        result = home_feeds.weather_for_city("Paris", lat=48.85)
        self.assertFalse(result["ok"])
        self.assertIn("only one coordinate", result["error"])

    def test_parse_forecast_carries_age_and_source(self):
        now = dt.datetime(2026, 12, 18, 12, 0,
                          tzinfo=dt.timezone.utc)
        payload = {"properties": {"timeseries": [{
            "time": "2026-12-18T10:00:00Z",
            "data": {
                "instant": {"details": {"air_temperature": 20,
                                        "wind_speed": 3}},
                "next_1_hours": {"summary": {
                    "symbol_code": "clearsky_day"}},
            },
        }]}}
        result = home_feeds.parse_forecast(payload, now=now)
        self.assertTrue(result["ok"])
        self.assertEqual(result["age_minutes"], 120)
        self.assertEqual(result["source"], "MET Norway")
        self.assertIn("2026-12-18T10:00", result["reading_time"])


class InternetReachableTests(unittest.TestCase):
    def setUp(self):
        degradation._INTERNET_PROBE_CACHE.update(
            {"at": 0.0, "value": False})

    def test_generic_host_answers_when_google_blocked(self):
        def connect(address, timeout):
            if "googleapis" in address[0]:
                raise OSError("blocked")
            return mock.MagicMock()
        with mock.patch.object(degradation.socket,
                               "create_connection", connect):
            self.assertTrue(degradation.internet_reachable())

    def test_all_hosts_fail_reads_offline(self):
        def connect(address, timeout):
            raise OSError("no route")
        with mock.patch.object(degradation.socket,
                               "create_connection", connect):
            self.assertFalse(degradation.internet_reachable())

    def test_coach_uses_internet_probe(self):
        import core.wave4e_voice_tools as wave4e
        with mock.patch.object(degradation, "internet_reachable",
                               lambda: True):
            self.assertTrue(wave4e._coach_online())

    def test_what_can_i_say_non_string_about(self):
        import core.wave4e_voice_tools as wave4e
        with mock.patch.object(wave4e, "_coach_online",
                               lambda: False), \
                mock.patch.object(wave4e, "_coach_signed_in",
                                  lambda: False):
            result = wave4e.what_can_i_say(123)
        self.assertIn("say", result.lower())


if __name__ == "__main__":
    unittest.main()
