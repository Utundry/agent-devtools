"""Disposable context accounting; no retrieval or model-tokenizer dependency."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .projection_delta import fingerprint

# Ranking diagnostics can change without changing the knowledge conveyed.
_DIAGNOSTIC_FIELDS = frozenset({"score", "reason", "expandRef"})
_SECTIONS = ("knowledge", "possiblyRelated")
_FINGERPRINTS = ("taskState", "knowledgeContent", "operational", "canonicalProjection")
_VOLUMES = ("task", "knowledge", "operational", "retrievalMetadata", "total")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _size(value: Any) -> tuple[int, int]:
    text = _json(value)
    return len(text), len(text.encode("utf-8"))


def _measure(chars: int, size: int) -> dict[str, int]:
    return {"characters": chars, "utf8Bytes": size, "estimatedTokens": (chars + 3) // 4}


def account_projection(payload: dict[str, Any]) -> dict[str, Any]:
    """Measure the canonical body, excluding the accounting receipt itself.

    This is not a fingerprint of a final CLI envelope. Exact machine delta
    continues to use projection_delta.fingerprint on the entire supplied JSON.
    Knowledge content includes order, section, identity and visible semantic
    fields, but not score, reason or the mechanical expansion reference.
    """
    body = {k: v for k, v in payload.items() if k not in {"efficiency", "runtimeWarnings"}}
    task = body.get("task", {})
    operational = body.get("operational", {})
    # Entry-only catalogue cues are knowledge content, not retrieval metadata.
    # Keep historical fingerprints identical for ordinary projections.
    sections = (*_SECTIONS, "entryCatalogue") if "entryCatalogue" in body else _SECTIONS
    knowledge = {key: [{k: v for k, v in row.items() if k not in _DIAGNOSTIC_FIELDS}
                       for row in body.get(key, [])] for key in sections}
    task_size = _size(task) if "task" in body else (0, 0)
    op_size = _size(operational) if "operational" in body else (0, 0)
    rows = [_size(row) for values in knowledge.values() for row in values]
    knowledge_size = tuple(sum(row[i] for row in rows) for i in range(2))
    total = _size(body)
    # All outer keys, separators and omitted per-item diagnostics belong to
    # metadata. This partition is additive for characters and bytes.
    meta = tuple(total[i] - task_size[i] - op_size[i] - knowledge_size[i] for i in range(2))
    return {
        "fingerprints": {
            "taskState": fingerprint(task),
            "knowledgeContent": fingerprint(knowledge),
            "operational": fingerprint(operational),
            "canonicalProjection": fingerprint(body),
        },
        "volumes": {name: _measure(*size) for name, size in zip(
            _VOLUMES, (task_size, knowledge_size, op_size, meta, total))},
    }


def record_accounting(conn: sqlite3.Connection, *, projection_id: str,
                      task_id: str, accounting: dict[str, Any]) -> dict[str, bool]:
    """Append metrics using the caller's existing transaction and database."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS context_projection_accounting (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            projection_id TEXT NOT NULL UNIQUE,
            task_id TEXT NOT NULL,
            fingerprints_json TEXT NOT NULL,
            repeats_json TEXT NOT NULL,
            volumes_json TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_context_accounting_task_seq "
                 "ON context_projection_accounting(task_id, seq)")
    # Do not silently bridge unmeasured projections from an older runtime.
    previous = conn.execute("""
        SELECT a.fingerprints_json
        FROM context_projections p
        LEFT JOIN context_projection_accounting a ON a.projection_id = p.projection_id
        WHERE p.task_id = ? AND p.projection_id != ? ORDER BY p.seq DESC LIMIT 1
    """, (task_id, projection_id)).fetchone()
    try:
        old = json.loads(previous[0]) if previous and previous[0] else {}
    except (ValueError, TypeError):
        old = {}
    if not isinstance(old, dict):
        old = {}
    hashes = accounting["fingerprints"]
    repeats = {key: old.get(key) == hashes[key] for key in _FINGERPRINTS}
    conn.execute("INSERT INTO context_projection_accounting "
                 "(projection_id, task_id, fingerprints_json, repeats_json, volumes_json) VALUES (?,?,?,?,?)",
                 (projection_id, task_id, _json(hashes), _json(repeats), _json(accounting["volumes"])))
    return repeats


def empty_accounting(projections: int = 0) -> dict[str, Any]:
    return {
        "measuredProjections": 0,
        "unmeasuredProjections": projections,
        "repeatCounts": dict.fromkeys(_FINGERPRINTS, 0),
        "volumes": {name: _measure(0, 0) for name in _VOLUMES},
        "latestFingerprints": None,
        "measurementBasis": "compact-utf8-json-canonical-projection-body",
        "tokenEstimateMethod": "ceil-unicode-codepoints-divided-by-four",
        "actualModelTokens": None,
    }


def accounting_status(conn: sqlite3.Connection, *, task_id: str, projections: int) -> dict[str, Any]:
    """Read only. Legacy telemetry remains readable without schema migration."""
    result = empty_accounting(projections)
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='context_projection_accounting'").fetchone():
        return result
    rows = conn.execute("""
        SELECT a.fingerprints_json, a.repeats_json, a.volumes_json
        FROM context_projection_accounting a
        JOIN context_projections p ON p.projection_id = a.projection_id
        WHERE p.task_id = ? ORDER BY p.seq
    """, (task_id,))
    for hashes, repeats, volumes in rows:
        try:
            h, r, v = json.loads(hashes), json.loads(repeats), json.loads(volumes)
            if not all(isinstance(h[k], str) and len(h[k]) == 64 and type(r[k]) is bool for k in _FINGERPRINTS):
                continue
            if not all(type(v[k][m]) is int and v[k][m] >= 0 for k in _VOLUMES
                       for m in ("characters", "utf8Bytes", "estimatedTokens")):
                continue
        except (ValueError, TypeError, KeyError):
            continue
        result["measuredProjections"] += 1
        result["latestFingerprints"] = h
        for key in _FINGERPRINTS:
            result["repeatCounts"][key] += int(r[key])
        for name in _VOLUMES:
            for metric in result["volumes"][name]:
                result["volumes"][name][metric] += v[name][metric]
    result["unmeasuredProjections"] = max(0, projections - result["measuredProjections"])
    return result
