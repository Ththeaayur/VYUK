import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import record_family as rf

ROOT = Path(__file__).resolve().parents[1]

NAMED_TOOL_CLASSES = {
    "search_email": ("google-gmail", "mail-request"),
    "get_unread_email": ("google-gmail", "mail-request"),
    "get_todays_schedule": ("google-calendar", "calendar-request"),
    "get_upcoming_events": ("google-calendar", "calendar-request"),
    "web_search": ("web-search", "search-query"),
    "get_weather": ("weather-service", "weather-request"),
    "read_page_aloud": ("web-page", "page-fetch"),
    "rss_digest": ("news-feed", "feed-request"),
    "summarise_youtube_video": ("youtube", "caption-request"),
    "download_file": ("download-site", "download-request"),
    "list_app_updates": ("winget", "app-request"),
    "winget_install": ("winget", "app-request"),
    "phone_link_call": ("phone-provider", "voice-call"),
    "social_send": ("whatsapp", "message"),
}

DIRECT_CLASSES = [
    ("location-service", "location-check"),
    ("google-auth", "sign-in"),
    ("update-feed", "download-request"),
    ("model-host", "download-request"),
    ("home-assistant", "home-command"),
    ("companion-phone", "companion-session"),
    ("diagnostics", "diagnostics"),
    ("web-page", "page-fetch"),
    ("windows-update", "update-check"),
    ("spotify", "search-query"),
    ("spotify", "app-request"),
]


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        rf.configure(data_dir=self._tmp.name)
        rf._private_line_written = False
        rf._egress_dedupe_last.clear()
        from core import config as _cfg

        self._cfg = _cfg
        self._old_private = getattr(_cfg.config, "private_mode", False)
        _cfg.config.private_mode = False

    def tearDown(self):
        self._cfg.config.private_mode = self._old_private
        rf.reset_configuration()
        self._tmp.cleanup()

    def entries(self):
        return [e["data"] for e in rf.read_ledger(limit=200)]


class ToolEgressTests(LedgerCase):
    def test_named_tool_classes_record_labelled_entries(self):
        for name, pair in NAMED_TOOL_CLASSES.items():
            with self.subTest(tool=name):
                self.assertEqual(rf.tool_egress_pair(name), pair)
                self.assertTrue(rf.record_tool_egress(name))
        data = self.entries()
        self.assertEqual(len(data), len(NAMED_TOOL_CLASSES))
        for row in data:
            self.assertNotIn("unlabelled", row["why"])
            self.assertIn("via the ", row["purpose"])

    def test_whatsapp_and_telegram_platforms(self):
        self.assertEqual(
            rf.tool_egress_pair("social_send", {"platform": "telegram"}),
            ("telegram", "message"))
        self.assertEqual(
            rf.tool_egress_pair("social_send", {"platform": "whatsapp"}),
            ("whatsapp", "message"))

    def test_local_tool_records_nothing(self):
        self.assertIsNone(rf.tool_egress_pair("get_current_time_date"))
        self.assertEqual(rf.record_tool_egress("get_current_time_date"), "")
        self.assertEqual(self.entries(), [])

    def test_mcp_tool_records(self):
        self.assertEqual(rf.tool_egress_pair("mcp__srv__thing"),
                         ("mcp-server", "tool-call"))

    def test_every_mapped_tool_exists_and_pair_is_labelled(self):
        from core.funnel.tools_registry import tools

        for name, pair in rf.TOOL_EGRESS.items():
            with self.subTest(tool=name):
                self.assertIn(name, tools._tools)
                sentence = rf._ledger_sentence(pair[0], pair[1])
                self.assertNotIn("unlabelled", sentence)

    def test_handler_recorded_tools_not_double_mapped(self):
        for name in ("send_email", "create_calendar_event",
                     "check_for_updates", "download_update",
                     "test_provider_key", "start_companion",
                     "home_control", "agent_call",
                     "save_email_draft",
                     "download_email_attachment"):
            with self.subTest(tool=name):
                self.assertNotIn(name, rf.TOOL_EGRESS)


class DirectEgressTests(LedgerCase):
    def test_named_direct_classes_record_labelled_entries(self):
        for dest, what in DIRECT_CLASSES:
            with self.subTest(destination=dest, what=what):
                self.assertTrue(rf.record_egress_quiet(
                    dest, what, purpose="because you asked"))
        data = self.entries()
        self.assertEqual(len(data), len(DIRECT_CLASSES))
        for row in data:
            self.assertNotIn("unlabelled", row["why"])
            sentence = rf.ledger_entry_sentence({"data": row})
            self.assertNotIn("unlabelled", sentence)

    def test_page_fetch_and_diagnostics_enums_emitted(self):
        rf.record_tool_egress("read_page_aloud")
        rf.record_egress_quiet("diagnostics", "diagnostics",
                               purpose="you approved it")
        whats = {row["what"] for row in self.entries()}
        self.assertIn("page-fetch", whats)
        self.assertIn("diagnostics", whats)

    def test_dedupe_window(self):
        first = rf.record_egress_quiet(
            "network-host", "network-probe", purpose="background",
            dedupe_seconds=3600)
        second = rf.record_egress_quiet(
            "network-host", "network-probe", purpose="background",
            dedupe_seconds=3600)
        self.assertTrue(first)
        self.assertEqual(second, "")
        self.assertEqual(len(self.entries()), 1)

    def test_no_secret_material_in_entries(self):
        rf.record_tool_egress(
            "search_email",
            {"query": "password=hunter2 token abcdefghijklmnop"})
        rf.record_egress_quiet(
            "google-auth", "sign-in",
            purpose="to sign in with token abcdefghijklmnop123456")
        blob = repr(self.entries())
        self.assertNotIn("hunter2", blob)
        self.assertNotIn("abcdefghijklmnop", blob)

    def test_unknown_pair_still_loud(self):
        rf.record_egress("mystery-host", "telepathy")
        row = self.entries()[0]
        self.assertEqual(row["destination"], "unlabelled")
        self.assertIn("unlabelled", row["why"])


class FunnelSeamTests(LedgerCase):
    def test_funnel_success_records_and_refusal_does_not(self):
        from core.funnel.tools_registry import tools

        with mock.patch.dict(
                tools._tools["web_search"],
                {"handler": lambda query="", **kw: "results"}):
            result = tools.execute("web_search", {"query": "vyuk"})
        self.assertEqual(result["status"], "success")
        rows = [r for r in self.entries()
                if r["destination"] == "web-search"]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("vyuk", repr(rows))

    def test_funnel_error_records_attempt_with_outcome(self):
        from core.funnel.tools_registry import tools

        def boom(query="", **kw):
            raise RuntimeError("sent then errored")

        with mock.patch.dict(
                tools._tools["web_search"], {"handler": boom}):
            result = tools.execute("web_search", {"query": "vyuk"})
        self.assertNotEqual(result["status"], "success")
        rows = [r for r in self.entries()
                if r["destination"] == "web-search"]
        self.assertEqual(len(rows), 1)
        self.assertIn("attempt did not succeed", rows[0]["purpose"])


NETWORK_SUBSTRINGS = (
    "urlopen", "webbrowser.open", "QDesktopServices.openUrl",
    "socket.create_connection", "socket.socket", "HTTPConnection",
    "HTTPSConnection", "feedparser", "connect_over_cdp",
    "sock.connect", "self.sock.connect", "_curl_requests.Session",
    "run_local_server", "build_opener", "opener.open",
    "gethostbyname", "getaddrinfo", ".requests.", ".httpx.",
    "_opener().open", "YoutubeDL", "extract_info", ".goto",
    "page.screenshot", "startfile",
)


def network_sites(source):
    hits = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            text = ast.unparse(node.func)
            if text.startswith(("requests.", "httpx.")) or any(
                    part in text for part in NETWORK_SUBSTRINGS):
                hits.append(text)
            elif text.endswith(".users"):
                hits.append("gmail-users")
            elif text.endswith("browser_control") and node.args \
                    and isinstance(node.args[0], ast.Constant) \
                    and node.args[0].value == "goto":
                hits.append("browser_control-goto")
        elif isinstance(node, ast.Constant) \
                and isinstance(node.value, str) \
                and "Microsoft.Update.Session" in node.value:
            hits.append("windows-update-com")
        elif isinstance(node, ast.Attribute) and node.attr == "urlopen":
            hits.append("urlopen-ref")
        elif isinstance(node, ast.List) and node.elts:
            values = [elt.value for elt in node.elts
                      if isinstance(elt, ast.Constant)]
            if values and values[0] == "winget":
                hits.append("winget-argv")
            elif values and values[0] == "softwareupdate":
                hits.append("softwareupdate-argv")
            elif "pip" in values and "install" in values:
                hits.append("pip-argv")
    return hits


COVERED_SITES = {
    "core/agent_call.py": (2, "direct record in fetch and jsonrpc"),
    "core/billing.py": (1, "direct record on Stripe success"),
    "core/click_anywhere_tool.py": (2, "existing vision record; goto under funnel browser tools"),
    "core/companion_client.py": (3, "direct deduped session record"),
    "core/creative_openverse_lane.py": (2, "direct record on search"),
    "core/curl_cffi_lane.py": (1, "funnel curl_cffi_read"),
    "core/degradation.py": (1, "direct deduped probe record"),
    "core/desktop/app_management.py": (8, "direct record in winget backend"),
    "core/desktop/control_plus_files.py": (1, "funnel download_file"),
    "core/funnel/tools_handlers_command_url.py": (7, "funnel web_search and open_url"),
    "core/funnel/tools_handlers_data_services.py": (6, "funnel weather plus direct ipapi record"),
    "core/game_server.py": (4, "funnel game_server"),
    "core/google_services_token.py": (6, "direct sign-in, probe, revoke, refresh records"),
    "core/health/updater_transport.py": (3, "opener for recorded update check and download"),
    "core/home_feeds.py": (2, "direct weather, geocode, news records"),
    "core/homeassistant.py": (4, "direct record in request and registry seams; pinned LAN socket inside both"),
    "core/ip_camera.py": (15, "funnel ip_camera"),
    "core/phase21_tools.py": (1, "funnel open_shared_doc"),
    "core/reach.py": (2, "DNS validation inside recorded Home Assistant connect"),
    "core/resilience/resilience_offline.py": (2, "direct download record"),
    "core/security_scan.py": (1, "funnel security_scan"),
    "core/senses_link.py": (2, "funnel ssl_cert_info"),
    "core/senses_quality.py": (1, "funnel network_quality"),
    "core/senses_wifi.py": (2, "opener for funnel page-fetch tools"),
    "core/skills_network_diag.py": (1, "funnel check_port"),
    "core/skills_network_wake_shares.py": (1, "funnel wake_on_lan"),
    "core/skills_network_web_diag.py": (2, "funnel page and probe tools"),
    "core/skills_network_wifi_net.py": (9, "funnel wifi, public_ip, speed_test"),
    "core/skills_productivity3_life_admin.py": (5, "funnel weather and mail tools"),
    "core/skills_system_apps_startup.py": (3, "funnel winget tools"),
    "core/skills_web6_watch.py": (1, "funnel page_watch and price_watch"),
    "core/social_send.py": (2, "funnel social_send"),
    "core/stage_lighting.py": (4, "funnel stage_lighting"),
    "core/voice/cloud_text_helpers.py": (4, "existing cloud and key-test records"),
    "core/voice/local_assets_diagnose_pack.py": (1, "direct probe record"),
    "core/voice/local_assets_proxy.py": (5, "direct model download record"),
    "core/voice_agent.py": (6, "direct SIP invite and inbound records; RTP socket recreated on restart"),
    "core/watchers_network_system.py": (4, "direct deduped probe records"),
    "core/wormhole.py": (4, "funnel wormhole tools"),
    "core/youtube_captions.py": (4, "funnel summarise_youtube_video"),
    "core/skills_web_research.py": (3, "funnel rss, link, wayback, headers, geolocate and page-watch tools"),
    "core/music_player_rungs.py": (3, "direct record in yt-dlp extract; stream goto rides it"),
    "core/desktop/browser_nav.py": (2, "funnel browser tools; screenshot save is local and consent-gated"),
    "core/desktop/browser_automation.py": (1, "funnel browser tools"),
    "core/desktop/browser_agent_pilots.py": (2, "browser pilot navigation under funnel browser tools"),
    "core/gemini_oauth.py": (2, "direct sign-in record on userinfo fetch"),
    "gui/doctor_page.py": (1, "direct download record on pip repair"),
    "gui/browser_connect_widget.py": (1, "direct store-page record"),
    "gui/window_brain_services.py": (1, "direct update-page record"),
    "gui/window_home_hud.py": (1, "direct update-page record"),
    "gui/window_settings_advcards.py": (2, "direct diagnostics and support-page records"),
    "gui/window_trust.py": (1, "direct diagnostics record"),
    "core/google_services_gmail.py": (10, "direct mail records at list, message, attachment and draft seams; funnel-covered tools suppressed to one entry"),
    "core/music_player_spotify.py": (4, "direct Spotify and YouTube Music records; local-file startfile is not egress"),
    "core/skills_system6_diag.py": (1, "direct Windows Update record"),
}

DELIBERATELY_NOT_EGRESS = {
    "core/browser/bridge_host.py": (1, "localhost IPC to the browser extension host"),
    "core/browser/browser_host_channel.py": (1, "local port pick probe"),
    "core/companion.py": (4, "LAN address and port probes; session recorded at start"),
    "core/desktop/browser_cdp.py": (2, "localhost CDP IPC; browser tools record web egress"),
    "core/desktop/browser_cdp_inspect.py": (1, "localhost CDP IPC"),
    "core/desktop/browser_session.py": (2, "localhost CDP attach"),
    "core/desktop/control_plus_volume_network.py": (1, "own hostname lookup"),
    "core/ebook_library.py": (3, "LAN address and port probes; server recorded at start"),
    "core/ollama_models.py": (6, "localhost Ollama daemon; pull recorded at funnel"),
    "core/resilience/resilience_swaps.py": (1, "generic connect helper; callers record their egress"),
    "core/voice/local_client_lifecycle.py": (4, "localhost Ollama daemon"),
    "core/webengine_proxy.py": (2, "loopback proxy with no consumer in tree"),
    "gui/browser_connect_widget.py": (1, "chrome inspect local page"),
    "gui/pf_permissions.py": (2, "OS settings pages"),
    "gui/window_brain_voice.py": (2, "localhost Ollama check"),
    "gui/window_shell_memoryio.py": (1, "local folder open"),
    "core/desktop/control_system.py": (1, "open_path local file or app launch; no payload leaves through VYUK"),
    "core/funnel/tools_handlers_capture_launch.py": (3, "launch_application local app launch; no payload leaves through VYUK"),
    "core/phase21_tools.py": (2, "local app and file launch; no payload leaves through VYUK"),
    "core/phone_link.py": (1, "fixed ms-phone URI, no payload; call egress records at the funnel"),
    "core/skills_desktop_prefs.py": (1, "fixed ms-settings URI, no payload"),
    "core/skills_plus_apps_files.py": (1, "print verb on a local file"),
}

FLAGGED_SITES = {
    "core/skills_mac.py": (1, "softwareupdate check unrecorded; Mac held by owner order"),
}


class NetworkGuardTests(unittest.TestCase):
    def test_guard_catches_unrecorded_site(self):
        source = (
            "import urllib.request\n"
            "def go(url):\n"
            "    return urllib.request.urlopen(url)\n")
        self.assertEqual(len(network_sites(source)), 2)
        known = {path: count for path, (count, _reason)
                 in COVERED_SITES.items()}
        found = {"core/new_module.py": len(network_sites(source))}
        unaccounted = {
            path: count for path, count in found.items()
            if known.get(path, 0) != count}
        self.assertEqual(unaccounted, {"core/new_module.py": 2})

    def test_every_network_site_is_accounted_for(self):
        accounted = {}
        for table in (COVERED_SITES, DELIBERATELY_NOT_EGRESS,
                      FLAGGED_SITES):
            for path, (count, _reason) in table.items():
                accounted[path] = accounted.get(path, 0) + count
        found = {}
        for root in ("core", "gui"):
            for path in sorted((ROOT / root).rglob("*.py")):
                hits = network_sites(
                    path.read_text(encoding="utf-8", errors="replace"))
                if hits:
                    found[str(path.relative_to(ROOT))] = len(hits)
        self.assertEqual(found, accounted)


if __name__ == "__main__":
    unittest.main()
