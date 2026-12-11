"""Bounded logical transfer of the canonical journal, not of its SQLite file.

Sequence numbers are part of existing event references. Preserve them exactly;
merge only prefix-compatible histories. Never execute SQL from an archive.
"""
from __future__ import annotations

import json
import sqlite3
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from .journal import ALLOWED_KINDS, _connect, journal_path
from .task_history import TaskHistoryError, _decode, _schema, archive_in_transaction, valid_digest, valid_id

from .context_residency import TABLE as RETAINED_TABLE, COLUMNS as RETAINED_COLUMNS, decode_row, schema as retained_schema

MEMBER = "semantic-history.json"
MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 50_000
FORMAT = "agent-devtools-semantic-history-transfer"
_TABLES = {
    "events": ("semantic_events", ("seq", "id", "task_id", "kind", "text", "subject", "metadata_json", "created_at_utc")),
    "snapshots": ("task_boundary_snapshots", ("seq", "task_id", "digest", "body", "reason", "captured_at_utc")),
    "retained": (RETAINED_TABLE, RETAINED_COLUMNS),
}


class HistoryTransferError(RuntimeError):
    pass


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _validate(payload: Any) -> dict[str, Any]:
    if (not isinstance(payload, dict) or payload.get("format") != FORMAT
            or type(payload.get("formatVersion")) is not int or payload["formatVersion"] not in (1, 2)
            or set(payload) != ({"format", "formatVersion", "events", "snapshots"}
                                if payload["formatVersion"] == 1 else {"format", "formatVersion", *_TABLES})):
        raise HistoryTransferError("unsupported semantic history format/version")
    count = 0
    for name, (_, columns) in _TABLES.items():
        rows = payload.get(name, [])
        if not isinstance(rows, list):
            raise HistoryTransferError(f"invalid history {name}")
        count += len(rows)
        if count > MAX_ROWS:
            raise HistoryTransferError("semantic history exceeds row limit; no truncation")
        previous = 0
        seen = set()
        for row in rows:
            if (not isinstance(row, list) or len(row) != len(columns)
                    or type(row[0]) is not int or not previous < row[0] <= 2**63 - 1
                    or not all(isinstance(v, str) for v in row[1:])):
                raise HistoryTransferError(f"invalid or unordered {name} row")
            previous = row[0]
            if name == "events":
                _, ident, task, kind, text, subject, raw, stamp = row
                if not valid_id(ident) or not valid_id(task) or kind not in ALLOWED_KINDS or not text.strip() or not stamp:
                    raise HistoryTransferError("invalid semantic event identity/content")
                metadata = json.loads(raw)
                if not isinstance(metadata, dict) or metadata.get("invalidMetadata") is True:
                    raise HistoryTransferError("invalid semantic event metadata")
                _json(metadata)  # Reject NaN and non-UTF-8 values before transfer.
                key = ident
            elif name == "snapshots":
                _, task, digest, body, reason, stamp = row
                if not valid_id(task) or not valid_digest(digest) or reason not in {"replace", "clear"} or not stamp:
                    raise HistoryTransferError("invalid task snapshot identity/content")
                _decode(task, digest, body)
                key = (task, digest)
            else:
                decode_row(*row[1:])
                key = (row[1], row[2])
            if key in seen:
                raise HistoryTransferError(f"duplicate {name} identity")
            seen.add(key)
    from .boundary_obligations import validate_history_dispositions
    validate_history_dispositions(payload["events"], payload["snapshots"])
    from .context_residency import validate_history_revocations
    validate_history_revocations(payload["events"], payload.get("retained", []))
    return payload


def decode_history(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_BYTES:
        raise HistoryTransferError("semantic history exceeds 8 MiB; no truncation")
    try:
        return _validate(json.loads(data.decode("utf-8")))
    except (ValueError, TypeError, RuntimeError, OverflowError) as exc:
        raise HistoryTransferError(f"invalid semantic history: {exc}") from exc


def _read_rows(conn: sqlite3.Connection) -> dict[str, Any]:
    payload = {"format": FORMAT, "formatVersion": 2, "events": [], "snapshots": [], "retained": []}
    size = 0
    count = 0
    for name, (table, columns) in _TABLES.items():
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        for row in conn.execute(f"SELECT {','.join(columns)} FROM {table} ORDER BY seq"):
            item = list(row)
            size += len(_json(item)) + 1
            count += 1
            if size > MAX_BYTES or count > MAX_ROWS:
                raise HistoryTransferError("semantic history exceeds transfer limit; no truncation")
            payload[name].append(item)
    if not payload["retained"]:
        del payload["retained"]
        payload["formatVersion"] = 1
    return payload


def export_history(root: Path) -> bytes:
    """One read transaction covers both tables, including committed WAL content."""
    try:
        path = journal_path(root)
        if path.exists() and not path.is_file():
            raise HistoryTransferError("semantic journal path is not a file")
        if not path.is_file():
            payload = {"format": FORMAT, "formatVersion": 1, "events": [], "snapshots": []}
        else:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
                conn.execute("BEGIN")
                payload = _read_rows(conn)
        data = _json(payload)
        decode_history(data)
        return data
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError) as exc:
        raise HistoryTransferError(f"cannot export semantic history: {exc}") from exc


def history_summary(payload: dict[str, Any]) -> dict[str, Any]:
    result = {"status": "included", "events": len(payload["events"]), "taskSnapshots": len(payload["snapshots"])}
    if payload.get("formatVersion") == 2:
        result["retainedKnowledge"] = len(payload["retained"])
    return result


@contextmanager
def merge_history(root: Path, data: bytes, *, preserve_outgoing: bool = False):
    """Preflight and stage additions before the existing filesystem restore.

    Journal changes roll back on restore failure. The filesystem restore itself
    has its existing semantics, not an atomic transaction with SQLite. The caller
    must not replace the journal files during this transaction.
    """
    incoming = decode_history(data)
    counts = {"status": "merged", "eventsAdded": 0, "taskSnapshotsAdded": 0}
    from .state import TaskStateError, load_task_state
    try:
        outgoing = load_task_state(root) if preserve_outgoing else None
    except (OSError, ValueError, RuntimeError) as exc:
        raise HistoryTransferError(f"cannot preserve outgoing task: {exc}") from exc
    if not incoming["events"] and not incoming["snapshots"] and not incoming.get("retained") and outgoing is None:
        # No new state, no journal creation. Do not claim destination is complete.
        yield counts
        return
    try:
        with closing(_connect(root)) as conn:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                _schema(conn)
                if incoming.get("retained"):
                    retained_schema(conn)
                local = _validate(_read_rows(conn))
                for name, (table, columns) in _TABLES.items():
                    before, source = local.get(name, []), incoming.get(name, [])
                    common = min(len(before), len(source))
                    if before[:common] != source[:common]:
                        raise HistoryTransferError(f"divergent semantic history ({name}); restore into a compatible workspace; --force does not override history")
                    suffix = source[common:] if len(source) > common else []
                    if suffix:
                        conn.executemany(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", suffix)
                    if name != "retained" or source or before:
                        counts[{"events": "eventsAdded", "snapshots": "taskSnapshotsAdded", "retained": "retainedKnowledgeAdded"}[name]] = len(suffix)
                if outgoing is not None:
                    counts["outgoingTaskReference"] = archive_in_transaction(conn, outgoing, reason="replace")
                yield counts
    except (sqlite3.Error, OSError, ValueError, TypeError, TaskHistoryError, TaskStateError) as exc:
        raise HistoryTransferError(f"semantic history merge failed: {exc}; check restore state before retrying") from exc


def guard_preservation(root: Path, path: Path, *, require_knowledge: bool = False) -> None:
    """Reject inner artifacts that would bypass the logical journal merge.

    Check normalized payload paths and checkpoint deletions before staging SQL.
    The existing restore verifies the inner manifest before writing any files;
    do not hash the entire inner artifact twice just for this path guard.
    On creation of a full workspace handoff, require canonical JSON knowledge
    coverage; preserve exclusions (including secret-file defaults) still apply.
    """
    from agent_devtools.core.archive import (
        _safe_name, _validate_infos, read_metadata, MAX_ARCHIVE_ENTRIES,
        MAX_ARCHIVE_ENTRY_BYTES, MAX_ARCHIVE_TOTAL_BYTES,
    )
    db = journal_path(root).resolve()
    reserved = {db, *(Path(str(db) + suffix).resolve() for suffix in ("-wal", "-shm", "-journal"))}
    def check(rel: str) -> None:
        if (root / rel).resolve() in reserved:
            raise HistoryTransferError("preservation contains semantic journal files; use logical handoff transfer instead")
    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = _validate_infos(archive.infolist(), max_entries=MAX_ARCHIVE_ENTRIES,
                                    max_entry_bytes=MAX_ARCHIVE_ENTRY_BYTES, max_total_bytes=MAX_ARCHIVE_TOTAL_BYTES)
            members = {_safe_name(info.filename): info for info in infos}
            for name in members:
                if name.startswith(("files/", "artifacts/")):
                    check(name.split("/", 1)[1])
            if require_knowledge and "snapshot.json" in members:
                # Unlike a development checkpoint, a workspace snapshot has no
                # independent Git base from which to recover omitted knowledge.
                expected = {"artifacts/" + p.relative_to(root).as_posix()
                            for p in (root / ".agent-knowledge").rglob("*.json")}
                missing = sorted(expected - set(members))
                if missing:
                    names = ", ".join(p.removeprefix("artifacts/") for p in missing[:5])
                    raise HistoryTransferError(
                        f"handoff snapshot omits {len(missing)} canonical knowledge file(s): {names}; "
                        "review knowledge filenames and preservation exclusions; secret exclusions are not bypassed")
            if "checkpoint.json" in members:
                meta = json.loads(read_metadata(archive, members["checkpoint.json"]))
                if not isinstance(meta, dict) or not isinstance(meta.get("deleted", []), list):
                    raise HistoryTransferError("invalid checkpoint deletion metadata")
                for row in meta.get("deleted", []):
                    if isinstance(row, dict) and isinstance(row.get("path"), str):
                        check(row["path"])
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        raise HistoryTransferError(f"cannot validate journal-safe preservation: {exc}") from exc


def guard_knowledge_coverage(path: Path, sources: dict[str, str]) -> None:
    """Verify actual inner artifact bytes against the hybrid source closure."""
    import hashlib
    from pathlib import PurePosixPath
    from .task_history import valid_digest
    from agent_devtools.core.archive import (_safe_name, _validate_infos, read_metadata, MAX_ARCHIVE_ENTRIES,
                                             MAX_ARCHIVE_ENTRY_BYTES, MAX_ARCHIVE_TOTAL_BYTES)
    if not isinstance(sources, dict) or 'agent-tools.json' not in sources or len(sources) > MAX_ARCHIVE_ENTRIES:
        raise HistoryTransferError('invalid handoff knowledge coverage')
    try:
        with zipfile.ZipFile(path, 'r') as archive:
            infos = _validate_infos(archive.infolist(), max_entries=MAX_ARCHIVE_ENTRIES,
                                    max_entry_bytes=MAX_ARCHIVE_ENTRY_BYTES, max_total_bytes=MAX_ARCHIVE_TOTAL_BYTES)
            members = {_safe_name(info.filename): info for info in infos}
            prefix = 'artifacts/' if 'snapshot.json' in members else 'files/'
            if prefix == 'files/':
                if 'checkpoint.json' not in members:
                    raise HistoryTransferError('invalid handoff preservation format')
                meta = json.loads(read_metadata(archive, members['checkpoint.json']))
                rows = meta.get('files', [])
                restore_paths = {}
                duplicates = set()
                for row in rows:
                    if isinstance(row, dict) and isinstance(row.get('path'), str):
                        rel = row['path']
                        if rel in restore_paths:
                            duplicates.add(rel)
                        restore_paths[rel] = row
                deleted = {r.get('path') for r in meta.get('deleted', []) if isinstance(r, dict)}
                for rel in sources:
                    if rel not in restore_paths or rel in duplicates or rel in deleted:
                        raise HistoryTransferError(f'handoff will not restore canonical source: {rel}')
                    row = restore_paths[rel]
                    if row.get('sha256') != sources[rel]:
                        raise HistoryTransferError(f'handoff restore metadata hash mismatch: {rel}')
            for rel, expected in sources.items():
                if (not isinstance(rel, str) or not rel or '\\' in rel or ':' in rel or PurePosixPath(rel).is_absolute()
                        or '..' in PurePosixPath(rel).parts or PurePosixPath(rel).as_posix() != rel or not valid_digest(expected)):
                    raise HistoryTransferError('invalid handoff knowledge source address/hash')
                info = members.get(prefix + rel)
                if info is None:
                    raise HistoryTransferError(f'handoff omits canonical source: {rel}')
                digest = hashlib.sha256()
                with archive.open(info) as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b''):
                        digest.update(block)
                if digest.hexdigest() != expected:
                    raise HistoryTransferError(f'handoff canonical source hash mismatch: {rel}')
    except (OSError, ValueError, TypeError, AttributeError, zipfile.BadZipFile) as exc:
        raise HistoryTransferError(f'cannot verify handoff knowledge coverage: {exc}') from exc
