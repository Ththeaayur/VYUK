"""Helpers for building SQLite file URIs safely."""

from __future__ import annotations

import os
from pathlib import Path


def sqlite_file_uri(path: str | os.PathLike[str],
                    query: str = "") -> str:
    """Return a SQLite file URI with the filesystem path URL-escaped."""
    uri = Path(path).resolve().as_uri()
    return f"{uri}?{query}" if query else uri
