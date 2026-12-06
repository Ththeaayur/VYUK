"""Phase 19 item 11 — file sending flow: context, upload, inbox."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import file_qa  # noqa: E402
from core.companion import _parse_multipart_file  # noqa: E402


def test_set_current_files_accepts_text_refuses_executable(tmp_path):
    report = tmp_path / "report.md"
    report.write_text("# Report\n", encoding="utf-8")
    exe = tmp_path / "setup.exe"
    exe.write_bytes(b"MZ")
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"\xff\xd8\xff\xe0")
    file_qa.clear_current_files()
    out = file_qa.set_current_files(
        [str(report), str(exe), str(tmp_path / "missing.txt")])
    assert len(out["accepted"]) == 1
    assert out["accepted"][0]["name"] == "report.md"
    assert not out["accepted"][0]["image_held"]
    refused = {r["path"]: r["reason"] for r in out["refused"]}
    assert "never run" in refused[str(exe)]
    assert "does not exist" in refused[str(tmp_path / "missing.txt")]
    assert file_qa.describe_current_files().startswith("Got report.md")
    file_qa.clear_current_files()
    assert file_qa.current_files() == []


def test_dropped_image_gets_held_refusal_not_a_read(tmp_path):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"\xff\xd8\xff\xe0")
    file_qa.clear_current_files()
    out = file_qa.set_current_files([str(photo)])
    assert out["accepted"][0]["image_held"] is True
    spoken = file_qa.describe_current_files()
    assert "can't read images yet" in spoken
    assert "photo.jpg" in spoken
    file_qa.clear_current_files()


def test_send_to_inbox_round_trip(monkeypatch, tmp_path):
    monkeypatch.setattr(file_qa, "_data_dir", lambda: str(tmp_path))
    assert file_qa.collect_send_to_inbox() == []
    delivered = file_qa.deliver_to_running_instance(
        [str(tmp_path / "a.txt"), str(tmp_path / "b.txt")])
    assert delivered["delivered"] is True
    assert (tmp_path / "send_to_inbox.json").exists()
    # The running instance collects exactly once.
    assert file_qa.collect_send_to_inbox() == [
        str(tmp_path / "a.txt"), str(tmp_path / "b.txt")]
    assert file_qa.collect_send_to_inbox() == []


def test_multipart_parse_extracts_the_file_part():
    boundary = "----WebKitFormBoundary7MA4YWxkTrZu0gW"
    body = (
        ("------WebKitFormBoundary7MA4YWxkTrZu0gW\r\n"
         'Content-Disposition: form-data; name="file"; '
         'filename="notes.txt"\r\n'
         "Content-Type: text/plain\r\n\r\n"
         "hello world\r\n"
         "------WebKitFormBoundary7MA4YWxkTrZu0gW--\r\n").encode()
    )
    filename, data = _parse_multipart_file(body, boundary)
    assert filename == "notes.txt"
    assert data == b"hello world"
    # No file part -> (None, None), never a crash.
    assert _parse_multipart_file(b"nothing here", boundary) == (None, None)


def test_multipart_parse_hostile_filename_is_just_a_name():
    # A filename carrying a path is reduced to its basename by the
    # handler (Path(name).name) — the parser hands it over raw.
    boundary = "B"
    body = (b"--B\r\n"
            b'Content-Disposition: form-data; name="file"; '
            b'filename="../../etc/passwd"\r\n\r\n'
            b"data\r\n--B--\r\n")
    filename, data = _parse_multipart_file(body, boundary)
    assert filename == "../../etc/passwd"
    assert Path(filename).name == "passwd"
