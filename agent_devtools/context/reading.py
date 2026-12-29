"""Small ordered selections from a single snapshot of the existing source index."""
from __future__ import annotations

from contextlib import closing
from pathlib import PurePosixPath
import sqlite3

from .index import ContextIndexError, _connect

_FIELDS = 'chunk_id AS id, path, kind, label, start_line AS startLine, end_line AS endLine, content_sha256 AS sha256'


def implementation_ids(record):
    """Only explicit file#symbol:name links opt in. Never infer from prose."""
    ids = []
    for anchor in record.get("anchors", []):
        path, _, fragment = anchor.partition("#")
        if path and fragment.startswith("symbol:") and fragment[7:]:
            ids.append(f"symbol:{path}::{fragment[7:]}")
    return list(dict.fromkeys(ids))


def _resolve(conn, ref, *, exact_only=False):
    # Explicit identities take precedence. Shorthand must be unambiguous.
    exact = conn.execute("SELECT chunk_id FROM chunks WHERE chunk_id=?", (ref,)).fetchone()
    if exact:
        return exact[0]
    if exact_only:
        raise ContextIndexError(f"linked symbol unavailable: {ref!r}; check symbols PATH and the knowledge anchor")
    anchor = conn.execute("SELECT chunk_id FROM chunks WHERE anchor=?", (ref,)).fetchone()
    if anchor:
        return anchor[0]
    if "::" in ref:
        key = "symbol:" + ref.replace("\\", "/")
        if conn.execute("SELECT 1 FROM chunks WHERE chunk_id=?", (key,)).fetchone():
            return key
        raise ContextIndexError(f"unknown symbol {ref!r}; use symbols PATH")
    matches = set()
    parts = ref.split(".")
    if len(parts) > 32:
        raise ContextIndexError("use an exact ID for a deeply qualified name")
    for index in range(len(parts)):
        label = ".".join(parts[index:])
        for row in conn.execute("SELECT path, chunk_id FROM chunks WHERE label=? AND chunk_id LIKE 'symbol:%'", (label,)):
            if ref in (label, f"{PurePosixPath(row['path']).stem}.{label}"):
                matches.add(row["chunk_id"])
    if len(matches) == 1:
        return matches.pop()
    if matches:
        raise ContextIndexError(f"ambiguous {ref!r}; use an exact ID: " + ", ".join(sorted(matches)[:6]))
    raise ContextIndexError(f"unknown reference {ref!r}; use symbols PATH or context query")


def read_index(config, references, *, listing=False, max_bytes=65536, exact_only=False):
    if not 1 <= len(references) <= 64 or not 1 <= max_bytes <= 2 * 1024 * 1024:
        raise ContextIndexError("use 1..64 references and --max-bytes in 1..2097152")
    with closing(_connect(config.database)) as conn:
        try:
            conn.execute("BEGIN")
            if listing:
                path = references[0].replace("\\", "/").removeprefix("./")
                rows = conn.execute(f"SELECT {_FIELDS} FROM chunks WHERE path=? AND kind!='window' "
                                    "ORDER BY start_line, end_line, chunk_id", (path,))
                items = [dict(row) for row in rows]
                if not items:
                    raise ContextIndexError(f"no indexed symbols or anchors for {path!r}")
                return items
            ids = dict.fromkeys(_resolve(conn, ref, exact_only=exact_only) for ref in references)
            items = []
            remaining = max_bytes
            for key in ids:
                row = conn.execute(f"SELECT {_FIELDS}, content FROM chunks WHERE chunk_id=?", (key,)).fetchone()
                remaining -= len(row["content"].encode("utf-8"))
                if remaining < 0:
                    raise ContextIndexError(f"content exceeds {max_bytes} bytes at {key}; split the batch or raise --max-bytes")
                items.append(dict(row))
            return items
        except sqlite3.Error as exc:
            raise ContextIndexError(f"cannot read source index: {exc}") from exc
