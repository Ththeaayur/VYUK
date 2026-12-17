"""Phase 14 (14a): email read + reply — scope plumbing, triage,
drafts, CASA record.

Stdlib only, no network, no credentials — every service here is
a fake that records its calls. The scope tests prove the
sentence a sign-in WITHOUT the mail scope gets (the refusal
with the fix), never a fake "not connected" or "inbox zero".
"""
try:
    from _census import CONFIRM_COUNT, EFFECTFUL_COUNT, PARAM_COUNT, READ_COUNT, TOOL_COUNT
except ImportError:
    from tests._census import CONFIRM_COUNT, EFFECTFUL_COUNT, PARAM_COUNT, READ_COUNT, TOOL_COUNT

import base64
import json
import pathlib
import tempfile
import unittest
from email import message_from_bytes

from core import google_services_gmail as gmail
from core.google_services_helpers import (
    GMAIL_COMPOSE_SCOPE,
    GMAIL_READONLY_SCOPE,
    GMAIL_SEND_SCOPE,
)
from core.google_services_token import BYOK_SCOPES, SCOPES
from core.google_signin import VYUK_SCOPES


def _b64(text):
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def _gmail_message(mid, sender, subject, body, snippet=None):
    return {
        "id": mid,
        "threadId": "t-" + mid,
        "snippet": snippet if snippet is not None else subject + " snippet",
        "payload": {
            "mimeType": "text/plain",
            "body": {"data": _b64(body)},
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
                {"name": "Date",
                 "value": "Mon, 23 Nov 2026 09:00:00 +0530"},
            ],
        },
    }


class _Req:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.response


class _FakeGmailMessages:
    def __init__(self, messages, list_error=None):
        self._messages = {m["id"]: m for m in messages}
        self._list_error = list_error

    def list(self, **kwargs):
        if self._list_error is not None:
            return _Req(error=self._list_error)
        return _Req({"messages": [{"id": mid}
                                  for mid in self._messages]})

    def get(self, **kwargs):
        msg = self._messages.get(kwargs.get("id"))
        if msg is None:
            return _Req(error=Exception("404: message not found"))
        return _Req(dict(msg))

    def send(self, **kwargs):
        return _Req({"id": "sent-1"})


class _FakeDrafts:
    def __init__(self):
        self.created = []
        self.create_error = None

    def create(self, **kwargs):
        if self.create_error is not None:
            return _Req(error=self.create_error)
        self.created.append(dict(kwargs))
        return _Req({"id": "d-1",
                     "message": {"id": "m-draft-1",
                                 "threadId": "t-m1"}})


class _FakeGmailUsers:
    def __init__(self, messages, list_error=None):
        self._messages = _FakeGmailMessages(messages, list_error)
        self._drafts = _FakeDrafts()

    def messages(self):
        return self._messages

    def drafts(self):
        return self._drafts


class _FakeGmailService:
    def __init__(self, messages, list_error=None):
        self._users = _FakeGmailUsers(messages, list_error)

    def users(self):
        return self._users


class _Creds:
    """Fake credentials carrying a granted_scopes set, the way
    google-auth records what the server granted."""

    def __init__(self, scopes):
        self.granted_scopes = set(scopes)


class _GmailBase(unittest.TestCase):
    def setUp(self):
        self._orig_service = gmail._service_or_failure
        self._orig_mail_service = gmail._mail_read_service_or_failure
        self._orig_write = gmail._write_service_or_failure
        self._orig_path = gmail._snooze_path
        self._orig_load_creds = gmail._load_credentials
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._store = pathlib.Path(self._tmp.name) / "email_snoozed.json"
        gmail._snooze_path = lambda path=None: self._store
        # No token by default: granted scopes cannot be
        # determined, so reads proceed (the "don't guess" rule).
        gmail._load_credentials = lambda: None

    def tearDown(self):
        gmail._service_or_failure = self._orig_service
        gmail._mail_read_service_or_failure = self._orig_mail_service
        gmail._write_service_or_failure = self._orig_write
        gmail._snooze_path = self._orig_path
        gmail._load_credentials = self._orig_load_creds

    def _serve_gmail(self, messages, list_error=None):
        svc = _FakeGmailService(messages, list_error)
        gmail._service_or_failure = lambda *a: (svc, None)
        gmail._mail_read_service_or_failure = lambda *a, **k: (svc, None)
        # Writes (drafts) go through the write-service seam,
        # not the read seam — serve them from the same fake.
        gmail._write_service_or_failure = lambda *a: (svc, "")
        return svc

    def _grant_scopes(self, scopes):
        # A stored sign-in whose granted scopes are exactly this
        # set — the scope check reads them, never the request.
        gmail._load_credentials = lambda: _Creds(scopes)


class TestScopePlumbing(_GmailBase):
    def test_default_scopes_include_mail_read_and_compose(self):
        self.assertIn(GMAIL_READONLY_SCOPE, SCOPES)
        self.assertIn(GMAIL_COMPOSE_SCOPE, SCOPES)
        self.assertIn(GMAIL_SEND_SCOPE, SCOPES)

    def test_one_tap_scopes_include_mail_read_and_compose(self):
        self.assertIn(GMAIL_READONLY_SCOPE, VYUK_SCOPES)
        self.assertIn(GMAIL_COMPOSE_SCOPE, VYUK_SCOPES)

    def test_byok_scopes_include_compose(self):
        self.assertIn(GMAIL_READONLY_SCOPE, BYOK_SCOPES)
        self.assertIn(GMAIL_COMPOSE_SCOPE, BYOK_SCOPES)

    def test_unread_without_read_scope_is_a_scope_sentence(self):
        self._serve_gmail([_gmail_message(
            "m1", "a@example.com", "Hi", "hello")])
        self._grant_scopes({GMAIL_SEND_SCOPE})
        out = gmail.unread_email()
        self.assertIn("needs one more permission", out)
        self.assertIn("reconnect Google", out)
        self.assertNotIn("isn't connected", out)
        self.assertNotIn("inbox zero", out)

    def test_unread_with_read_scope_reads(self):
        self._serve_gmail([_gmail_message(
            "m1", "a@example.com", "Hi", "hello")])
        self._grant_scopes({GMAIL_READONLY_SCOPE, GMAIL_SEND_SCOPE})
        out = gmail.unread_email()
        self.assertIn("Hi", out)

    def test_api_scope_refusal_is_a_scope_sentence(self):
        # A token whose granted scopes cannot be inspected
        # (older token file) gets the API's own 403 — which the
        # read path classifies as a scope refusal, not a generic
        # fetch failure and never "inbox zero".
        self._serve_gmail(
            [], list_error=Exception(
                "403: Request had insufficient authentication scopes."))
        out = gmail.unread_email()
        self.assertIn("needs one more permission", out)
        self.assertNotIn("inbox zero", out)

    def test_generic_fetch_failure_is_not_a_scope_sentence(self):
        self._serve_gmail(
            [], list_error=Exception("mail service broke"))
        out = gmail.unread_email()
        self.assertIn("Couldn't read your mail", out)
        self.assertNotIn("inbox zero", out)
        self.assertNotIn("needs one more permission", out)

    def test_search_scope_refusal_is_a_scope_sentence(self):
        self._serve_gmail(
            [], list_error=Exception("403 insufficient permissions"))
        out = gmail.search_email("invoice")
        self.assertIn("needs one more permission", out)


class TestTriageRules(unittest.TestCase):
    def test_question_mark_needs_reply(self):
        self.assertEqual(
            gmail._classify_triage("Q3 budget?", "see attached"), "needs-reply")

    def test_request_phrase_needs_reply(self):
        for text in ("Please confirm your attendance",
                     "Could you send me the slides",
                     "Let me know when you are free",
                     "Can you review this"):
            self.assertEqual(
                gmail._classify_triage("Subject", text), "needs-reply",
                text)

    def test_plain_update_is_fyi(self):
        self.assertEqual(
            gmail._classify_triage(
                "Newsletter", "This week in photos, no action needed"),
            "FYI")

    def test_question_in_body_counts(self):
        self.assertEqual(
            gmail._classify_triage(
                "Lunch", "Are you coming on Friday"), "needs-reply")

    def test_confirmed_is_fyi_not_a_request(self):
        # Word-boundary matching: "confirmed" must not trip the
        # "confirm" rule — an appointment confirmation is FYI.
        self.assertEqual(
            gmail._classify_triage(
                "Dentist", "Your appointment is confirmed for Monday"),
            "FYI")
        self.assertEqual(
            gmail._classify_triage(
                "Thanks", "I am pleased to confirm the booking"),
            "needs-reply")


class TestTriageTool(_GmailBase):
    def _three(self):
        return [
            _gmail_message("m1", "boss@example.com", "Report?",
                           "Can you send me the report by Friday"),
            _gmail_message("m2", "news@example.com", "Newsletter",
                           "This week in photos, no action needed"),
            _gmail_message("m3", "clinic@example.com", "Dentist",
                           "Your appointment is confirmed for Monday"),
        ]

    def test_triage_classes_each_message(self):
        self._serve_gmail(self._three())
        out = gmail.get_email_triage()
        # Read transparency: the turn says what it read first.
        self.assertIn("I read 3 unread emails", out)
        self.assertIn("1 needs a reply", out)
        self.assertIn("2 FYI", out)
        self.assertIn("boss@example.com", out)
        self.assertIn("needs-reply", out)
        self.assertIn("[id: m1]", out)
        self.assertIn("[id: m2]", out)

    def test_triage_empty_inbox_is_inbox_zero(self):
        self._serve_gmail([])
        self.assertEqual(gmail.get_email_triage(),
                         "No unread email — inbox zero.")

    def test_triage_failed_fetch_never_reads_as_inbox_zero(self):
        self._serve_gmail(
            [], list_error=Exception("mail service broke"))
        out = gmail.get_email_triage()
        self.assertIn("Couldn't read your mail", out)
        self.assertNotIn("inbox zero", out)

    def test_triage_scope_refusal_is_a_scope_sentence(self):
        self._serve_gmail(
            [], list_error=Exception("403 insufficient permissions"))
        out = gmail.get_email_triage()
        self.assertIn("needs one more permission", out)
        self.assertNotIn("inbox zero", out)

    def test_triage_lists_snoozed_as_snoozed(self):
        self._serve_gmail(self._three())
        gmail._save_snoozed([{
            "message_id": "m3", "thread_id": "t-m3",
            "subject": "Dentist", "sender": "clinic@example.com",
            "snoozed_at": "2026-11-22T10:00:00+05:30",
            "snooze_until": "2999-01-01T09:00:00+05:30"}])
        out = gmail.get_email_triage()
        self.assertIn("1 needs a reply", out)
        self.assertIn("1 FYI", out)
        self.assertIn("1 snoozed", out)
        self.assertIn("snoozed", out)
        # The snoozed mail is named from the snooze store, not
        # re-fetched: its sender and subject still appear.
        self.assertIn("clinic@example.com", out)
        self.assertIn("Dentist", out)

    def test_triage_announces_what_it_read(self):
        self._serve_gmail(self._three())
        out = gmail.get_email_triage()
        self.assertTrue(out.startswith("I read 3 unread emails"))


class TestSaveDraft(_GmailBase):
    def test_draft_saved_with_id(self):
        svc = self._serve_gmail([])
        out = gmail.save_email_draft(
            to="priya@example.com", subject="Re: lunch",
            body="See you at noon")
        self.assertIn("Draft saved to priya@example.com", out)
        self.assertIn("Gmail draft id d-1", out)
        self.assertIn("edit and send it from Gmail", out)
        self.assertEqual(len(svc._users._drafts.created), 1)
        payload = svc._users._drafts.created[0]["body"]
        raw = message_from_bytes(
            base64.urlsafe_b64decode(payload["message"]["raw"]))
        self.assertEqual(raw["To"], "priya@example.com")
        self.assertEqual(raw["Subject"], "Re: lunch")
        self.assertIn("See you at noon", raw.get_payload())

    def test_draft_reply_threads(self):
        svc = self._serve_gmail([])
        gmail.save_email_draft(
            to="boss@example.com", subject="Re: Report",
            body="Here it is", thread_id="t-m1",
            in_reply_to="<m1@example.com>")
        payload = svc._users._drafts.created[0]["body"]
        self.assertEqual(payload["message"]["threadId"], "t-m1")
        raw = message_from_bytes(
            base64.urlsafe_b64decode(payload["message"]["raw"]))
        self.assertEqual(raw["In-Reply-To"], "<m1@example.com>")
        self.assertEqual(raw["References"], "<m1@example.com>")

    def test_draft_without_recipient_refuses(self):
        self._serve_gmail([])
        out = gmail.save_email_draft(to="", subject="x", body="y")
        self.assertIn("need an address", str(out).lower())

    def test_draft_api_failure_is_a_failed_outcome(self):
        from core import tool_outcome as _outcome

        svc = self._serve_gmail([])
        svc._users._drafts.create_error = Exception("503 Backend Error")
        out = gmail.save_email_draft(
            to="a@example.com", subject="x", body="y")
        self.assertEqual(_outcome.outcome_kind(out), "failed")
        self.assertIn("Couldn't save that draft", str(out))

    def test_draft_scope_refusal_is_a_scope_sentence(self):
        svc = self._serve_gmail([])
        svc._users._drafts.create_error = Exception(
            "403: Request had insufficient authentication scopes.")
        out = gmail.save_email_draft(
            to="a@example.com", subject="x", body="y")
        self.assertIn("needs one more permission", str(out))
        self.assertIn("saving a draft", str(out))

    def test_draft_without_compose_scope_is_a_scope_sentence(self):
        # The real write-service path: a stored sign-in granted
        # only gmail.send gets the scope sentence for drafts —
        # gmail.send alone does not reach drafts.create (D-A42).
        # This test deliberately un-patches the write seam the
        # other draft tests use, and drives the real
        # _write_service_or_failure through the services module.
        from core import google_services_services as _svcmod

        svc = self._serve_gmail([])
        gmail._write_service_or_failure = self._orig_write
        orig_connected = _svcmod.is_connected
        orig_detailed = _svcmod._load_credentials_detailed
        orig_load = _svcmod._load_credentials
        orig_auth = _svcmod._authorized_http
        import sys
        import types

        orig_discovery = sys.modules.get("googleapiclient.discovery")
        orig_pkg = sys.modules.get("googleapiclient")
        try:
            _svcmod.is_connected = lambda: True
            _svcmod._load_credentials_detailed = lambda: (
                _Creds({GMAIL_SEND_SCOPE}), "ok", "")
            _svcmod._load_credentials = lambda: _Creds(
                {GMAIL_SEND_SCOPE})
            _svcmod._authorized_http = lambda creds: None
            fake_discovery = types.ModuleType(
                "googleapiclient.discovery")
            fake_discovery.build = lambda *a, **k: svc
            sys.modules.setdefault(
                "googleapiclient", types.ModuleType("googleapiclient"))
            sys.modules["googleapiclient.discovery"] = fake_discovery
            out = gmail.save_email_draft(
                to="a@example.com", subject="x", body="y")
        finally:
            _svcmod.is_connected = orig_connected
            _svcmod._load_credentials_detailed = orig_detailed
            _svcmod._load_credentials = orig_load
            _svcmod._authorized_http = orig_auth
            if orig_discovery is None:
                sys.modules.pop("googleapiclient.discovery", None)
            else:
                sys.modules["googleapiclient.discovery"] = orig_discovery
            if orig_pkg is None:
                sys.modules.pop("googleapiclient", None)
        self.assertIn("needs one more permission", str(out))
        self.assertIn("saving a draft", str(out))
        self.assertEqual(svc._users._drafts.created, [])


class TestRegistration(unittest.TestCase):
    def test_tools_registered_with_census_shape(self):
        from core.funnel.tools_registry import tools as _tools

        decls = {d["name"]: d for d in _tools.get_declarations()}
        triage = decls["get_email_triage"]
        self.assertEqual(
            set(triage["parameters"]["properties"]), {"limit"})
        draft = decls["save_email_draft"]
        self.assertEqual(
            set(draft["parameters"]["properties"]),
            {"to", "subject", "body", "thread_id", "in_reply_to"})
        self.assertEqual(
            draft["parameters"]["required"], ["to", "subject", "body"])

    def test_triage_is_read_and_draft_is_confirm_gated(self):
        from core.funnel.tool_classification import (
            _CONFIRM_GATE_TOOLS, _READ_ONLY_TOOLS)

        self.assertIn("get_email_triage", _READ_ONLY_TOOLS)
        self.assertNotIn("get_email_triage", _CONFIRM_GATE_TOOLS)
        self.assertIn("save_email_draft", _CONFIRM_GATE_TOOLS)
        self.assertNotIn("save_email_draft", _READ_ONLY_TOOLS)

    def test_tools_grouped_and_labelled(self):
        from core.catalogue_groups_data import GROUP_MEMBERS
        from core.tool_labels import TOOL_FRIENDLY_NAMES

        self.assertIn("get_email_triage", GROUP_MEMBERS["Your world"])
        self.assertIn("save_email_draft", GROUP_MEMBERS["Your world"])
        self.assertIn("get_email_triage", TOOL_FRIENDLY_NAMES)
        self.assertIn("save_email_draft", TOOL_FRIENDLY_NAMES)

    def test_census_after_14a(self):
        # Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172
        # -> 781/2168/389/392/173 — two new tools (triage read,
        # draft effectful confirm-gated); 1 + 5 new properties.
        # Free holds at 219 (781 - 389 - 173).
        from core.funnel.tools_registry import tools as _tools
        from core.funnel.tool_classification import (
            _CONFIRM_GATE_TOOLS, _READ_ONLY_TOOLS)

        decls = _tools.get_declarations()
        self.assertEqual(len(decls), TOOL_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930
        params = sum(len(d.get("parameters", {}).get("properties", {}))
                     for d in decls)
        self.assertEqual(params, PARAM_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 2348 -> 2351 — 3 new props (provider on get_spend_meter, test_provider_key, delete_api_key); Wave 2 wiring fix (2026-12-06): 2337 -> 2348 — stop_goal (1 prop; re-bases the stale 2337 pin, live was 2347 at the 421f0a9 merge); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 2351 -> 2461
        read = [d for d in decls
                if d["name"] in _READ_ONLY_TOOLS]
        self.assertEqual(len(read), READ_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 413 -> 416 — get_spend_meter + test_provider_key + compare_providers (3 new reads); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 416 -> 437; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        effectful = [d for d in decls
                     if d["name"] not in _READ_ONLY_TOOLS]
        self.assertEqual(len(effectful), EFFECTFUL_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 450 -> 452 — delete_api_key + disconnect_google (2 new effectful); Wave 2 wiring fix (2026-12-06): 449 -> 450 — stop_goal; Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 452 -> 493; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        self.assertEqual(len(_CONFIRM_GATE_TOOLS), CONFIRM_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 228 -> 230 — delete_api_key (T3) + disconnect_google (T3); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 230 -> 261


if __name__ == "__main__":
    unittest.main()
