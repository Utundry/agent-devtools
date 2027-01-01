"""Compact agent-facing projection and explicit, disposable view baselines.

A receipt identifies visible content, not model memory. Never automatically
resume from a previously issued receipt. The machine delta contract is separate.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from .projection_delta import fingerprint

VIEW_VERSION = 1
MAX_VIEWS = 16
MAX_CACHE_BYTES = 2 * 1024 * 1024
HANDLE_LENGTH = 24
_HANDLE = re.compile(r"[0-9a-f]{24}\Z")
_SECTIONS = ("knowledge", "possiblyRelated")
_LABELS = {
    "currentObjective": "Task", "originalObjective": "Original objective",
    "activeScope": "Scope", "constraints": "Constraints", "definitionOfDone": "Done when",
    "requirements": "Requirements", "decisions": "Decisions", "findings": "Findings",
    "assumptions": "Assumptions", "openQuestions": "Open questions", "evidence": "Evidence",
    "blockers": "Blockers", "nextAction": "Next", "framingChanges": "Framing changes",
    "requiredBeforeNextStage": "Required", "nextSafeAction": "Next safe action",
    "stage": "Stage", "query": "Query", "scope": "Query scope", "paths": "Paths",
    "omitted": "Omitted", "runtimeWarnings": "Warnings",
}
_ITEM_FIELDS = ("id", "kind", "subject", "mode", "statement", "summary", "summarySource", "compactStatus",
                "constraints", "exceptions", "scope", "confidence", "evidenceRefs", "references", "sourceRefs", "source", "revisionRef", "shortRef")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def agent_view(projection: dict[str, Any]) -> dict[str, Any]:
    """Return only semantic content displayed by the renderer (not scores/reasons)."""
    task = dict(projection.get("task") or {})
    task_id = str(task.pop("taskId", "") or "")
    task.pop("projectionBasis", None)
    if task.get("originalObjective") == task.get("currentObjective"):
        task.pop("originalObjective", None)
    op = dict(projection.get("operational") or {})
    if op.get("blockers") == task.get("blockers"):
        op.pop("blockers", None)
    context = {"stage": projection.get("stage"), "paths": projection.get("paths", []),
               "omitted": {k: v for k, v in (projection.get("omitted") or {}).items() if v},
               "runtimeWarnings": projection.get("runtimeWarnings", [])}
    if projection.get("knowledgeDiagnostics"):
        context["knowledgeDiagnostics"] = projection["knowledgeDiagnostics"]
    if projection.get("query") != task.get("currentObjective"):
        context["query"] = projection.get("query")
    if projection.get("scope") != task.get("activeScope"):
        context["scope"] = projection.get("scope", [])
    if op.get("stage") == context["stage"]:
        op.pop("stage", None)
    result = {"version": VIEW_VERSION, "taskId": task_id, "task": task,
              "operational": op, "context": context}
    for section in _SECTIONS:
        rows = []
        for item in projection.get(section, []):
            row = {k: item[k] for k in _ITEM_FIELDS if k in item}
            if "summary" in row and "summarySource" not in row:
                row["summarySource"] = "excerpt"
            rows.append(row)
        result[section] = rows
    return result


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None or value == [] or value == {} or value == "":
        return "none"
    if isinstance(value, dict):
        return "; ".join(f"{key}={_text(val)}" for key, val in sorted(value.items()))
    if isinstance(value, list):
        return "\n" + "\n".join("  - " + _text(item) for item in value)
    return str(value)


def _field(key: str, value: Any) -> str:
    return f"{_LABELS.get(key, key)}: {_text(value)}"


def render_item(item: dict[str, Any], *, concise_source: bool = False) -> str:
    mode = str(item.get("mode") or "cue")
    lines = [f"{item.get('shortRef') or item['id']} · {item.get('kind', '')} · {item.get('subject', '')} [{mode}]"]
    if mode == "related-ref":
        lines.append("Expand before use: knowledge:" + item["id"])
    if "statement" in item:
        lines.append(str(item["statement"]))
    elif "summary" in item:
        source = "authored summary" if item.get("summarySource") == "authored" else "excerpt; expand for full statement"
        if item.get("compactStatus") == "unbound":
            source += " (unbound cue; expand for full constraints)"
        lines.append(f"{source}: {item['summary']}")
    if item.get("compactStatus") == "stale":
        lines.append("Authored summary is stale; read the exact statement.")

    for field in ("constraints", "exceptions", "scope", "confidence", "evidenceRefs", "references", "sourceRefs"):
        if item.get(field):
            lines.append(_field("activeScope" if field == "scope" else field, item[field]))
    source = item.get("source")
    if source:
        if source.get("ancestorIds"):
            lines.append("Ancestors: " + " → ".join("knowledge:" + ident for ident in source["ancestorIds"]))
        path = source["path"]
        anchor = source.get("anchor")
        location = f"{path}:{source['startLine']}-{source['endLine']}"
        if concise_source:
            lines.append(f"{path}#{anchor} · {location}" if anchor else location)
        else:
            lines.append(f"Source: {path}#{anchor}" if anchor else f"Source: {path}")
            lines.append(f"Lines: {location}")
        if not item.get("shortRef"):
            lines.append(f"Revision: {item['revisionRef']}")
    return "\n".join(lines)


def _fields(mapping: dict[str, Any]) -> list[str]:
    # Stable label order, with unknown semantic keys retained rather than dropped.
    ordered = [k for k in _LABELS if k in mapping]
    ordered += sorted(set(mapping) - set(ordered))
    return [_field(k, mapping[k]) for k in ordered if mapping[k] not in (None, "", [], {})]


def render_full(view: dict[str, Any], handle: str | None, notice: str = "") -> str:
    lines = [f"CONTEXT · {handle or 'uncached'}", f"Task ID: {view['taskId'] or 'none'}"]
    if notice:
        lines.append(notice)
    for group in ("task", "operational", "context"):
        lines.extend(_fields(view[group]))
    for section, label in (("knowledge", "Knowledge"), ("possiblyRelated", "Possibly related (weaker cues)")):
        items = view[section]
        if items or section == "knowledge":
            lines.append(f"{label}: {len(items)}")
            lines.extend(render_item(row) for row in items)
    if any(row.get("mode") != "full" for name in _SECTIONS for row in view[name]):
        lines.append("Expand a cue: context expand <id> (or displayed alias).")
    return "\n".join(lines)


def render_delta(base: dict[str, Any], target: dict[str, Any], handle: str, since: str) -> str:
    if base == target:
        return f"CONTEXT UNCHANGED · {handle}"
    lines = [f"CONTEXT UPDATE · {handle} · since {since}"]
    for group in ("task", "operational", "context"):
        old, new = base[group], target[group]
        for key in sorted(set(old) | set(new)):
            if key not in new:
                lines.append(f"{group} · {_LABELS.get(key, key)}: cleared")
            elif key not in old or old[key] != new[key]:
                lines.append(f"{group} · {_field(key, new[key])}")
    unchanged = 0
    for section in _SECTIONS:
        old = {row["id"]: row for row in base[section]}
        new = {row["id"]: row for row in target[section]}
        for ident, row in new.items():
            if ident not in old:
                lines.append(f"Added to {section}: {render_item(row)}")
            elif old[ident] != row:
                lines.append(f"Changed in {section}: {render_item(row)}")
            else:
                unchanged += 1
        for ident in sorted(old.keys() - new.keys()):
            lines.append(f"Removed from {section} projection: {ident} (not a lifecycle change)")
        if list(old) != list(new):
            lines.append(f"Order in {section}: " + (", ".join(new) or "none"))
    lines.append(f"Unchanged knowledge/cues: {unchanged}")
    if any(row.get("mode") != "full" for name in _SECTIONS for row in target[name]):
        lines.append("Expand a cue: context expand <id> (or displayed alias).")
    return "\n".join(lines)


def _project_key(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()


def _schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS context_agent_views (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, project_key TEXT NOT NULL,
        handle TEXT NOT NULL, digest TEXT NOT NULL, body TEXT NOT NULL,
        body_bytes INTEGER NOT NULL, UNIQUE(project_key, handle))""")


def _valid_view(view: Any) -> bool:
    if not isinstance(view, dict) or view.get("version") != VIEW_VERSION or not isinstance(view.get("taskId"), str):
        return False
    if any(not isinstance(view.get(key), dict) for key in ("task", "operational", "context")):
        return False
    for section in _SECTIONS:
        rows = view.get(section)
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] for row in rows):
            return False
        if len({row["id"] for row in rows}) != len(rows):
            return False
    return True


def load_view(root: Path, cache_path: Path, handle: str) -> dict[str, Any] | None:
    if not isinstance(handle, str) or not _HANDLE.fullmatch(handle):
        return None
    try:
        path = cache_path
        if not path.is_file():
            return None
        with closing(sqlite3.connect(path, timeout=0.25)) as conn:
            row = conn.execute("SELECT digest, body FROM context_agent_views WHERE project_key=? AND handle=?",
                               (_project_key(root), handle)).fetchone()
        if not row or len(row[1].encode("utf-8")) > MAX_CACHE_BYTES:
            return None
        view = json.loads(row[1])
        digest = fingerprint(view)
        if digest != row[0] or digest[:HANDLE_LENGTH] != handle or not _valid_view(view):
            return None
        return view
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        return None


def store_view(root: Path, cache_path: Path, view: dict[str, Any]) -> str | None:
    try:
        if not _valid_view(view):
            return None
        body = _json(view)
        size = len(body.encode("utf-8"))
        if size > MAX_CACHE_BYTES:
            return None
        digest = fingerprint(view)
        handle = digest[:HANDLE_LENGTH]
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(cache_path, timeout=0.25)) as conn, conn:
            _schema(conn)
            key = _project_key(root)
            # Serialize writers before checking a possible short-handle collision.
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute("SELECT digest FROM context_agent_views WHERE project_key=? AND handle=?",
                                    (key, handle)).fetchone()
            if previous and previous[0] != digest:
                return None
            conn.execute("DELETE FROM context_agent_views WHERE project_key=? AND handle=?", (key, handle))
            conn.execute("INSERT INTO context_agent_views(project_key,handle,digest,body,body_bytes) VALUES(?,?,?,?,?)",
                         (key, handle, digest, body, size))
            rows = conn.execute("SELECT seq,body_bytes FROM context_agent_views ORDER BY seq DESC").fetchall()
            total = 0
            for i, (seq, row_size) in enumerate(rows):
                total += row_size
                if i >= MAX_VIEWS or total > MAX_CACHE_BYTES:
                    conn.execute("DELETE FROM context_agent_views WHERE seq=?", (seq,))
        return handle
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None


def render_context(root: Path, cache_path: Path, projection: dict[str, Any], since: str | None = None) -> str:
    """Never infer a baseline from last projection, task state or CLI history."""
    base = load_view(root, cache_path, since) if since is not None else None
    view = agent_view(projection)
    handle = store_view(root, cache_path, view)
    if handle is None:
        return render_full(view, None, "Full context: view cache unavailable")
    if since is None:
        return render_full(view, handle)
    if base is None or not view["taskId"] or base["taskId"] != view["taskId"]:
        return render_full(view, handle, "Full context: no compatible retained baseline")
    delta = render_delta(base, view, handle, since)
    full = render_full(view, handle)
    return delta if len(delta.encode("utf-8")) < len(full.encode("utf-8")) else full


def render_brief(payload, as_json=False):
    """Reference inventory only. Never turn excerpts into assertions."""
    view = agent_view(payload)
    result = {"format": "context-refs-v1", "taskId": view["taskId"], "expandBeforeUse": True}
    lines = ["Knowledge references · expand before use"]
    for section in _SECTIONS:
        result[section] = []
        for row in view[section]:
            ref = "knowledge:" + row["id"]
            result[section].append(dict(ref=ref, subject=row["subject"], kind=row["kind"]))
            lines.append(f"{section} {ref} · {row['kind']} · {row['subject']}")
    for key in ("blockers", "requiredBeforeNextStage", "runtimeWarnings", "knowledgeDiagnostics", "omitted"):
        value = view["operational"].get(key) or view["task"].get(key) or view["context"].get(key)
        if value:
            result[key] = value
            lines.append(_field(key, value))
    return _json(result) if as_json else "\n".join(lines)
