import os
import re
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import pytest

from core import disk_index, document_memory
from core.memory.knowledge import EMBEDDING_DIMS, KnowledgeStore
from core.memory.memory import MemoryStore
from core.skills_notes import _search_notes
from core.skills_plus_apps_files import find_files
from core.skills_system2_processes import search_file_contents

DOCS = {
    "invoice_march.txt": "Invoice March 2026. Total due 4500 rupees for website design work. Payment within thirty days.",
    "invoice_april.txt": "Invoice April 2026. Total due 6200 rupees for logo design. Payment within fifteen days.",
    "rent_agreement.txt": "Rent agreement for the flat in Pune. Monthly rent 18000 rupees, deposit 54000, notice period two months.",
    "passport_notes.txt": "Passport renewal appointment on 12 May. Carry old passport, address proof and photographs.",
    "gym_plan.txt": "Gym plan: Monday chest and triceps, Wednesday back and biceps, Friday legs. Protein target 140 grams daily.",
    "recipes.txt": "Paneer butter masala recipe. Tomatoes, cream, garam masala, kasuri methi. Serve with naan.",
    "travel_kyoto.txt": "Kyoto trip itinerary. Fushimi Inari shrine at dawn, Arashiyama bamboo grove, train from Osaka.",
    "budget_2026.txt": "Annual budget 2026. Rent, groceries, travel fund, emergency fund six months of expenses.",
    "meeting_notes.txt": "Meeting notes with Priya about the invoice dispute. She agreed the March total was wrong and will reissue.",
    "car_service.txt": "Car service record. Oil change, brake pads replaced, next service at 60000 kilometres.",
    "school_fees.txt": "School fees receipt for Aarav. Term two fees paid, bus charges included.",
    "wifi_setup.txt": "Router setup guide. Admin page at 192.168.1.1, firmware update steps, guest network for visitors.",
    "yoga.txt": "Morning yoga routine. Sun salutations, breathing exercises, ten minutes meditation.",
    "tax_return.txt": "Income tax return summary. Salary income, house rent allowance, deductions under section 80C.",
    "book_list.txt": "Reading list: The Design of Everyday Things, Thinking Fast and Slow, a novel about Kyoto.",
    "dentist.txt": "Dentist appointment reminder. Cleaning and checkup, carry insurance card.",
    "project_plan.txt": "Project plan for the voice assistant launch. Beta users, installer testing, feedback loop.",
    "garden.txt": "Garden notes. Tomato seedlings need sunlight, water the herbs every morning, compost bin by the fence.",
    "insurance.txt": "Health insurance policy details. Cashless hospitals list, claim process, renewal in November.",
    "wedding.txt": "Wedding venue shortlist. Garden venue in Pune, catering for 300 guests, December dates.",
    "laptop.txt": "Laptop comparison. Battery life, weight, screen brightness, warranty terms for three models.",
    "invoice_template.txt": "Invoice template with fields for client name, amount, tax and due date. Reuse for every bill.",
    "running.txt": "Running log. Five kilometre runs on Tuesday and Sunday, pace improving, new shoes in June.",
    "visa.txt": "Japan visa application checklist. Passport, itinerary, bank statements, employment letter.",
}

QUERIES = [
    ("invoice total march", {"invoice_march.txt", "meeting_notes.txt"}),
    ("the invoice from march", {"invoice_march.txt", "meeting_notes.txt"}),
    ("invoices", {"invoice_march.txt", "invoice_april.txt",
                  "invoice_template.txt", "meeting_notes.txt"}),
    ("rent deposit pune", {"rent_agreement.txt", "budget_2026.txt"}),
    ("passport renewal appointment", {"passport_notes.txt", "visa.txt"}),
    ("kyoto trip", {"travel_kyoto.txt", "book_list.txt"}),
    ("what is my gym protein target", {"gym_plan.txt"}),
    ("paneer recipe", {"recipes.txt"}),
    ("car brake service", {"car_service.txt"}),
    ("tax deductions salary", {"tax_return.txt"}),
    ("health insurance claim", {"insurance.txt", "dentist.txt"}),
    ("running pace shoes", {"running.txt", "gym_plan.txt"}),
    ("invoice_march", {"invoice_march.txt"}),
    ("budget emergency fund", {"budget_2026.txt"}),
    ("wedding venue guests", {"wedding.txt"}),
    ("laptop battery warranty", {"laptop.txt"}),
]

SECRET = "zebraunicorn"


class _NoEmbed:
    def embed(self, texts):
        raise RuntimeError("no model")


class _AxisEmbed:
    def embed(self, texts):
        return [[1.0] + [0.0] * (EMBEDDING_DIMS - 1) for _ in texts]


def _metrics(ranked_lists):
    recall = precision = mrr = 0.0
    for ranked, relevant in ranked_lists:
        hits = len(set(ranked[:5]) & relevant)
        recall += hits / len(relevant)
        precision += hits / 5
        for index, name in enumerate(ranked, 1):
            if name in relevant:
                mrr += 1 / index
                break
    count = len(ranked_lists)
    return recall / count, precision / count, mrr / count


@pytest.fixture()
def indexed(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    for name, text in DOCS.items():
        (docs / name).write_text(text + "\n", encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    disk_index.set_data_dir(str(data))
    knowledge_db = str(tmp_path / "knowledge.db")
    with mock.patch(
            "core.funnel.toolbox_embeddings"
            ".request_embedding_model_download",
            return_value={"started": False}), mock.patch(
            "core.funnel.toolbox_embeddings.embedding_model_ready",
            return_value=False):
        disk_index.index_files(folders=str(docs),
                               knowledge_db_path=knowledge_db)
    yield docs, data, knowledge_db
    disk_index.set_data_dir(None)


def _disk_ranked(query):
    out = disk_index.search_indexed_files(query, limit=10)
    names = []
    for line in out.splitlines():
        match = re.match(r"\d+\. (.+?) — ", line)
        if match:
            names.append(os.path.basename(match.group(1)))
    return names


def test_judged_disk_and_document_search_quality(indexed):
    _docs, _data, knowledge_db = indexed
    disk_lists = [(_disk_ranked(query), relevant)
                  for query, relevant in QUERIES]
    recall, precision, mrr = _metrics(disk_lists)
    assert recall >= 0.9, disk_lists
    assert precision >= 0.28, disk_lists
    assert mrr >= 0.95, disk_lists
    doc_lists = []
    for query, relevant in QUERIES:
        result = document_memory.search_documents(
            query, limit=10, db_path=knowledge_db,
            embedder=_NoEmbed())
        ranked = []
        for item in result["results"]:
            name = os.path.basename(item.get("source", ""))
            if name not in ranked:
                ranked.append(name)
        doc_lists.append((ranked, relevant))
    recall, precision, mrr = _metrics(doc_lists)
    assert recall >= 0.9, doc_lists
    assert precision >= 0.28, doc_lists
    assert mrr >= 0.95, doc_lists


def test_judged_live_search_quality(indexed):
    docs, _data, _knowledge_db = indexed
    lists = []
    for query, relevant in QUERIES:
        out = search_file_contents(query, folder=str(docs))
        ranked = []
        for line in out.splitlines():
            match = re.match(r"• ([^:]+):\d+ — ", line)
            if match and match.group(1) not in ranked:
                ranked.append(match.group(1))
        lists.append((ranked, relevant))
    recall, _precision, mrr = _metrics(lists)
    assert recall >= 0.85, lists
    assert mrr >= 0.9, lists


def test_notes_search_ranking_context_and_tokens():
    notes = [
        {"title": "Invoice dispute",
         "text": "Priya will reissue the March invoice.",
         "added": "2026-03-01", "context": "Chrome"},
        {"title": "Groceries",
         "text": "Milk, paneer, category snacks.",
         "added": "2026-03-05", "context": ""},
        {"title": "Cat vet", "text": "Take the cat to the vet.",
         "added": "2026-03-03", "context": ""},
        {"title": "Invoice template idea",
         "text": "Reuse the invoice template for bills.",
         "added": "2026-03-04", "context": ""},
    ]
    assert [n["title"] for n in _search_notes(notes, "cat")] == [
        "Cat vet"]
    assert [n["title"] for n in _search_notes(notes, "chrome")] == [
        "Invoice dispute"]
    assert {n["title"] for n in _search_notes(notes, "invoices")} == {
        "Invoice dispute", "Invoice template idea"}
    ranked = _search_notes(notes, "invoice")
    assert ranked[0]["title"] in (
        "Invoice dispute", "Invoice template idea")


def test_fact_search_terms_wildcards_and_ranking(tmp_path):
    store = MemoryStore(db_path=str(tmp_path / "mem.db"))
    store.save_fact("preference", "coffee",
                    "likes filter coffee in the morning")
    store.save_fact("general", "morning_note",
                    "coffee is mentioned here too")
    store.save_fact("personal", "city", "lives in Pune")
    assert [r["key"] for r in store.search_facts(
        "morning coffee")][0] == "coffee"
    assert store.search_facts("%") == []
    assert store.search_facts("_") == []
    assert [r["key"] for r in store.search_facts("coffee")] == [
        "coffee", "morning_note"]


def test_find_files_ranking_and_protected_skip(tmp_path):
    (tmp_path / "report.txt").write_text("x")
    (tmp_path / "report_final.txt").write_text("x")
    (tmp_path / "my_report_notes.txt").write_text("x")
    (tmp_path / "credentials.json").write_text(SECRET)
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    (ssh / "id_rsa").write_text(SECRET)
    out = find_files("report", root=str(tmp_path))
    lines = [line for line in out.splitlines()
             if line.startswith("• ")]
    assert "report.txt" in lines[0]
    assert "report_final.txt" in lines[1]
    assert SECRET not in out
    for pattern in ("credentials", "id_rsa", "gemini_token"):
        found = find_files(pattern, root=str(tmp_path))
        assert "credentials.json" not in found
        bullets = [line for line in found.splitlines()
                   if line.startswith("• ")]
        assert bullets == []


def _plant_protected_tree(docs):
    (docs / "credentials.json").write_text(
        '{"key": "%s"}' % SECRET)
    (docs / "gemini_token.json").write_text(
        '{"token": "%s"}' % SECRET)
    (docs / "google_token.json").write_text(
        '{"token": "%s"}' % SECRET)
    (docs / ".env").write_text("API_KEY=%s" % SECRET)
    ssh = docs / ".ssh"
    ssh.mkdir(exist_ok=True)
    (ssh / "notes.txt").write_text("ssh note %s" % SECRET)
    backup = docs / "credentials_backup"
    backup.mkdir(exist_ok=True)
    (backup / "notes.txt").write_text("backup %s" % SECRET)
    (docs / "public.txt").write_text("public invoice note")


def test_protected_content_never_surfaces(indexed):
    docs, _data, knowledge_db = indexed
    _plant_protected_tree(docs)
    with mock.patch(
            "core.funnel.toolbox_embeddings"
            ".request_embedding_model_download",
            return_value={"started": False}), mock.patch(
            "core.funnel.toolbox_embeddings.embedding_model_ready",
            return_value=False):
        disk_index.index_files(folders=str(docs),
                               knowledge_db_path=knowledge_db)
    surfaces = [
        disk_index.search_indexed_files(SECRET),
        disk_index.search_indexed_files("credentials"),
        disk_index.disk_index_status(),
        search_file_contents(SECRET, folder=str(docs)),
        find_files("credentials", root=str(docs)),
        find_files("gemini_token", root=str(docs)),
        str(document_memory.search_documents(
            SECRET, db_path=knowledge_db, embedder=_NoEmbed())),
        str(document_memory.list_documents(db_path=knowledge_db)),
        str(document_memory.document_memory_status(
            db_path=knowledge_db)),
    ]
    passages = document_memory.get_document_passages(
        str(docs / "credentials.json"), db_path=knowledge_db)
    assert passages["passages"] == []
    assert passages["count"] == 0
    store = KnowledgeStore(db_path=knowledge_db)
    surfaces.append(str(store.search(SECRET, embedder=_NoEmbed())))
    surfaces.append(str(store.semantic_search(
        SECRET, embedder=_AxisEmbed())))
    today = date.today()
    surfaces.append(str(disk_index.search_files_by_mtime(
        today - timedelta(days=1), today + timedelta(days=1),
        query=SECRET)))
    for surface in surfaces:
        cleaned = surface.replace("'%s'" % SECRET, "''").replace(
            '"%s"' % SECRET, '""').replace(
            "'credentials'", "''").replace(
            "'gemini_token'", "''").replace(
            "'*gemini_token*'", "''").replace(
            "'*credentials*'", "''")
        assert SECRET not in cleaned, surface
        assert "credentials.json" not in cleaned, surface
        assert "gemini_token" not in cleaned, surface
    status = document_memory.document_memory_status(
        db_path=knowledge_db)
    assert status["files"] == len(DOCS) + 1


def test_protected_query_is_not_an_oracle(indexed):
    docs, _data, knowledge_db = indexed
    _plant_protected_tree(docs)
    with mock.patch(
            "core.funnel.toolbox_embeddings"
            ".request_embedding_model_download",
            return_value={"started": False}), mock.patch(
            "core.funnel.toolbox_embeddings.embedding_model_ready",
            return_value=False):
        disk_index.index_files(folders=str(docs),
                               knowledge_db_path=knowledge_db)
    secret_answer = disk_index.search_indexed_files(SECRET)
    absent_answer = disk_index.search_indexed_files("absentwordzz")
    assert "protected hit" not in secret_answer
    normalise = lambda text: re.sub(
        r"'[^']*'", "'QUERY'", text)
    assert normalise(secret_answer) == normalise(absent_answer)


def test_legacy_protected_rows_filtered_everywhere(indexed):
    docs, data, knowledge_db = indexed
    protected = docs / "credentials.json"
    protected.write_text(SECRET)
    conn = sqlite3.connect(str(data / "disk_index.sqlite3"))
    cursor = conn.execute(
        "INSERT INTO files (path, name, content, mtime, size, "
        "indexed_at) VALUES (?, ?, ?, ?, ?, ?)",
        (str(protected), "credentials.json",
         (SECRET + " ") * 20, time.time(), 100, time.time()))
    conn.execute(
        "INSERT INTO files_fts (rowid, name, content) "
        "VALUES (?, ?, ?)",
        (cursor.lastrowid, "credentials.json", (SECRET + " ") * 20))
    photo = docs / "credentials_backup" / "photo.jpg"
    photo.parent.mkdir(exist_ok=True)
    photo.write_bytes(b"\xff\xd8\xff")
    conn.execute(
        "INSERT INTO photos (path, name, taken_at, taken_source, "
        "mtime, size, caption_status, indexed_at) "
        "VALUES (?, ?, ?, 'exif', ?, ?, 'done', ?)",
        (str(photo), "photo.jpg", time.time(), time.time(), 3,
         time.time()))
    conn.execute(
        "INSERT INTO photo_captions (photo_path, caption, "
        "content_hash, created_at) VALUES (?, ?, '', ?)",
        (str(photo), "a %s picture" % SECRET, time.time()))
    conn.commit()
    conn.close()
    store = KnowledgeStore(db_path=knowledge_db)
    rowid = store.add_document(
        "disk:legacy:0", "credentials.json", SECRET * 5,
        source=str(protected), licence="local")
    store.embed_missing(embedder=_AxisEmbed(), limit=200)
    answer = disk_index.search_indexed_files(SECRET)
    assert SECRET not in answer.replace("'%s'" % SECRET, "''")
    assert store.get_document(rowid) is None
    assert SECRET not in str(store.search(
        SECRET, embedder=_NoEmbed()))
    assert SECRET not in str(store.semantic_search(
        SECRET, embedder=_AxisEmbed()))
    assert SECRET not in str(document_memory.search_documents(
        SECRET, db_path=knowledge_db, embedder=_AxisEmbed()))
    for result in (
            disk_index.search_photos_by_name("photo"),
            disk_index.search_photos_by_caption(SECRET),
            disk_index.search_photos_by_date(
                _dt(-1), _dt(1))):
        cleaned = str(result).replace("'%s'" % SECRET, "''")
        assert SECRET not in cleaned
        assert str(photo) not in cleaned
    assert disk_index.store_photo_caption(
        str(photo), "new caption") is False
    assert SECRET not in disk_index.photo_index_status()
    assert "1 photo" not in disk_index.photo_index_status()


def _dt(days):
    from datetime import datetime, timedelta as _td

    return datetime.now() + _td(days=days)


def test_stale_deleted_and_changed_files(indexed):
    docs, _data, knowledge_db = indexed
    target = docs / "invoice_march.txt"
    target.unlink()
    out = disk_index.search_indexed_files("invoice total march")
    assert "invoice_march.txt" not in out
    assert "no longer exist" in out
    result = document_memory.search_documents(
        "invoice total march", db_path=knowledge_db,
        embedder=_NoEmbed())
    assert result["stale_dropped"] >= 1
    assert all("invoice_march" not in item["source"]
               for item in result["results"])
    changed = docs / "recipes.txt"
    changed.write_text("Completely different soup text now.")
    out = disk_index.search_indexed_files("paneer recipe")
    assert "changed on disk since indexing" in out
    with mock.patch(
            "core.funnel.toolbox_embeddings"
            ".request_embedding_model_download",
            return_value={"started": False}), mock.patch(
            "core.funnel.toolbox_embeddings.embedding_model_ready",
            return_value=False):
        disk_index.index_files(folders=str(docs),
                               knowledge_db_path=knowledge_db)
    out = disk_index.search_indexed_files("paneer recipe")
    assert "paneer" not in out.lower().split("recipes.txt")[-1]
    assert "match only some of the words" in out
    out = disk_index.search_indexed_files("soup")
    assert "recipes.txt" in out


def test_photo_search_terms_ranking_and_stale(indexed, tmp_path):
    docs, data, _knowledge_db = indexed
    birthday = docs / "birthday_party.jpg"
    birthday.write_bytes(b"\xff\xd8\xff")
    folder = docs / "birthday"
    folder.mkdir()
    other = folder / "img_001.jpg"
    other.write_bytes(b"\xff\xd8\xff")
    conn = sqlite3.connect(str(data / "disk_index.sqlite3"))
    for path in (birthday, other):
        conn.execute(
            "INSERT INTO photos (path, name, taken_at, "
            "taken_source, mtime, size, caption_status, "
            "indexed_at) VALUES (?, ?, ?, 'exif', ?, ?, 'none', ?)",
            (str(path), path.name, time.time(), path.stat().st_mtime, 3,
             time.time()))
    conn.commit()
    conn.close()
    result = disk_index.search_photos_by_name("birthday party")
    assert [r["name"] for r in result["results"]] == [
        "birthday_party.jpg"]
    result = disk_index.search_photos_by_name("birthday")
    assert result["results"][0]["name"] == "birthday_party.jpg"
    assert disk_index.search_photos_by_name("%")["results"] == []
    birthday.unlink()
    result = disk_index.search_photos_by_name("birthday")
    assert all(r["name"] != "birthday_party.jpg"
               for r in result["results"])
    assert result["stale_dropped"] >= 1


def test_credential_fact_hidden_but_forgettable(tmp_path):
    store = MemoryStore(db_path=str(tmp_path / "mem.db"))
    conn = sqlite3.connect(str(tmp_path / "mem.db"))
    conn.execute(
        "INSERT INTO facts (category, key, value, source, "
        "updated_at) VALUES ('personal', 'wifi_password', ?, "
        "'user', CURRENT_TIMESTAMP)", (SECRET,))
    conn.commit()
    conn.close()
    store.save_fact("preference", "coffee", "likes coffee")
    assert store.search_facts("wifi") == []
    assert store.search_facts(SECRET) == []
    prompt = store.get_memory_context_prompt(
        utterance="what is the wifi password")
    assert SECRET not in prompt
    assert "credential-like" in prompt
    with mock.patch("core.wave4f_voice_tools._memory_store",
                    return_value=store):
        from core.wave4f_voice_tools import forget_fact

        answer = forget_fact("wifi password")
    assert SECRET not in answer
    assert store.search_facts("coffee")
    conn = sqlite3.connect(str(tmp_path / "mem.db"))
    remaining = conn.execute(
        "SELECT COUNT(*) FROM facts WHERE key = 'wifi_password'"
    ).fetchone()[0]
    conn.close()
    assert remaining == 0


def test_old_knowledge_fts_migrates_to_title_search(tmp_path):
    db_path = str(tmp_path / "old.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE documents (id INTEGER PRIMARY KEY "
        "AUTOINCREMENT, doc_id TEXT NOT NULL, "
        "title TEXT NOT NULL DEFAULT '', passage TEXT NOT NULL, "
        "source TEXT NOT NULL DEFAULT '', "
        "licence TEXT NOT NULL DEFAULT '', "
        "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
    conn.execute(
        "CREATE VIRTUAL TABLE documents_fts USING fts5("
        "passage, content='documents', content_rowid='id')")
    cursor = conn.execute(
        "INSERT INTO documents (doc_id, title, passage, source, "
        "licence) VALUES ('disk:x:0', 'quarterly_report.txt', "
        "'numbers and totals', ?, 'local')",
        (str(tmp_path / "quarterly_report.txt"),))
    (tmp_path / "quarterly_report.txt").write_text("numbers")
    conn.execute(
        "INSERT INTO documents_fts (rowid, passage) VALUES (?, ?)",
        (cursor.lastrowid, "numbers and totals"))
    conn.commit()
    conn.close()
    store = KnowledgeStore(db_path=db_path)
    result = store.search_documents(
        "quarterly report", embedder=_NoEmbed())
    assert result["results"]
    assert result["results"][0]["title"] == "quarterly_report.txt"


def test_resilience_pack_term_search(tmp_path):
    from core.resilience.resilience_offline import KnowledgePack

    pack = KnowledgePack(str(tmp_path / "pack.db"))
    pack.add_doc("a", "Invoice help",
                 "How to dispute an invoice total with a client.")
    pack.add_doc("b", "Garden", "Tomatoes and herbs.")
    assert [r["doc_id"] for r in pack.search(
        "the invoice dispute")] == ["a"]
    assert pack.search("invoices")[0]["doc_id"] == "a"
