from .plain_errors import plain_error_text

MAX_MERGE_FILES = 200
MAX_MERGE_PAGES = 10000
MAX_ATTACHMENTS = 100
MAX_ATTACHMENT_BYTES = 64 * 1024 * 1024
_METADATA_KEYS = (
    ("title", "/Title"),
    ("author", "/Author"),
    ("subject", "/Subject"),
    ("keywords", "/Keywords"),
    ("creator", "/Creator"),
)


def clean_pdf_text(value, cap=200):
    text = str(value or "")
    cleaned = "".join(ch if ch.isprintable() else " " for ch in text)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > cap:
        cleaned = cleaned[:cap - 3].rstrip() + "..."
    return cleaned


def open_pdf_reader(pypdf, target):
    try:
        reader = pypdf.PdfReader(str(target))
    except Exception as e:
        return None, "", f"'{target.name}' couldn't be read as a PDF: {plain_error_text(e)}"
    if not getattr(reader, "is_encrypted", False):
        return reader, "", ""
    try:
        opened = reader.decrypt("")
    except Exception:
        opened = 0
    try:
        opened = int(opened)
    except (TypeError, ValueError):
        opened = 0
    if opened:
        note = (
            f"'{target.name}' carries owner-password/permissions "
            "encryption but opens without a user password; it was "
            "read that way, and any output is not encrypted and "
            "does not carry the restrictions.")
        return reader, note, ""
    return None, "", "encrypted"


def close_reader(reader):
    try:
        reader.stream.close()
    except Exception:
        pass


def reader_metadata(reader):
    try:
        metadata = reader.metadata
    except Exception:
        return {}
    if not metadata:
        return {}
    found = {}
    for attr, key in _METADATA_KEYS:
        try:
            value = getattr(metadata, attr, None)
        except Exception:
            value = None
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v).strip() for v in value if str(v).strip())
        value = clean_pdf_text(value, cap=1000)
        if value:
            found[key] = value
    return found


def carry_metadata(writer, readers, names):
    chosen = None
    chosen_name = ""
    dropped = 0
    for reader, name in zip(readers, names):
        found = reader_metadata(reader)
        if not found:
            continue
        if chosen is None:
            chosen = found
            chosen_name = name
        else:
            dropped += 1
    if not chosen:
        return ""
    try:
        writer.add_metadata(chosen)
    except Exception:
        return " Source document metadata could not be carried over."
    note = f" Document metadata (title/author etc.) was carried over from '{chosen_name}'."
    if dropped:
        note += (
            f" Metadata from {dropped} other source(s) could not "
            "also be kept, because a PDF holds one metadata set.")
    return note


def attachment_items(reader):
    try:
        attachments = reader.attachments
        names = list(attachments.keys())
    except Exception:
        return []
    items = []
    for name in names:
        try:
            payloads = attachments[name]
        except Exception:
            continue
        if isinstance(payloads, (bytes, bytearray)):
            payloads = [payloads]
        for data in payloads or []:
            if isinstance(data, (bytes, bytearray)):
                items.append((str(name), bytes(data)))
    return items


def copy_attachments(writer, readers):
    total = 0
    copied = 0
    skipped = 0
    for reader in readers:
        for name, data in attachment_items(reader):
            if copied >= MAX_ATTACHMENTS or total + len(data) > MAX_ATTACHMENT_BYTES:
                skipped += 1
                continue
            try:
                writer.add_attachment(name, data)
            except Exception:
                skipped += 1
                continue
            copied += 1
            total += len(data)
    if not copied and not skipped:
        return ""
    note = f" {copied} embedded attachment(s) were carried over."
    if skipped:
        note += (
            f" {skipped} attachment(s) were not carried over "
            "(safety cap of 100 files / 64 MB, or unreadable).")
    return note


def form_fields(reader):
    try:
        fields = reader.get_fields()
    except Exception:
        return {}
    if not isinstance(fields, dict):
        return {}
    result = {}
    for name, field in fields.items():
        value = None
        try:
            value = field.get("/V")
        except Exception:
            value = None
        result[clean_pdf_text(name, cap=120)] = clean_pdf_text(value, cap=300)
    return result


def duplicate_field_note(readers):
    seen = {}
    duplicates = []
    for index, reader in enumerate(readers):
        for name in form_fields(reader):
            if name in seen and seen[name] != index and name not in duplicates:
                duplicates.append(name)
            seen.setdefault(name, index)
    if not duplicates:
        return ""
    shown = ", ".join(duplicates[:5])
    more = f" (+{len(duplicates) - 5} more)" if len(duplicates) > 5 else ""
    return (
        f" Note: form field name(s) {shown}{more} appear in more "
        "than one source with possibly different values; a merged "
        "form holds one value per field name, so check those "
        "fields in the result before relying on them.")


def outline_count(reader):
    def count(items):
        total = 0
        for item in items or []:
            if isinstance(item, list):
                total += count(item)
            elif getattr(item, "title", None) is not None:
                total += 1
        return total

    try:
        return count(reader.outline)
    except Exception:
        return 0
