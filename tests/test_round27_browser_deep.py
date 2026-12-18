import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import browser_dispatch as dispatch
from core.browser import site_grants as grants
from core.desktop import browser_click as click_mod
from core.desktop import browser_nav as nav
from core.desktop import browser_session as session


class FakePage:
    def __init__(self, title="Page", url="https://a.example/",
                 closed=False, hist="landed", front=True):
        self._title = title
        self.url = url
        self._closed = closed
        self._hist = hist
        self._front = front
        self.waited = None
        self.context = None
        self.listeners = {}

    def title(self):
        return self._title

    def is_closed(self):
        return self._closed

    def close(self):
        self._closed = True

    def go_back(self, **kw):
        return self._hist

    def go_forward(self, **kw):
        return self._hist

    def reload(self, **kw):
        return object()

    def goto(self, url, **kw):
        self.url = url

    def wait_for_load_state(self, *a, **kw):
        pass

    def wait_for_timeout(self, ms):
        self.waited = ms

    def bring_to_front(self):
        pass

    def evaluate(self, js):
        if "hasFocus" in js:
            return self._front
        if "scrollY" in js and "scrollBy" not in js \
                and "scrollTo" not in js:
            return getattr(self, "y", 0)
        if "scrollBy" in js:
            self.y = getattr(self, "y", 0) + 600
        return None

    def on(self, event, handler):
        self.listeners[event] = handler

    def remove_listener(self, event, handler):
        self.listeners.pop(event, None)


class FakeContext:
    def __init__(self, pages):
        self.pages = list(pages)
        for page in self.pages:
            page.context = self

    def on(self, *a):
        pass

    def new_page(self):
        page = FakePage(title="", url="about:blank")
        page.context = self
        self.pages.append(page)
        return page


class SessionCase(unittest.TestCase):
    def setUp(self):
        self._saved = dict(session._state)

    def tearDown(self):
        session._state.clear()
        session._state.update(self._saved)

    def install(self, pages, active=None):
        ctx = FakeContext(pages)
        session._state["context"] = ctx
        session._state["page"] = active if active is not None else (
            pages[0] if pages else None)
        session._state["other_context_tabs"] = 0
        return ctx


class GrantScopeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self._tmp.name

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = self._old
        self._tmp.cleanup()

    def test_bare_suffix_never_granted(self):
        for site in ("com", "uk", "co.uk", "123", "example.123"):
            with self.assertRaises(ValueError, msg=site):
                grants.grant_site(site)
        self.assertEqual(grants.list_grants(), [])
        self.assertFalse(grants.is_granted("bank.com"))

    def test_localhost_and_normal_site_still_grant(self):
        grants.grant_site("localhost")
        grants.grant_site("https://Example.com/login")
        self.assertTrue(grants.is_granted("example.com"))
        self.assertTrue(grants.is_granted("sub.example.com"))
        self.assertFalse(grants.is_granted("notexample.com"))

    def test_hand_edited_suffix_grant_ignored(self):
        path = grants.grants_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": 1, "grants": {
            "com": {}, "co.uk": {}, "real.example.com": {}}}),
            encoding="utf-8")
        self.assertFalse(grants.is_granted("bank.com"))
        self.assertFalse(grants.is_granted("bank.co.uk"))
        self.assertTrue(grants.is_granted("real.example.com"))

    def test_revoke_subdomain_keeps_parent_grant(self):
        grants.grant_site("example.com")
        grants.grant_site("other.org")
        grants.revoke_site("sub.example.com")
        self.assertEqual(grants.list_grants(),
                         ["example.com", "other.org"])
        grants.revoke_site("example.com")
        self.assertEqual(grants.list_grants(), ["other.org"])

    def test_non_string_shapes_refuse_plainly(self):
        with self.assertRaises(ValueError):
            grants.grant_site(123)
        self.assertFalse(grants.is_granted(123))
        self.assertEqual(grants.revoke_site(None), {})
        prompt = grants.site_grant_prompt("a.com\nForged: yes")
        self.assertNotIn("\n", prompt)
        self.assertIn("this site", grants.site_grant_prompt(123))

    def test_denylist_unreadable_fails_closed(self):
        grants.grant_site("example.com")
        with mock.patch("core.browser.denylist.is_denied_url",
                        side_effect=RuntimeError("broken")):
            self.assertFalse(grants.is_granted("example.com"))


class HistoryTests(SessionCase):
    def test_no_history_is_not_claimed_as_movement(self):
        self.install([FakePage(hist=None)])
        out = nav._impl_history("back")
        self.assertIn("no earlier page", out)
        self.assertNotIn("Went back", out)
        out = nav._impl_history("forward")
        self.assertIn("no later page", out)

    def test_unknown_history_action_does_nothing(self):
        page = FakePage()
        page.reload = mock.Mock(side_effect=AssertionError("reloaded"))
        self.install([page])
        out = nav._impl_history("sideways")
        self.assertIn("nothing was done", out)

    def test_timeout_without_commit_names_still_on(self):
        page = FakePage(url="https://old.example/")

        def boom(url, **kw):
            raise TimeoutError("Timeout 20000ms exceeded")
        page.goto = boom
        self.install([page])
        out = nav._impl_goto("https://new.example/")
        self.assertIn("Couldn't reach", out)
        self.assertIn("still on", out)
        self.assertNotIn("navigation is under way", out)

    def test_timeout_after_commit_still_loading(self):
        page = FakePage(url="https://old.example/")

        def slow(url, **kw):
            page.url = url
            raise TimeoutError("Timeout 20000ms exceeded")
        page.goto = slow
        self.install([page])
        out = nav._impl_goto("https://new.example/")
        self.assertIn("Still loading", out)


class TabHandleTests(SessionCase):
    def test_one_stale_handle_does_not_kill_recovery(self):
        class Boom(FakePage):
            def is_closed(self):
                raise RuntimeError("stale handle")
        good = FakePage(title="Good")
        stale = Boom()
        self.install([stale, good], active=Boom())
        self.assertIs(session._active_page(), good)

    def test_dead_context_refuses_plainly(self):
        class BoomCtx:
            @property
            def pages(self):
                raise RuntimeError("context closed")
        session._state["context"] = BoomCtx()
        session._state["page"] = None
        self.assertIn("couldn't read the tab list",
                      nav._impl_list_tabs())
        self.assertIn("couldn't read the tab list",
                      nav._impl_switch_tab(0))
        self.assertIn("0 tab(s) open", session._impl_status())

    def test_list_tabs_capped_and_labels_single_line(self):
        pages = [FakePage(title=f"T{i}\nForged line",
                          url=f"https://x{i}.example/")
                 for i in range(60)]
        self.install(pages)
        out = nav._impl_list_tabs()
        self.assertIn("60 tab(s) open", out)
        self.assertIn("10 more tab(s) not listed", out)
        self.assertNotIn("\nForged line", out)
        self.assertLessEqual(len(out.splitlines()), 52)

    def test_page_label_bounded(self):
        label = session._page_label(FakePage(
            title="x" * 5000, url="https://a/" + "y" * 5000))
        self.assertLess(len(label), 400)

    def test_switch_shapes_and_front_failure(self):
        pages = [FakePage(title="One"), FakePage(title="Two")]
        self.install(pages)
        self.assertIn("whole number", nav._impl_switch_tab(True))
        self.assertIn("whole number", nav._impl_switch_tab(1.5))
        self.assertIn("Switched to tab: 'Two'",
                      nav._impl_switch_tab("01"))

        def boom():
            raise RuntimeError("window gone")
        pages[0].bring_to_front = boom
        out = nav._impl_switch_tab(0)
        self.assertIn("couldn't bring it to the front", out)
        self.assertNotIn("Switched to tab:", out)

    def test_switch_to_closed_tab_recovers(self):
        pages = [FakePage(title="One"), FakePage(title="Two")]
        self.install(pages)

        def close_then_boom():
            pages[1]._closed = True
            raise RuntimeError("Target closed")
        pages[1].bring_to_front = close_then_boom
        out = nav._impl_switch_tab(1)
        self.assertIn("closed before I could switch", out)
        self.assertIs(session._state["page"], pages[0])

    def test_other_context_tabs_disclosed(self):
        main = FakeContext([FakePage(title="Main")])
        extra = FakeContext([FakePage(), FakePage(), FakePage()])

        class Browser:
            contexts = [main, extra]
        self.assertTrue(session._adopt_browser(Browser(), mode="cdp"))
        out = session._impl_status()
        self.assertIn("1 tab(s) open", out)
        self.assertIn("3 more tab(s)", out)
        self.assertIn("can't see or drive", out)


class ArgumentShapeTests(SessionCase):
    def test_goto_and_new_tab_shapes(self):
        ctx = self.install([FakePage()])
        self.assertIn("needs a url as text", nav._impl_goto(123))
        self.assertIn("needs a url as text", nav._impl_new_tab(123))
        out = nav._impl_new_tab("file:///etc/passwd")
        self.assertIn("No new tab was opened", out)
        self.assertEqual(len(ctx.pages), 1)

    def test_new_tab_navigation_failure_closes_blank(self):
        page = FakePage()
        ctx = self.install([page])

        def boom(url, **kw):
            raise RuntimeError("net::ERR_NAME_NOT_RESOLVED")
        original = FakePage.goto
        FakePage.goto = boom
        try:
            out = nav._impl_new_tab("https://nope.example/")
        finally:
            FakePage.goto = original
        self.assertIn("blank new tab was closed", out)
        self.assertEqual(
            [p for p in ctx.pages if not p.is_closed()], [page])

    def test_wait_scroll_screenshot_shapes(self):
        self.install([FakePage()])
        self.assertIn("number of seconds", nav._impl_wait("abc"))
        self.assertIn("number of seconds",
                      nav._impl_wait(float("nan")))
        self.assertIn("number of seconds",
                      nav._impl_wait(float("inf")))
        self.assertIn("number of seconds", nav._impl_wait(True))
        self.assertIn("Waited 0s", nav._impl_wait(0))
        self.assertIn("didn't scroll anywhere",
                      nav._impl_scroll("sideways", 600))
        self.assertIn("whole number", nav._impl_scroll("down", True))
        self.assertIn("whole number", nav._impl_scroll("down", 600.9))
        self.assertIn("direction needs",
                      nav._impl_scroll(123, 600))
        self.assertIn("path needs to be text",
                      nav._impl_screenshot(123))

    def test_dispatch_action_shapes(self):
        self.assertIn("needs an action as text",
                      dispatch.browser_control(123))
        self.assertIn("needs an action as text",
                      dispatch.browser_read(123))
        out = dispatch.browser_control("bogus\naction")
        self.assertIn("Unknown browser_control action: 'bogus action'",
                      out)


class FakeLoc:
    def __init__(self, on_click=None):
        self._on_click = on_click

    def scroll_into_view_if_needed(self, timeout=None):
        pass

    def click(self, timeout=None, button=None):
        if self._on_click:
            self._on_click()

    def evaluate(self, js):
        return {"file": False, "submit": False}


class DownloadReceiptTests(SessionCase):
    def _act(self, page, loc):
        with mock.patch.object(click_mod, "_element_identity",
                               return_value="Download report"), \
                mock.patch.object(click_mod, "_page_probe",
                                  return_value={}), \
                mock.patch.object(click_mod, "_change_sentence",
                                  return_value=(
                                      "The page looks unchanged.")), \
                mock.patch.object(click_mod, "_settle",
                                  return_value=True):
            return click_mod._act_on_element(
                page, loc, display="'Download report'",
                ask="Download report", kind="click", confirm=False)

    def test_download_started_named_not_claimed_finished(self):
        page = FakePage()
        ctx = FakeContext([page])

        class Download:
            suggested_filename = "report\nForged.pdf"

        def fire():
            page.listeners["download"](Download())
        out = self._act(page, FakeLoc(on_click=fire))
        self.assertIn("A download started", out)
        self.assertIn("can't confirm it finished", out)
        self.assertNotIn("No effect followed", out)
        self.assertNotIn("\nForged", out)
        self.assertEqual(page.listeners, {})

    def test_new_tab_from_click_named(self):
        page = FakePage()
        ctx = FakeContext([page])

        def open_tab():
            ctx.new_page()
        out = self._act(page, FakeLoc(on_click=open_tab))
        self.assertIn("A new tab opened from that click", out)
        self.assertNotIn("No effect followed", out)

    def test_plain_no_effect_unchanged(self):
        page = FakePage()
        FakeContext([page])
        out = self._act(page, FakeLoc())
        self.assertIn("No effect followed", out)


if __name__ == "__main__":
    unittest.main()
