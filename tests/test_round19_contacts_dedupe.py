"""Round 19 CJ: contacts dedupe/merge shapes.

Duplicate detection across name spellings and number formats,
merge conflict disclosure, vCard import/export malformed
shapes, phone/email normalisation. No CSV contact import and
no merge tool exist in the product; the merge surface is the
GUI rename-into-existing flow, proved at the store seam here.
"""

import json
import os
import pathlib
import sys
import tempfile
import unicodedata
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import phone_link
from core import skills_admin_helpers as helpers
from core import skills_admin_schedules as schedules
from core import social_send
from core import social_vcard
from core.creative_dev_social_t2 import export_vcards, import_vcards
from core.memory.memory import MemoryStore
from core.skills_web_watch import _email_for_person


class StoreBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cj_contacts_")
        self.addCleanup(self._tmp.cleanup)
        self.store = MemoryStore(
            os.path.join(self._tmp.name, "assistant.db"))
        self._old_store = helpers._store
        self._old_schedules_store = schedules._store
        helpers._store = lambda: self.store
        schedules._store = lambda: self.store
        self.addCleanup(self._restore)

    def _restore(self):
        helpers._store = self._old_store
        schedules._store = self._old_schedules_store

    def save(self, person, detail):
        return schedules.contact_card("save", person, detail)


class IdentityTests(StoreBase):
    def test_unicode_forms_are_one_person(self):
        composed = unicodedata.normalize("NFC", "José")
        decomposed = unicodedata.normalize("NFD", "José")
        self.save(composed, "phone: +34 600 000 001")
        result = self.save(decomposed, "email: jose@x.com")
        self.assertIn("matched the existing contact", result)
        people = schedules.list_contacts()
        self.assertEqual(len(people), 1)
        self.assertEqual(len(people[0]["details"]), 2)
        shown = schedules.contact_card("show", decomposed)
        self.assertIn("phone:", shown)
        self.assertIn("email:", shown)

    def test_case_variant_save_discloses_match(self):
        self.save("Mum", "phone: +91 98110 12345")
        result = self.save("MUM", "email: mum@x.com")
        self.assertIn("matched the existing contact 'Mum'", result)
        self.assertEqual(len(schedules.list_contacts()), 1)

    def test_same_identity_resave_keeps_every_detail(self):
        self.save("Mum", "phone: +91 98110 12345")
        self.save("Mum", "email: mum@x.com")
        for detail in ("phone: +91 98110 12345",
                       "email: mum@x.com"):
            self.save("mum", detail)
        people = schedules.list_contacts()
        self.assertEqual(len(people), 1)
        self.assertEqual(len(people[0]["details"]), 2)

    def test_delete_still_finds_ascii_rows(self):
        self.save("Mum", "phone: +91 98110 12345")
        result = schedules.delete_contact_detail(
            "mum", "phone: +91 98110 12345")
        self.assertIn("Deleted", str(result))
        self.assertEqual(schedules.list_contacts(), [])


class PhoneDedupeTests(StoreBase):
    def test_same_number_other_format_not_duplicated(self):
        self.save("Priya", "phone: +91 98110 12345")
        for variant in ("phone: 09811012345",
                        "mobile: +919811012345",
                        "whatsapp: 0091 98110 12345"):
            result = self.save("Priya", variant)
            self.assertIn("Already saved", result)
            self.assertIn("no duplicate", result)
        people = schedules.list_contacts()
        self.assertEqual(people[0]["details"],
                         ["phone: +91 98110 12345"])

    def test_different_number_still_saved(self):
        self.save("Priya", "phone: +91 98110 12345")
        result = self.save("Priya", "phone: +91 98110 99999")
        self.assertIn("Saved", result)
        self.assertEqual(len(schedules.list_contacts()[0]["details"]), 2)

    def test_same_email_other_label_not_duplicated(self):
        self.save("Priya", "email: Priya@X.com")
        result = self.save("Priya", "mail: priya@x.com")
        self.assertIn("Already saved", result)
        self.assertEqual(len(schedules.list_contacts()[0]["details"]), 1)

    def test_resolve_same_number_formats(self):
        cards = [("Mum", "phone: +91 98110 12345"),
                 ("Mum", "phone: 09811012345"),
                 ("Mum", "mobile: 0091 9811012345")]
        name, number = social_send.resolve_recipient(
            "mum", lambda: cards)
        self.assertEqual((name, number), ("Mum", "919811012345"))

    def test_resolve_two_real_numbers_still_refuses(self):
        cards = [("Mum", "phone: +91 98110 12345"),
                 ("Mum", "phone: +91 98110 99999")]
        name, reason = social_send.resolve_recipient(
            "Mum", lambda: cards)
        self.assertIsNone(name)
        self.assertIn("more than one", reason)

    def test_label_shapes(self):
        for detail in ("Phone : +91 9811012345",
                       "mobile: +91 9811012345",
                       "whatsapp: +91 9811012345",
                       "phone: +91 9811012345 (home)"):
            self.assertEqual(helpers.phone_from_detail(detail),
                             "919811012345", detail)
        self.assertIsNone(
            helpers.phone_from_detail("note: call after 2026-12-17"))
        self.assertIsNone(
            helpers.phone_from_detail("address: 110001 Delhi"))

    def test_normalize_international_prefix(self):
        self.assertEqual(social_send.normalize_number(
            "0044 20 7946 0958"), "442079460958")
        self.assertEqual(social_send.normalize_number(
            "(020) 7946 0958"), "02079460958")

    def test_phone_link_same_shapes(self):
        cards = [("Mum", "mobile: 09811012345"),
                 ("MUM", "phone: +91 98110 12345")]
        self.assertEqual(
            phone_link.resolve_phone_link_target(
                "mum", lambda: cards),
            ("Mum", "919811012345", None))
        self.assertEqual(
            phone_link._name_for_number(
                "+919811012345", lambda: cards), "Mum")
        shared = cards + [("Dad", "phone: +91 98110 12345")]
        self.assertIsNone(
            phone_link._name_for_number(
                "+919811012345", lambda: shared))


class EmailTests(unittest.TestCase):
    def test_label_space_and_case(self):
        loader = lambda: [("Priya", "Email : priya@x.com")]
        self.assertEqual(_email_for_person("priya", loader),
                         "priya@x.com")

    def test_garbage_address_is_not_an_email(self):
        loader = lambda: [("Priya", "email: not an address")]
        self.assertIsNone(_email_for_person("Priya", loader))

    def test_two_addresses_refuse_not_first_wins(self):
        loader = lambda: [("Priya", "email: old@x.com"),
                          ("Priya", "email: new@x.com")]
        self.assertIsNone(_email_for_person("Priya", loader))

    def test_same_address_twice_resolves(self):
        loader = lambda: [("Priya", "email: Priya@X.com"),
                          ("Priya", "mail: priya@x.com")]
        self.assertEqual(_email_for_person("Priya", loader),
                         "Priya@X.com")


class VCardImportTests(unittest.TestCase):
    def test_quoted_printable_decoded(self):
        text = ("BEGIN:VCARD\r\nVERSION:2.1\r\n"
                "FN;ENCODING=QUOTED-PRINTABLE;CHARSET=UTF-8:"
                "J=C3=A9an Dupont\r\n"
                "NOTE;ENCODING=QUOTED-PRINTABLE:line one=\r\n"
                "continued here\r\n"
                "TEL;HOME:+33 1 42 00 00 00\r\nEND:VCARD\r\n")
        person = import_vcards(text)["people"][0]
        self.assertEqual(person["name"], "Jéan Dupont")
        self.assertIn("line onecontinued here", person["note"])

    def test_apple_group_prefix_and_carried_fields(self):
        text = ("BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Priya Sharma\r\n"
                "item1.TEL;type=pref:+91 9811012345\r\n"
                "item1.X-ABLabel:mobile\r\n"
                "BDAY:1990-05-04\r\n"
                "ADR:;;1 Main St;Delhi;;110001;India\r\n"
                "URL:https://example.com\r\n"
                "NICKNAME:Pree\r\nEND:VCARD\r\n")
        person = import_vcards(text)["people"][0]
        self.assertEqual(person["phones"], ["+91 9811012345"])
        self.assertEqual(person["birthday"], "1990-05-04")
        self.assertEqual(person["address"],
                         "1 Main St, Delhi, 110001, India")
        self.assertEqual(person["url"], "https://example.com")
        self.assertEqual(person["nickname"], "Pree")
        self.assertEqual(person["not_carried"], ["X-ABLABEL"])

    def test_tel_uri_unwrapped(self):
        text = ("BEGIN:VCARD\r\nVERSION:4.0\r\nFN:A B\r\n"
                "TEL;VALUE=uri:tel:+91-98110-12345\r\nEND:VCARD\r\n")
        person = import_vcards(text)["people"][0]
        self.assertEqual(person["phones"], ["+91-98110-12345"])

    def test_one_bad_card_skipped_batch_imports(self):
        text = ("BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Good One\r\n"
                "TEL:+91 9811012345\r\nEND:VCARD\r\n"
                "BEGIN:VCARD\r\nVERSION:3.0\r\n"
                "TEL:+91 9000000000\r\nEND:VCARD\r\n"
                "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Good Two\r\n"
                "END:VCARD\r\n")
        result = import_vcards(text)
        self.assertEqual([p["name"] for p in result["people"]],
                         ["Good One", "Good Two"])
        self.assertEqual(result["skipped"][0]["card"], 2)

    def test_all_bad_and_empty_still_refuse(self):
        with self.assertRaises(ValueError):
            import_vcards("BEGIN:VCARD\r\nVERSION:3.0\r\n"
                          "TEL:123\r\nEND:VCARD\r\n")
        with self.assertRaises(ValueError):
            import_vcards("")

    def test_duplicate_cards_named_not_merged(self):
        text = ("BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Priya\r\n"
                "TEL:+91 9811012345\r\nEND:VCARD\r\n"
                "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:priya\r\n"
                "TEL:09811012345\r\nEMAIL:Priya@X.com\r\n"
                "END:VCARD\r\n")
        result = import_vcards(text)
        self.assertEqual(len(result["people"]), 2)
        self.assertEqual(result["duplicates"], ["Priya"])

    def test_within_card_duplicates_collapsed(self):
        text = ("BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Priya\r\n"
                "TEL:+91 9811012345\r\nTEL:09811012345\r\n"
                "EMAIL:Priya@X.com\r\nEMAIL:priya@x.com\r\n"
                "END:VCARD\r\n")
        person = import_vcards(text)["people"][0]
        self.assertEqual(person["phones"], ["+91 9811012345"])
        self.assertEqual(person["emails"], ["Priya@X.com"])

    def test_oversize_refused(self):
        with self.assertRaises(ValueError):
            social_vcard.parse_vcards("x" * 10_000_001)


class VCardExportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cj_vcf_")
        self.addCleanup(self._tmp.cleanup)
        self.out = os.path.join(self._tmp.name, "out.vcf")

    def test_phones_string_is_one_number_not_characters(self):
        result = export_vcards(json.dumps(
            [{"name": "Priya", "phones": "+919811012345"}]),
            self.out)
        self.assertEqual(result["people"][0]["phones"],
                         ["+919811012345"])
        with open(self.out, encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("TEL:"), 1)

    def test_non_string_entries_refused(self):
        with self.assertRaises(ValueError):
            export_vcards(json.dumps(
                [{"name": "P", "phones": [9811012345]}]), self.out)
        with self.assertRaises(ValueError):
            export_vcards(json.dumps(
                [{"name": "P", "phones": 9811012345}]), self.out)

    def test_exact_duplicates_skipped_and_named(self):
        result = export_vcards(json.dumps([
            {"name": "Priya", "phones": ["+91 9811012345"]},
            {"name": "priya", "phones": ["+919811012345"]},
            {"name": "Priya", "phones": ["+91 9811099999"]}]),
            self.out)
        self.assertEqual(result["cards"], 2)
        self.assertEqual(result["duplicates_skipped"], 1)

    def test_structured_name_components_not_escaped(self):
        export_vcards(json.dumps(
            [{"name": "Ada Lovelace",
              "phones": ["+44 20 7946 0958"]}]), self.out)
        with open(self.out, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("N:Lovelace;Ada;;;", text)
        back = import_vcards(text)
        self.assertEqual(back["people"][0]["name"], "Ada Lovelace")

    def test_semicolon_in_name_round_trips(self):
        result = export_vcards(json.dumps(
            [{"name": "A;B C", "org": "X;Y"}]), self.out)
        self.assertEqual(result["people"][0]["name"], "A;B C")
        self.assertIn("X;Y", result["people"][0]["note"])


if __name__ == "__main__":
    unittest.main()
