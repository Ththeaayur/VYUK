"""Installer Phase 5, slice A — staging homepage gates.

Guards the staging copy at ``docs/site/index.html``:

* parses as HTML (no malformed markup);
* carries NO stale email line (the old "cannot read your email"
  wording, outdated since Phase 14 added email read+reply);
* invents NO size or SHA-256 and links NO VirusTotal report —
  there is no real Release asset yet, so size/SHA-256 must be
  explicit to-be-filled placeholders, never "about 800 MB"
  (plan arithmetic, never measured) and never a fabricated hash;
* every ``href`` resolves to a real file, a live URL on the
  allowlist, or a labelled in-page placeholder — never a dead link.

Stdlib only. Run: ``python -m pytest tests/test_install_phase5_page.py``
"""

import pathlib
import re
import unittest
from html.parser import HTMLParser

TREE = pathlib.Path(__file__).resolve().parent.parent
PAGE = TREE / "docs" / "site" / "index.html"

# Absolute URLs the page is allowed to link to. Anything else
# absolute must be added here deliberately, never by accident.
ALLOWED_ABSOLUTE = {
    "https://ththeaayur.github.io/VYUK/privacy-policy.html",
    "https://github.com/Ththeaayur/VYUK",
}


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs = []
        self.ids = set()
        self.text_parts = []
        self.errors = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if "href" in d:
            self.hrefs.append(d["href"])
        if "id" in d:
            self.ids.add(d["id"])

    def handle_data(self, data):
        self.text_parts.append(data)

    def error(self, message):  # pragma: no cover - HTMLParser hook
        self.errors.append(message)


def _load():
    html = PAGE.read_text(encoding="utf-8")
    parser = _Parser()
    parser.feed(html)
    parser.close()
    return html, parser


class TestPhase5Page(unittest.TestCase):
    def test_page_exists_and_parses(self):
        self.assertTrue(PAGE.is_file(), "docs/site/index.html missing")
        html, parser = _load()
        self.assertEqual(parser.errors, [])
        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn("</html>", html)

    def test_no_stale_email_line(self):
        html, _ = _load()
        lowered = html.lower()
        for stale in (
            "cannot read your email",
            "cannot read, search, or summarise your mail",
            "mail reading is not part of the free product",
            "it cannot read your email",
        ):
            self.assertNotIn(stale, lowered, f"stale email line present: {stale!r}")
        # The honest replacement must be present instead.
        self.assertIn("can read and reply to email", lowered)

    def test_no_invented_size_or_sha(self):
        html, _ = _load()
        lowered = html.lower()
        self.assertNotIn("800 mb", lowered, "'about 800 MB' is plan arithmetic, never measured")
        self.assertNotIn("about 800", lowered)
        self.assertNotRegex(html, r"\b[0-9a-f]{64}\b", "a 64-hex SHA-256 must never be invented")
        self.assertNotIn("virustotal.com", lowered, "never invent a VirusTotal link")
        # Placeholders must be present instead.
        self.assertIn("size and sha-256 will be filled in from the release build", lowered)
        self.assertIn("coming with the release", lowered)
        self.assertIn("coming soon", lowered)

    def test_required_sections_and_facts(self):
        _, parser = _load()
        text = " ".join(parser.text_parts)
        lowered = text.lower()
        for fragment in (
            "talk to your whole computer",
            "what vyuk does",
            "what vyuk does not do",
            "privacy",
            "download",
            "questions",
            "contact",
            "version 6.3.0",
            "windows 10/11",
            "macos 15",
            "more info",
            "run anyway",
            "right-click",
        ):
            self.assertIn(fragment, lowered, f"missing page content: {fragment!r}")
        # No claims the product cannot do: nothing here promises
        # a feature outside the spec (spot-check the hype words).
        for hype in ("revolutionary", "ai-powered future"):
            self.assertNotIn(hype, lowered)

    def test_every_href_resolves(self):
        _, parser = _load()
        for href in parser.hrefs:
            if href.startswith("#"):
                target = href[1:]
                self.assertIn(
                    target, parser.ids,
                    f"in-page link #{target} has no matching id — dead link",
                )
            elif href.startswith("http://") or href.startswith("https://"):
                self.assertIn(
                    href, ALLOWED_ABSOLUTE,
                    f"absolute link {href!r} is not on the allowlist",
                )
            else:
                # A relative link must be a real file next to the page.
                target = (PAGE.parent / href).resolve()
                self.assertTrue(
                    target.is_file(),
                    f"relative link {href!r} does not resolve to a real file",
                )
        # The two download buttons must not point at a file that
        # does not exist: both are in-page anchors (checked above),
        # and neither may be a bare "#" or a Releases-page link.
        for href in parser.hrefs:
            self.assertNotEqual(href, "#", "bare '#' link is a dead link")
            self.assertNotIn("releases", href, "no link to the Releases page as a download")


if __name__ == "__main__":
    unittest.main()
