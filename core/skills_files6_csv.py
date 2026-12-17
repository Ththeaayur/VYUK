"""CSV tools of the Files & Media IV pack (skills_files_data).

Moved verbatim from core/skills_files_data.py in the skills split (Phase A).
"""

import csv
import io
import math
import re
from collections import Counter

from .skills_files6_helpers import (  # INTENTIONAL: shared house helpers
    _clamp_int,
    _existing_file,
    _fmt_num,
)


_CSV_ROW_CAP = 20_000       # data rows loaded into memory per CSV
_CSV_PREVIEW_COL_CAP = 12   # columns shown in an aligned listing
_CSV_CELL_CAP = 30          # characters per cell in a listing

# ---------------------------------------------------------------------------
# CSV LOADING — shared by the three CSV tools. Returns
# (headers, rows, info) or an honest error string. Rows are
# normalised to the header width (padded with "" / truncated) and
# the normalisation is counted in info["ragged"].
# ---------------------------------------------------------------------------

_DELIMITER_NAMES = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}

_CSV_FIELD_CAP = 1_000_000


def _csv_encoding(sample: bytes):
    if sample.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "utf-32", ""
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16", ""
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", ""
    body = sample[:4096]
    if body:
        even_nulls = sum(1 for i in range(0, len(body), 2)
                         if body[i] == 0)
        odd_nulls = sum(1 for i in range(1, len(body), 2)
                        if body[i] == 0)
        pairs = max(1, len(body) // 2)
        if odd_nulls > pairs * 0.3 and even_nulls == 0:
            return "utf-16-le", "no byte-order mark; read as UTF-16"
        if even_nulls > pairs * 0.3 and odd_nulls == 0:
            return "utf-16-be", "no byte-order mark; read as UTF-16"
    import codecs
    try:
        codecs.getincrementaldecoder("utf-8")().decode(sample)
    except UnicodeDecodeError:
        return "latin-1", "not valid UTF-8; read as Latin-1"
    return "utf-8-sig", ""


def _clean_cell(text: str) -> str:
    return "".join(ch if ch >= " " or ch in "\t\n\r" else "�"
                   for ch in str(text))


def _load_csv(path: str):
    target = _existing_file(path, "CSV file")
    if isinstance(target, str):
        return target
    try:
        raw_handle = open(target, "rb")
    except OSError as e:
        return f"Couldn't open '{target.name}': {e}"
    with raw_handle:
        try:
            sample_bytes = raw_handle.read(8192)
            raw_handle.seek(0)
        except OSError as e:
            return f"Couldn't read '{target.name}': {e}"
        encoding, encoding_note = _csv_encoding(sample_bytes)
        handle = io.TextIOWrapper(raw_handle, encoding=encoding,
                                  errors="replace", newline="")
        try:
            try:
                sample = handle.read(8192)
                handle.seek(0)
            except (OSError, UnicodeError) as e:
                return f"Couldn't read '{target.name}': {e}"
            if not sample.strip():
                return (f"'{target.name}' is empty — there's no "
                        "CSV data in it.")
            try:
                delimiter = csv.Sniffer().sniff(
                    sample, delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = ","
            reader = csv.reader(handle, delimiter=delimiter)
            previous_limit = csv.field_size_limit()
            csv.field_size_limit(max(previous_limit,
                                     _CSV_FIELD_CAP))
            try:
                try:
                    headers = next(reader)
                except StopIteration:
                    return (f"'{target.name}' is empty — there's "
                            "no CSV data in it.")
                except csv.Error as e:
                    return (f"'{target.name}' couldn't be parsed "
                            f"as CSV: {e}")
                headers = [_clean_cell(str(h).strip())
                           for h in headers]
                width = len(headers)
                if width == 0:
                    return f"'{target.name}' has no header row to read."
                rows: list[list[str]] = []
                total = 0
                ragged = 0
                try:
                    for raw in reader:
                        if not raw:
                            continue
                        total += 1
                        if len(raw) != width:
                            ragged += 1
                        if len(rows) < _CSV_ROW_CAP:
                            rows.append(
                                ([_clean_cell(c) for c in raw]
                                 + [""] * width)[:width])
                except csv.Error as e:
                    return (f"'{target.name}' couldn't be parsed "
                            f"as CSV: {e}")
            finally:
                csv.field_size_limit(previous_limit)
        finally:
            handle.detach()
    seen = {}
    duplicates = []
    for header in headers:
        key = header.strip().lower()
        if key and key in seen and header not in duplicates:
            duplicates.append(header)
        seen[key] = True
    info = {
        "name": target.name,
        "delimiter": delimiter,
        "total": total,
        "ragged": ragged,
        "truncated": total > len(rows),
        "encoding_note": encoding_note,
        "duplicate_headers": duplicates,
    }
    return headers, rows, info

def _csv_lead(info: dict, width: int) -> str:
    """The shared '"name": N rows × M columns' header line."""
    delim = _DELIMITER_NAMES.get(info["delimiter"], info["delimiter"])
    return (f"\"{info['name']}\": {info['total']} rows × {width} "
            f"columns (delimiter: {delim})")

def _csv_notes(info: dict) -> list[str]:
    """Disclosure lines for whatever the loader had to smooth over."""
    notes = []
    if info["ragged"]:
        notes.append(
            f"Note: {info['ragged']} row(s) don't have exactly the "
            "header's column count — short rows were padded with "
            "blanks and long ones cut to fit.")
    if info["truncated"]:
        notes.append(
            f"Note: only the first {_CSV_ROW_CAP} rows were loaded "
            f"(the file has {info['total']}) — results cover those.")
    if info.get("encoding_note"):
        notes.append(f"Note: the file is {info['encoding_note']}.")
    if info.get("duplicate_headers"):
        notes.append(
            "Note: duplicate column name(s): "
            + ", ".join(info["duplicate_headers"]) + ".")
    return notes

def _csv_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    """An aligned text listing of rows under their headers."""
    shown_cols = min(len(headers), _CSV_PREVIEW_COL_CAP)

    def cell(text: str) -> str:
        flat = " ".join(str(text).split())
        if len(flat) > _CSV_CELL_CAP:
            flat = flat[:_CSV_CELL_CAP - 1] + "…"
        return flat

    head = [cell(h) for h in headers[:shown_cols]]
    body = [[cell(c) for c in row[:shown_cols]] for row in rows]
    widths = [len(h) for h in head]
    for row in body:
        for i, value in enumerate(row):
            widths[i] = max(widths[i], len(value))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(head)).rstrip(),
             "  ".join("-" * w for w in widths)]
    for row in body:
        lines.append(
            "  ".join(v.ljust(widths[i]) for i, v in enumerate(row)).rstrip())
    if len(headers) > shown_cols:
        lines.append(
            f"(+{len(headers) - shown_cols} more column(s) not shown — "
            f"the listing caps at {_CSV_PREVIEW_COL_CAP} columns.)")
    return lines

def _find_column(headers: list[str], column: str):
    """(index, None) or (None, honest error) — trimmed, case-insensitive."""
    wanted = str(column or "").strip().lower()
    if not wanted:
        return None, ("That needs the name of a column to look at. "
                      f"The columns are: {', '.join(headers)}")
    matches = [index for index, header in enumerate(headers)
               if header.strip().lower() == wanted]
    if len(matches) > 1:
        return None, (f"There are {len(matches)} columns called "
                      f"'{column}' here, so I can't tell which one "
                      "you mean — rename one of them first.")
    if matches:
        return matches[0], None
    return None, (f"There's no column called '{column}' here. "
                  f"The columns are: {', '.join(headers)}")

# ---------------------------------------------------------------------------
# CSV PREVIEW — the first rows, aligned
# ---------------------------------------------------------------------------

def csv_preview(path: str, rows: int = 5) -> str:
    """Show the first rows of a CSV as an aligned listing."""
    try:
        loaded = _load_csv(path)
        if isinstance(loaded, str):
            return loaded
        headers, data, info = loaded
        count = _clamp_int(rows, 1, 20, 5)
        lines = [_csv_lead(info, len(headers))]
        if not data:
            lines.append("(The file has a header row but no data rows.)")
        else:
            lines += _csv_table(headers, data[:count])
            if len(data) > count:
                lines.append(
                    f"Showing the first {count} of {info['total']} "
                    "row(s).")
        lines += _csv_notes(info)
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a handler never raises
        return f"Previewing that CSV failed: {e}"

# ---------------------------------------------------------------------------
# CSV QUERY — the rows where one column equals a value
# ---------------------------------------------------------------------------

def csv_query(path: str, column: str, value: str, limit: int = 10,
              match: str = "equals") -> str:
    """Show the rows where a column equals (or contains) a value."""
    try:
        loaded = _load_csv(path)
        if isinstance(loaded, str):
            return loaded
        headers, data, info = loaded
        index, err = _find_column(headers, column)
        if err:
            return err
        mode = str(match or "equals").strip().lower()
        if mode not in ("equals", "contains"):
            mode = "equals"
        wanted = str(value or "").strip().lower()
        if mode == "contains":
            matches = [row for row in data
                       if wanted in row[index].strip().lower()]
        else:
            matches = [row for row in data
                       if row[index].strip().lower() == wanted]
        relation = (f"containing '{value}'" if mode == "contains"
                    else f"= '{value}'")
        header_name = headers[index]
        if not matches:
            line = (f"No rows in \"{info['name']}\" have "
                    f"{header_name} {relation}.")
            distinct = []
            for row in data:
                cell = row[index].strip()
                if cell and cell not in distinct:
                    distinct.append(cell)
                if len(distinct) >= 5:
                    break
            if distinct:
                line += (" The column does hold values like: "
                         + ", ".join(distinct) + ".")
            notes = _csv_notes(info)
            return "\n".join([line] + notes)
        cap = _clamp_int(limit, 1, 50, 10)
        lines = [f"{len(matches)} row(s) in \"{info['name']}\" have "
                 f"{header_name} {relation}:"]
        lines += _csv_table(headers, matches[:cap])
        if len(matches) > cap:
            lines.append(
                f"Showing the first {cap} of {len(matches)} "
                "matching row(s).")
        lines += _csv_notes(info)
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a handler never raises
        return f"Querying that CSV failed: {e}"

# ---------------------------------------------------------------------------
# CSV COLUMN STATS — numbers summarised, words counted
# ---------------------------------------------------------------------------

def _parse_csv_number(value: str, delimiter: str):
    text = str(value).strip()
    if not text:
        return None
    percent = text.endswith("%")
    if percent:
        text = text[:-1].strip()
    text = re.sub(r"^(?:Rs\.?|[$€£₹])\s*", "", text)
    text = re.sub(r"\s*(?:Rs\.?|[$€£₹])$", "", text)
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    if delimiter != "," and re.fullmatch(
            r"[+-]?\d{1,3}(?:\.\d{3})+(?:,\d+)?", text):
        text = text.replace(".", "").replace(",", ".")
    elif delimiter != "," and re.fullmatch(r"[+-]?\d+,\d+", text):
        text = text.replace(",", ".")
    elif re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        text = text.replace(",", "")
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return -number if negative else number


def csv_column_stats(path: str, column: str) -> str:
    """Summarise one CSV column: numeric stats or top values."""
    try:
        loaded = _load_csv(path)
        if isinstance(loaded, str):
            return loaded
        headers, data, info = loaded
        index, err = _find_column(headers, column)
        if err:
            return err
        header_name = headers[index]
        values = [row[index].strip() for row in data]
        missing = sum(1 for v in values if not v)
        present = [v for v in values if v]
        if not present:
            return (f"Every value in the '{header_name}' column of "
                    f"\"{info['name']}\" is blank — there's nothing "
                    "to summarise.")
        numbers: list[float] = []
        unparsed = 0
        for value in present:
            parsed = _parse_csv_number(value, info["delimiter"])
            if parsed is None:
                unparsed += 1
            else:
                numbers.append(parsed)
        lines = []
        if numbers and unparsed <= len(numbers):
            mean = sum(numbers) / len(numbers)
            ordered = sorted(numbers)
            mid = len(ordered) // 2
            median = (ordered[mid] if len(ordered) % 2
                      else (ordered[mid - 1] + ordered[mid]) / 2)
            unit = (" (in percent)" if all(
                v.rstrip().endswith("%") for v in present) else "")
            lines.append(
                f"The '{header_name}' column of \"{info['name']}\" "
                f"is numeric{unit} — {len(numbers)} value(s): minimum "
                f"{_fmt_num(min(numbers))}, maximum "
                f"{_fmt_num(max(numbers))}, mean {_fmt_num(mean)}, "
                f"median {_fmt_num(median)}, "
                f"total {_fmt_num(sum(numbers))}.")
            if unparsed:
                lines.append(
                    f"{unparsed} value(s) in the column are not "
                    "numbers and were left out of those figures.")
        else:
            counts = Counter(present)
            top = counts.most_common(5)
            listing = "; ".join(
                f"'{value}' — {n} time(s)" for value, n in top)
            lines.append(
                f"The '{header_name}' column of \"{info['name']}\" "
                f"holds text — {len(counts)} different value(s) "
                f"across {len(present)} row(s). Most common: "
                f"{listing}.")
            if len(counts) > 5:
                lines.append(
                    f"(Only the top 5 of {len(counts)} different "
                    "values are listed.)")
        if missing:
            lines.append(
                f"{missing} of {len(values)} row(s) leave this "
                "column blank.")
        lines += _csv_notes(info)
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a handler never raises
        return f"Summarising that column failed: {e}"
