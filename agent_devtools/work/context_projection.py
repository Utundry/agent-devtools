from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
import uuid
from contextlib import closing
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable

from agent_devtools.core.io import atomic_json_write
from agent_devtools.core.lexical import LEGACY_STOP, LexicalCorpus, load_profile
from agent_devtools.core.workspace import default_work_root
from .context_accounting import account_projection, accounting_status, empty_accounting, record_accounting
from .knowledge import effective_lifecycle_statuses, effective_statuses, explain, load_records
from .knowledge_inventory import require_project_inventory
from .knowledge_compact import compact_cue, qualifiers, compact_status
from .relevance_shadow import record_shadow
from .relevance_preference import applicable_candidates, prepare_relevance, prefer_candidates
from .semantic_closeout import semantic_checkpoint
from .state import load_task_state, utc_now

PROJECTION_FORMAT = "agent-devtools-context-projection"
PROJECTION_VERSION = 1
DEFAULT_BUDGET = 1400
DEFAULT_DEDUP_THRESHOLD = 0.60
MAX_DIAGNOSTIC_SNAPSHOTS = 64
MAX_DIAGNOSTIC_ROWS = 64
MAX_DIAGNOSTIC_BYTES = 32 * 1024
MAX_OUTCOME_ROWS = 1024
_PROFILE_UNSET = object()

_STAGE_ALIASES = {
    "orient": "planning",
    "start": "planning",
    "align": "planning",
    "planning": "planning",
    "work": "implementation",
    "implementation": "implementation",
    "verify": "verification",
    "verification": "verification",
    "documentation": "documentation",
    "knowledge": "checkpointing",
    "checkpoint": "checkpointing",
    "checkpointing": "checkpointing",
    "handoff": "handoff",
    "finish": "operator_review",
    "operator-review": "operator_review",
    "operator_review": "operator_review",
}

def context_stage_choices() -> tuple[str, ...]:
    """Return every accepted public stage spelling in deterministic order."""
    return tuple(_STAGE_ALIASES)


_STAGE_KIND_WEIGHT = {
    "planning": {"requirement": 24, "open_question": 22, "decision": 20, "assumption": 16, "finding": 10, "evidence": 6, "source": 4},
    "implementation": {"requirement": 24, "decision": 24, "finding": 20, "assumption": 14, "evidence": 10, "open_question": 8, "source": 4},
    "verification": {"requirement": 22, "finding": 22, "evidence": 24, "decision": 18, "assumption": 12, "open_question": 8, "source": 6},
    "documentation": {"decision": 22, "requirement": 20, "finding": 18, "evidence": 14, "source": 12, "assumption": 8, "open_question": 6},
    "checkpointing": {"decision": 24, "requirement": 24, "finding": 20, "assumption": 18, "open_question": 16, "evidence": 14, "source": 8},
    "handoff": {"decision": 24, "requirement": 24, "finding": 22, "assumption": 20, "open_question": 20, "evidence": 18, "source": 8},
    "operator_review": {"requirement": 24, "decision": 24, "evidence": 22, "finding": 18, "assumption": 14, "open_question": 14, "source": 8},
}

_TOKEN_RE = re.compile(r"[\w.-]+", re.UNICODE)


class ContextProjectionError(RuntimeError):
    pass


def _strings(values: Iterable[str] | None) -> list[str]:
    out: list[str] = []
    for raw in values or ():
        value = str(raw).strip()
        if value and value not in out:
            out.append(value)
    return out


def _tokens(value: str) -> set[str]:
    return {item.lower() for item in _TOKEN_RE.findall(value) if len(item) > 1}


# Retrieval-only stop terms. Keep the legacy tokenizer for duplicate overlap
# and historical projection accounting; never reinterpret an explicit scope.
_LEXICAL_STOP = LEGACY_STOP


def _lexical_terms(value: str) -> set[str]:
    return {item.casefold() for item in _TOKEN_RE.findall(unicodedata.normalize("NFC", value))
            if len(item) > 1} - _LEXICAL_STOP


def _scope_parts(value: str) -> tuple[str, ...]:
    value = str(value or "").strip().replace("\\", "/").strip("/").lower()
    return tuple(part for part in value.split("/") if part)


def _scope_relation(left: str, right: str) -> str | None:
    a, b = _scope_parts(left), _scope_parts(right)
    if not a or not b:
        return None
    if a == b:
        return "exact"
    if a == ("project",):
        return "ancestor"
    if b == ("project",):
        return "descendant"
    if len(a) < len(b) and b[: len(a)] == a:
        return "ancestor"
    if len(b) < len(a) and a[: len(b)] == b:
        return "descendant"
    return None


def _best_scope_match(record_scopes: list[str], query_scopes: list[str]) -> tuple[int, str | None]:
    best = 0
    reason = None
    weights = {"exact": 40, "ancestor": 30, "descendant": 26}
    for record_scope in record_scopes:
        for query_scope in query_scopes:
            relation = _scope_relation(record_scope, query_scope)
            score = weights.get(relation or "", 0)
            if score > best:
                best = score
                reason = f"scope:{relation}:{record_scope}->{query_scope}"
    return best, reason


def _normalize_stage(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return "implementation"
    stage = _STAGE_ALIASES.get(raw)
    if stage is None:
        raise ContextProjectionError(
            "context stage must be planning, implementation, verification, documentation, checkpointing, handoff or operator_review"
        )
    return stage


def _latest_verification(root: Path) -> dict[str, Any] | None:
    try:
        from .verification import latest_verification
        return latest_verification(root)
    except Exception:
        return None


def derive_stage(root: Path, state: dict[str, Any] | None = None) -> str:
    state = state if state is not None else load_task_state(root)
    if not isinstance(state, dict):
        return "planning"
    alignment = state.get("taskAlignment") if isinstance(state.get("taskAlignment"), dict) else {}
    if alignment.get("status") != "ready":
        return "planning"
    if state.get("blockers"):
        return "implementation"
    try:
        closeout = semantic_checkpoint(root)
    except Exception:
        closeout = {"requiredPromotions": []}
    if closeout.get("requiredPromotions"):
        return "checkpointing"
    latest = _latest_verification(root)
    if latest:
        completed = str(latest.get("completedAtUtc") or "")
        started = str(state.get("startedAtUtc") or "")
        if completed and (not started or completed >= started) and str(latest.get("status") or "").lower() in {"pass", "passed", "success", "ok"}:
            return "operator_review"
    return "implementation"


def task_projection(root: Path, state: dict[str, Any] | None = None) -> dict[str, Any]:
    state = state if state is not None else load_task_state(root)
    if not isinstance(state, dict):
        return {
            "currentObjective": None,
            "activeScope": [],
            "constraints": [],
            "definitionOfDone": [],
            "decisions": [],
            "assumptions": [],
            "openQuestions": [],
            "blockers": [],
            "nextAction": None,
            "projectionBasis": ["task-state"],
        }
    return {
        "taskId": state.get("taskId"),
        "originalObjective": state.get("goal"),
        "currentObjective": state.get("goal"),
        "activeScope": list(state.get("scope", [])),
        "constraints": list(state.get("constraints", [])),
        "definitionOfDone": list(state.get("definitionOfDone", [])),
        "requirements": list(state.get("requirements", [])),
        "decisions": list(state.get("decisions", [])),
        "findings": list(state.get("findings", [])),
        "assumptions": list(state.get("assumptions", [])),
        "openQuestions": list(state.get("openQuestions", [])),
        "evidence": list(state.get("evidence", [])),
        "blockers": list(state.get("blockers", [])),
        "nextAction": state.get("nextStep") or None,
        "framingChanges": [],
        "projectionBasis": ["task-state", "semantic-journal"],
    }


def operational_projection(root: Path, *, stage: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
    state = state if state is not None else load_task_state(root)
    required: list[str] = []
    blockers = list((state or {}).get("blockers", [])) if isinstance(state, dict) else []
    next_safe_action = "start or recover an explicit work item"
    if isinstance(state, dict):
        alignment = state.get("taskAlignment") if isinstance(state.get("taskAlignment"), dict) else {}
        if alignment.get("status") != "ready":
            required.append("resolve task alignment before substantial execution")
            next_safe_action = "resolve material task gaps or take the no-material-gaps fast path"
        elif blockers:
            required.append("resolve or explicitly retain blockers")
            next_safe_action = "resolve the first active blocker"
        else:
            try:
                closeout = semantic_checkpoint(root)
            except Exception:
                closeout = {"requiredPromotions": []}
            if closeout.get("requiredPromotions"):
                required.append("represent subject-bearing decisions/requirements/constraints in durable knowledge")
                next_safe_action = "review semantic checkpoint and promote required durable knowledge"
            else:
                latest = _latest_verification(root)
                completed = str((latest or {}).get("completedAtUtc") or "")
                started = str(state.get("startedAtUtc") or "")
                fresh_pass = bool(
                    latest
                    and str(latest.get("status") or "").lower() in {"pass", "passed", "success", "ok"}
                    and completed
                    and (not started or completed >= started)
                )
                if not fresh_pass:
                    required.append("collect current profile-appropriate verification evidence")
                    next_safe_action = "run or record the minimum sufficient verification"
                else:
                    next_safe_action = "complete the current work item"
    return {
        "stage": stage,
        "blockers": blockers,
        "requiredBeforeNextStage": required,
        "nextSafeAction": next_safe_action,
    }


def _record_scope(record: dict[str, Any]) -> list[str]:
    scope = _strings(record.get("scope", []))
    if not scope:
        subject = str(record.get("subject") or "").strip()
        if subject:
            scope = [subject]
    return scope


def _score_record(
    record: dict[str, Any],
    *,
    stage: str,
    query: str,
    query_scopes: list[str],
    paths: list[str],
    task_id: str,
    lexical: LexicalCorpus | None = None,
) -> tuple[float, list[str], bool]:
    reasons: list[str] = []
    matched = not bool(query or query_scopes or paths)
    kind = str(record.get("kind") or "")
    stage_weight = float(_STAGE_KIND_WEIGHT.get(stage, {}).get(kind, 4))
    # The stage/type preference is a ranking adjustment, not admission.
    # Keep the no-profile path byte-for-byte compatible.
    score = stage_weight * .1 if lexical is not None else stage_weight
    reasons.append(f"stage:{stage}:{kind}+{score:g}")

    ident = str(record.get("id") or "")
    if ident in query_scopes or (len(ident) >= 4 and re.search(
            r"(?<![\w.-])" + re.escape(ident) + r"(?![\w.-])", query, re.IGNORECASE)):
        score += 60
        reasons.append("reference:explicit-id")
        matched = True

    scope_score, scope_reason = _best_scope_match(_record_scope(record), query_scopes)
    if scope_score:
        score += scope_score
        reasons.append(scope_reason or f"scope+{scope_score}")
        matched = True

    haystack = " ".join(
        [
            str(record.get("subject") or ""),
            str(record.get("statement") or ""),
            " ".join(str(x) for x in record.get("anchors", [])),
            " ".join(str(x) for x in record.get("scope", [])),
        ]
    )
    query_tokens = _lexical_terms(query)
    record_tokens = _lexical_terms(haystack)
    overlap = sorted(query_tokens & record_tokens)
    match = lexical.record(record) if lexical else None
    if match is not None:
        overlap = lexical.display_terms(match)
    session = record.get("sourceSession") if isinstance(record.get("sourceSession"), dict) else {}
    source_task_id = str(session.get("taskId") or "")
    source_goal_tokens = _lexical_terms(str(session.get("taskGoal") or ""))
    same_task = bool(task_id and source_task_id and source_task_id == task_id)
    cross_task = bool(task_id and source_task_id and source_task_id != task_id)
    if match is not None:
        # Admission is established by independent evidence only; no source
        # session goal, type bonus or accumulated split pieces can admit a row.
        if match.admission != "rejected":
            score += match.score
            reasons.append("terms:" + ",".join(overlap[:5]) + f"+{match.score:g}")
        if match.admission == "primary":
            matched = True
        if match.terms:
            counts = match.explain()["channels"]
            reasons.append("admission:" + match.admission + ":" + match.admission_reason +
                           ";" + ",".join(f"{k}={v}" for k, v in counts.items()))
    elif overlap:
        term_score = min(30, len(overlap) * 6)
        score += term_score
        lexical_match = False
        if same_task:
            lexical_match = True
        elif cross_task:
            lexical_match = len(overlap) >= 2 and bool(query_tokens & source_goal_tokens)
        else:
            lexical_match = len(overlap) >= 2
        # A specific subject is an address, not the goal of the task that
        # happened to discover it. Split composite leaf identifiers without
        # changing the established lexical/dedup tokenization of all text.
        leaf = str(record.get("subject") or "").replace("\\", "/").rsplit("/", 1)[-1]
        subject_terms = {word.casefold() for word in re.findall(r"[^\W_]+", leaf)
                         if len(word) >= 4 and word.casefold() not in _LEXICAL_STOP}
        query_address_terms = {word.casefold() for word in re.findall(r"[^\W_]+", query)} - _LEXICAL_STOP
        address_overlap = sorted(subject_terms & query_address_terms)
        address_match = bool(address_overlap and len(overlap) >= 3)
        if address_match:
            lexical_match = True
            score += 12
            reasons.append("subject:corroborated:" + ",".join(address_overlap[:4]))
        if lexical_match:
            reasons.append("terms:" + ",".join(overlap[:5]) + f"+{term_score}")
            if cross_task and bool(query_tokens & source_goal_tokens):
                reasons.append("cross-task-source-goal")
            matched = True
        else:
            reasons.append("terms:weak-cross-task-filtered")

    normalized_paths = [str(item).replace("\\", "/").lower() for item in paths]
    anchors = [str(item).replace("\\", "/").lower() for item in record.get("anchors", [])]
    scopes = [str(item).replace("\\", "/").lower() for item in _record_scope(record)]
    if any(anchor.split("#", 1)[0] == path for anchor in anchors for path in normalized_paths):
        score += 30
        reasons.append("path:anchor+30")
        matched = True
    elif any(any(scope and scope in path for scope in scopes) for path in normalized_paths):
        score += 20
        reasons.append("path:scope+20")
        matched = True

    if task_id and session.get("taskId") == task_id:
        score += 12
        reasons.append("same-task+12")
        matched = True

    confidence = str(record.get("confidence") or "")
    if confidence in {"high", "medium"}:
        value = (4 if confidence == "high" else 2) * (.1 if lexical is not None else 1)
        score += value
        reasons.append(f"confidence:{confidence}+{value:g}")

    return score, reasons, matched


def _possibly_related(
    record: dict[str, Any],
    *,
    query: str,
    task_id: str,
    lexical: LexicalCorpus | None = None,
) -> tuple[bool, list[str]]:
    """Return a bounded cross-task relevance hint without weakening primary selection."""
    if lexical is not None:
        match = lexical.record(record)
        if match.admission != "related":
            return False, []
        return True, ["related:record:" + ",".join(lexical.display_terms(match)[:5]),
                      "admission:related:" + match.admission_reason]
    query_tokens = _lexical_terms(query)
    if not (lexical.query if lexical else query_tokens):
        return False, []
    session = record.get("sourceSession") if isinstance(record.get("sourceSession"), dict) else {}
    source_task_id = str(session.get("taskId") or "")
    if not source_task_id or not task_id or source_task_id == task_id:
        return False, []
    source_goal_tokens = _lexical_terms(str(session.get("taskGoal") or ""))
    source_overlap = sorted(query_tokens & source_goal_tokens)
    record_text = " ".join([
        str(record.get("subject") or ""),
        str(record.get("statement") or ""),
        " ".join(str(x) for x in record.get("scope", [])),
        " ".join(str(x) for x in record.get("anchors", [])),
    ])
    record_overlap = sorted(query_tokens & _lexical_terms(record_text))
    related = (len(source_overlap) >= 2 or (bool(source_overlap) and bool(record_overlap))
               or len(record_overlap) >= 2)
    if not related:
        return False, []
    reasons = ["related:source-task-goal:" + ",".join(source_overlap[:5])] if source_overlap else []
    if record_overlap:
        reasons.append("related:record:" + ",".join(record_overlap[:5]))
    return True, reasons


def _related_cue(item: dict[str, Any]) -> dict[str, Any]:
    record = item["record"]
    return {
        "id": record["id"],
        "kind": record["kind"],
        "subject": record["subject"],
        "reason": list(item["reason"]),
        **compact_cue(record, 120),
        "expandRef": f"knowledge:{record['id']}",
        "mode": "related-cue",
        **_source_fields(item),
    }


def _jaccard(left: dict[str, Any], right: dict[str, Any]) -> float:
    a = _tokens(str(left.get("subject") or "") + " " + str(left.get("statement") or ""))
    b = _tokens(str(right.get("subject") or "") + " " + str(right.get("statement") or ""))
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _dedupe(items: list[dict[str, Any]], threshold: float) -> tuple[list[dict[str, Any]], int]:
    kept: list[dict[str, Any]] = []
    omitted = 0
    for item in items:
        constraint = ((item.get("applicability") in {"direct", "global"}
                       and item["record"].get("kind") in {"decision", "requirement", "constraint"})
                      or "reference:explicit-id" in item.get("reason", [])
                      or bool(item.get("exactIdentifiers")) or _declares_qualifiers(item["record"]))
        if not constraint and not (item.get("source") or {}).get("kind") == "markdown" and any(
                (existing.get("source") or {}).get("kind") != "markdown"
                and _jaccard(item["record"], existing["record"]) >= threshold for existing in kept):
            omitted += 1
            continue
        kept.append(item)
    return kept, omitted


def _estimate_tokens(value: Any) -> int:
    return max(1, (len(json.dumps(value, ensure_ascii=False, sort_keys=True)) + 3) // 4)


def _source_fields(item: dict[str, Any]) -> dict[str, Any]:
    source = item.get("source")
    if not source or source.get("kind") != "markdown":
        return {}
    path = source["relativePath"]
    return {"source": {"path": path, "anchor": source.get("anchor"),
                       **({"ancestorIds": source["ancestorIds"]} if source.get("ancestorIds") else {}),
                       "startLine": source["startLine"], "endLine": source["endLine"]},
            "revisionRef": source["reference"]}


def _cue(item: dict[str, Any], *, full: bool, cue_limit: int = 180) -> dict[str, Any]:
    record = item["record"]
    base = {
        "id": record["id"],
        "kind": record["kind"],
        "subject": record["subject"],
        "score": round(float(item["score"]), 3),
        "reason": list(item["reason"]),
        "scope": list(record.get("scope", [])),
        "confidence": record.get("confidence"),
        "expandRef": f"knowledge:{record['id']}",
        "mode": "full" if full else "cue",
        **({"references": record["references"]} if record.get("references") else {}),
        **_source_fields(item),
    }
    statement = str(record.get("statement") or "")
    if full:
        base["statement"] = statement
        base["evidenceRefs"] = list(record.get("evidenceRefs", []))
        base["sourceRefs"] = list(record.get("sourceRefs", []))
        base.update(qualifiers(record))
        if compact_status(record) == "stale":
            base["compactStatus"] = "stale"
    else:
        base.update(compact_cue(record, cue_limit))
        if base.get("summarySource") != "authored" and item.get("exactIdentifiers"):
            # Keep a canonical literal excerpt around a requested identifier
            # if the opening characters do not contain it. Never synthesize a
            # condition or call this a complete summary.
            for ident in item["exactIdentifiers"]:
                match = re.search(re.escape(ident), statement, re.IGNORECASE)
                if match and ident.casefold() not in base["summary"].casefold():
                    start = max(0, min(match.start() - cue_limit // 3, len(statement) - cue_limit + 6))
                    end = min(len(statement), start + cue_limit - 6)
                    base["summary"] = ("..." if start else "") + statement[start:end] + ("..." if end < len(statement) else "")
                    break
    return base


def usage_path(root: Path) -> Path:
    return default_work_root(root) / "context-usage.sqlite3"


def _record_usage(root: Path, *, task_id: str, stage: str, selected: list[dict[str, Any]]) -> str | None:
    if not selected:
        return None
    path = usage_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(path)) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS knowledge_usage (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        knowledge_id TEXT NOT NULL,
                        task_id TEXT NOT NULL DEFAULT '',
                        stage TEXT NOT NULL,
                        score REAL NOT NULL,
                        used_at_utc TEXT NOT NULL
                    )
                    """
                )
                now = utc_now()
                conn.executemany(
                    "INSERT INTO knowledge_usage (knowledge_id, task_id, stage, score, used_at_utc) VALUES (?, ?, ?, ?, ?)",
                    [
                        (str(item["id"]), task_id, stage, float(item["score"]), now)
                        for item in selected
                    ],
                )
    except (sqlite3.Error, OSError) as exc:
        return f"knowledge usage tracking unavailable: {exc}"
    return None



def _ensure_efficiency_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS context_projections (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            projection_id TEXT NOT NULL UNIQUE,
            task_id TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            journal_seq INTEGER NOT NULL DEFAULT 0,
            primary_tokens INTEGER NOT NULL,
            related_tokens INTEGER NOT NULL,
            primary_records INTEGER NOT NULL,
            related_records INTEGER NOT NULL,
            repeated INTEGER NOT NULL DEFAULT 0,
            created_at_utc TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS context_projection_items (
            projection_id TEXT NOT NULL,
            knowledge_id TEXT NOT NULL,
            mode TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT '',
            estimated_tokens INTEGER NOT NULL,
            PRIMARY KEY (projection_id, knowledge_id, mode)
        )
        """
    )
    conn.execute("""CREATE TABLE IF NOT EXISTS context_projection_diagnostics (
        projection_id TEXT PRIMARY KEY, body TEXT NOT NULL
    )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_context_projections_task_seq "
        "ON context_projections(task_id, seq)"
    )


def _store_projection_diagnostic(conn: sqlite3.Connection, projection_id: str, payload: dict[str, Any]) -> None:
    """Retain bounded decision metadata, not copies of knowledge bodies.

    This is disposable telemetry, neither a historical source nor a proof
    of the model's actual received context. Legacy accounting stays intact.
    """
    from .projection_delta import fingerprint
    body = {"formatVersion": 1, "projectionId": projection_id,
            "taskId": (payload.get("task") or {}).get("taskId"), "stage": payload.get("stage"),
            "queryDigest": fingerprint(payload.get("query")), "budget": payload.get("budget"),
            "counts": {key: payload.get(key) for key in ("candidateRecords", "selectedRecords", "possiblyRelatedRecords", "estimatedTokens", "relatedEstimatedTokens")},
            "omitted": payload.get("omitted", {}), "linkage": payload.get("knowledgeLinkage", {}),
            "items": [], "omittedDiagnosticRows": 0}
    facts = payload.get("retrievalDiagnostics") or {}
    body["retrieval"] = {key: facts[key] for key in ("eligibleRecords", "primaryCandidates", "relatedCandidates", "budgetOmitted", "hasScope", "hasPaths", "eligibleWithoutScope", "queryTerms", "emptyPrimaryReason", "taskClassification", "unknownEligibleRecords", "lexicalAnalysis") if key in facts}
    items = [row for section in ("knowledge", "possiblyRelated", "entryCatalogue") for row in payload.get(section, [])]
    for row in items[:MAX_DIAGNOSTIC_ROWS]:
        item = {key: row.get(key) for key in ("id", "kind", "mode", "score", "revisionRef")}
        # Never truncate an exact reference into a plausible different one.
        if any(isinstance(v, str) and len(v) > 512 for v in item.values()):
            continue
        reasons = row.get("reason", [])
        item["reason"] = [str(x)[:240] for x in reasons[:8]]
        item["reasonLimited"] = len(reasons) > 8 or any(len(str(x)) > 240 for x in reasons[:8])
        body["items"].append(item)
    def encoded():
        return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    body["omittedDiagnosticRows"] = len(items) - len(body["items"])
    text = encoded()
    while len(text.encode("utf-8")) > MAX_DIAGNOSTIC_BYTES and body["items"]:
        body["items"].pop()
        body["omittedDiagnosticRows"] += 1
        text = encoded()
    if len(text.encode("utf-8")) > MAX_DIAGNOSTIC_BYTES:
        return
    conn.execute("INSERT INTO context_projection_diagnostics (projection_id, body) VALUES (?, ?)", (projection_id, text))
    conn.execute("""DELETE FROM context_projection_diagnostics WHERE projection_id NOT IN (
        SELECT d.projection_id FROM context_projection_diagnostics d JOIN context_projections p
        ON p.projection_id=d.projection_id ORDER BY p.seq DESC LIMIT ?)""", (MAX_DIAGNOSTIC_SNAPSHOTS,))


def projection_diagnostic(root: Path, projection_id: str) -> dict[str, Any]:
    path = usage_path(root)
    if not path.is_file() or not re.fullmatch(r"[0-9a-f]{32}", projection_id):
        raise ContextProjectionError("projection diagnostic unavailable or invalid identifier")
    try:
        with closing(sqlite3.connect(path)) as conn:
            row = conn.execute("SELECT body FROM context_projection_diagnostics WHERE projection_id=?", (projection_id,)).fetchone()
        if row is not None and len(row[0].encode("utf-8")) <= MAX_DIAGNOSTIC_BYTES:
            value = json.loads(row[0])
            if value.get("formatVersion") == 1 and value.get("projectionId") == projection_id:
                return value
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError) as exc:
        raise ContextProjectionError("projection diagnostic unavailable") from exc
    raise ContextProjectionError("projection diagnostic not retained (not a historical content archive)")


def _journal_seq(root: Path, task_id: str) -> int:
    if not task_id:
        return 0
    try:
        from .journal import events_for_task
        events = events_for_task(root, task_id)
    except Exception:
        return 0
    return int(events[-1]["seq"]) if events else 0


def _record_projection_efficiency(
    root: Path,
    *,
    task_id: str,
    stage: str,
    payload: dict[str, Any],
    primary: list[dict[str, Any]],
    related: list[dict[str, Any]],
    primary_tokens: int,
    related_tokens: int,
) -> tuple[dict[str, Any] | None, str | None]:
    path = usage_path(root)
    projection_id = uuid.uuid4().hex
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        accounting = account_projection(payload)
        fingerprint = accounting["fingerprints"]["canonicalProjection"]
        with closing(sqlite3.connect(path)) as conn:
            with conn:
                _ensure_efficiency_schema(conn)
                journal_seq = _journal_seq(root, task_id)
                conn.execute(
                    """
                    INSERT INTO context_projections
                        (projection_id, task_id, stage, fingerprint, journal_seq,
                         primary_tokens, related_tokens, primary_records, related_records,
                         repeated, created_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        projection_id,
                        task_id,
                        stage,
                        fingerprint,
                        journal_seq,
                        int(primary_tokens),
                        int(related_tokens),
                        len(primary),
                        len(related),
                        0,
                        utc_now(),
                    ),
                )
                streak = 0
                if not primary and not related:
                    for counts in conn.execute(
                            "SELECT primary_records, related_records FROM context_projections ORDER BY seq DESC LIMIT 32"):
                        if counts != (0, 0):
                            break
                        streak += 1
                _store_projection_diagnostic(conn, projection_id, payload)
                repeats = record_accounting(conn, projection_id=projection_id,
                                            task_id=task_id, accounting=accounting)
                repeated = repeats["canonicalProjection"]
                if repeated:
                    conn.execute("UPDATE context_projections SET repeated=1 WHERE projection_id=?",
                                 (projection_id,))
                rows = []
                for mode, items in (("primary", primary), ("related", related)):
                    for item in items:
                        rows.append(
                            (
                                projection_id,
                                str(item.get("id") or ""),
                                mode,
                                str(item.get("subject") or ""),
                                _estimate_tokens(item),
                            )
                        )
                if rows:
                    conn.executemany(
                        "INSERT INTO context_projection_items "
                        "(projection_id, knowledge_id, mode, subject, estimated_tokens) "
                        "VALUES (?, ?, ?, ?, ?)",
                        rows,
                    )
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        return None, f"context efficiency tracking unavailable: {exc}"
    return {
        "projectionId": projection_id,
        "emptyProjectionStreak": streak,
        "repeatedProjection": repeated,
        "primaryTokens": int(primary_tokens),
        "relatedTokens": int(related_tokens),
        "totalTokens": int(primary_tokens) + int(related_tokens),
        "primaryRecords": len(primary),
        "relatedRecords": len(related),
        "referenceSignal": "later-subject-bearing-cognition",
        "referenceSignalIsProofOfUse": False,
    }, None


def context_efficiency_status(root: Path, task_id: str | None = None) -> dict[str, Any]:
    state = load_task_state(root)
    selected_task_id = str(task_id or ((state or {}).get("taskId") if isinstance(state, dict) else "") or "")
    path = usage_path(root)
    empty = {
        "format": "agent-devtools-context-efficiency",
        "formatVersion": 1,
        "taskId": selected_task_id or None,
        "trackingAvailable": False,
        "contextAccounting": empty_accounting(),
        "diagnosticSnapshots": [],
        "projections": 0,
        "repeatProjections": 0,
        "primaryTokens": 0,
        "relatedTokens": 0,
        "primarySelections": 0,
        "relatedSelections": 0,
        "referencedPrimarySelections": 0,
        "referencedRelatedSelections": 0,
        "primaryReferenceRate": None,
        "relatedReferenceRate": None,
        "referenceSignal": "later-subject-bearing-cognition",
        "referenceSignalIsProofOfUse": False,
    }
    if not path.is_file():
        return empty
    try:
        with closing(sqlite3.connect(path)) as conn:
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='context_projections'"
            ).fetchone()
            if not table:
                return empty
            projections = conn.execute(
                "SELECT projection_id, journal_seq, primary_tokens, related_tokens, "
                "primary_records, related_records, repeated "
                "FROM context_projections WHERE task_id = ? ORDER BY seq",
                (selected_task_id,),
            ).fetchall()
            items = conn.execute(
                """
                SELECT i.projection_id, i.mode, i.subject, p.journal_seq
                FROM context_projection_items i
                JOIN context_projections p ON p.projection_id = i.projection_id
                WHERE p.task_id = ?
                """,
                (selected_task_id,),
            ).fetchall()
            accounting = accounting_status(conn, task_id=selected_task_id, projections=len(projections))
            diagnostics = []
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='context_projection_diagnostics'").fetchone():
                diagnostics = [{"projectionId": ident, "stage": stage, "createdAtUtc": created}
                               for ident, stage, created in conn.execute("""
                    SELECT p.projection_id,p.stage,p.created_at_utc FROM context_projections p
                    JOIN context_projection_diagnostics d ON d.projection_id=p.projection_id
                    WHERE p.task_id=? ORDER BY p.seq DESC LIMIT ?""", (selected_task_id, MAX_DIAGNOSTIC_SNAPSHOTS))]
    except (sqlite3.Error, OSError):
        return empty

    try:
        from .journal import events_for_task
        events = events_for_task(root, selected_task_id) if selected_task_id else []
    except Exception:
        events = []

    referenced_primary = 0
    referenced_related = 0
    for _projection_id, mode, subject, journal_seq in items:
        subject = str(subject or "").strip()
        referenced = False
        if subject:
            for event in events:
                if int(event.get("seq") or 0) <= int(journal_seq or 0):
                    continue
                event_subject = str(event.get("subject") or "").strip()
                if event_subject and _scope_relation(subject, event_subject):
                    referenced = True
                    break
        if referenced and mode == "primary":
            referenced_primary += 1
        elif referenced and mode == "related":
            referenced_related += 1

    primary_selections = sum(int(row[4]) for row in projections)
    related_selections = sum(int(row[5]) for row in projections)
    return {
        **empty,
        "trackingAvailable": True,
        "projections": len(projections),
        "repeatProjections": sum(int(row[6]) for row in projections),
        "contextAccounting": accounting,
        "diagnosticSnapshots": diagnostics,
        "primaryTokens": sum(int(row[2]) for row in projections),
        "relatedTokens": sum(int(row[3]) for row in projections),
        "primarySelections": primary_selections,
        "relatedSelections": related_selections,
        "referencedPrimarySelections": referenced_primary,
        "referencedRelatedSelections": referenced_related,
        "primaryReferenceRate": (
            round(referenced_primary / primary_selections, 4) if primary_selections else None
        ),
        "relatedReferenceRate": (
            round(referenced_related / related_selections, 4) if related_selections else None
        ),
    }


def last_projection_path(root: Path) -> Path:
    return default_work_root(root) / "last-context-projection.json"


# Selection and depth are independent. Lexical scores may find a candidate,
# but are not authority to expand a long historical explanation in full.
_FULL_REASON_PREFIXES = ("scope:exact:", "scope:ancestor:", "scope:descendant:",
                         "path:anchor+", "path:markdown-source+", "same-task+",
                         "reference:explicit-id")


def _strong_delivery(item: dict[str, Any]) -> bool:
    return (item.get("applicability") in {"direct", "global"}
            or any(reason.startswith(_FULL_REASON_PREFIXES) for reason in item["reason"]))


def _declares_qualifiers(record: dict[str, Any]) -> bool:
    compact = record.get("compactKnowledge") or {}
    return bool(compact.get("constraints") or compact.get("exceptions"))


def _delivery_priority(item: dict[str, Any]) -> int:
    # Structural authority is stronger than lexical evidence. Full identifiers
    # and explicitly authored qualifiers reserve a place among admitted rows,
    # not an unconditional semantic applicability or full-disclosure claim.
    if _protected_delivery(item):
        return 0
    if _strong_delivery(item):
        return 1
    if _declares_qualifiers(item["record"]):
        return 2
    if item.get("exactIdentifiers"):
        return 3
    return 4


def _protected_delivery(item: dict[str, Any]) -> bool:
    return (_strong_delivery(item) and item["record"].get("kind") in {"requirement", "decision", "constraint"})


def _reading_order(primary, related, candidates, similarities):
    """Fuse only delivered leads. Keep structural matches ahead of model hints."""
    from ..core.inference_benchmark import _fusion
    protected = {item["record"]["id"] for item in candidates if _delivery_priority(item) < 4}
    pinned = [row["id"] for row in primary if row["id"] in protected]
    lexical = [row["id"] for row in primary if row["id"] not in protected]
    remaining = lexical + [row["id"] for row in related]
    vector = sorted((key for key in remaining if key in similarities),
                    key=similarities.get, reverse=True)
    if not vector:
        return pinned + remaining
    top = _fusion(lexical[:5], vector[:5])
    return pinned + top + [key for key in remaining if key not in top]


def _select_primary(candidates: list[dict[str, Any]], *, budget: int,
                    dedup_threshold: float, outcomes: dict | None = None) -> tuple[list[dict[str, Any]], int, int, int]:
    """Select direct constraints before optional depth upgrades.

    This is still a bounded projection, not a proof of protected-context
    completeness. A full record that does not fit remains addressable.
    """
    # Stable partition preserves existing ranking within each delivery class.
    ordered = sorted(candidates, key=_delivery_priority)
    deduped, duplicate_omitted = _dedupe(ordered, dedup_threshold)
    if outcomes is not None:
        outcomes.clear()
        outcomes.update((item["record"]["id"], "deduplicated") for item in ordered)
    selected: list[dict[str, Any]] = []
    estimated = 0
    budget_omitted = 0
    constraint_cues = {}
    for index, item in enumerate(deduped):
        if _protected_delivery(item) or _declares_qualifiers(item["record"]):
            cue = _cue(item, full=False, cue_limit=300)
            full = _cue(item, full=True)
            constraint_cues[index] = min((cue, full), key=_estimate_tokens)
    reserved = sum(_estimate_tokens(cue) for cue in constraint_cues.values())
    # Prefer all direct leads to longer excerpts only when the entire set fits.
    if reserved > budget and len(constraint_cues) > 1:
        for limit in (180, 120):
            shorter = {i: min((cue, _cue(deduped[i], full=False, cue_limit=limit)), key=_estimate_tokens)
                       for i, cue in constraint_cues.items()}
            cost = sum(map(_estimate_tokens, shorter.values()))
            if cost <= budget:
                constraint_cues, reserved = shorter, cost
                break
    for index, item in enumerate(deduped):
        record = item["record"]
        if index in constraint_cues:
            cue = constraint_cues[index]
            reserved -= _estimate_tokens(cue)
            full_item = _cue(item, full=True)
            if (_protected_delivery(item) or compact_status(record) == "stale") and estimated + _estimate_tokens(full_item) + reserved <= budget:
                projected = full_item
            else:
                projected = cue
        else:
            # Short complete statements are harmless; weak lexical matches
            # cannot use a high stage/term score to spend budget on long bodies.
            full = (_strong_delivery(item) and record.get("kind") in {"decision", "requirement", "constraint"})
            if not full and record.get("kind") in {"decision", "requirement", "constraint"}:
                full = len(str(record.get("statement") or "")) <= (360 if item.get("exactIdentifiers") else 180) and compact_status(record) == "absent"
            projected = _cue(item, full=full)
            if full and estimated + _estimate_tokens(projected) > budget:
                projected = _cue(item, full=False)
        cost = _estimate_tokens(projected)
        if estimated + cost + (reserved if index not in constraint_cues else 0) > budget:
            if outcomes is not None:
                outcomes[record["id"]] = "primary-budget"
            budget_omitted += 1
            continue
        selected.append(projected)
        if outcomes is not None:
            outcomes[record["id"]] = "delivered-primary"
        estimated += cost
    return selected, estimated, budget_omitted, duplicate_omitted


def _select_related(candidates: list[dict[str, Any]], outcomes: dict | None = None) -> tuple[list[dict[str, Any]], int]:
    ordered = sorted(candidates, key=lambda item: (
        0 if item.get("applicability") == "related" else 1,
        0 if _declares_qualifiers(item["record"]) else 1,
        -item.get("embeddingScore", -1),
        -item["lexicalWeight"] if "lexicalWeight" in item else
        -sum(len(reason.split(":", 2)[-1].split(",")) for reason in item["reason"]
             if reason.startswith("related:record:")),
        -sum(len(reason.split(":", 2)[-1].split(",")) for reason in item["reason"]
             if reason.startswith("related:source-task-goal:")),
        0 if (item["record"].get("compactKnowledge") or {}).get("summary") else 1,
        -float(item["score"]), str(item["record"]["id"])))
    # When two leading vector hits compete for one slot, offer both as
    # references only. Never truncate a rule or strip authored qualifiers.
    leads = {}
    if len(ordered) >= 2 and all("embeddingScore" in row and not _declares_qualifiers(row["record"])
                                 for row in ordered[:2]):
        pair = [_related_cue(row) for row in ordered[:2]]
        if sum(map(_estimate_tokens, pair)) > 240:
            refs = [{**{k: row[k] for k in ("id", "kind", "subject", "expandRef")},
                     "mode": "related-ref", "reason": [r for r in row["reason"]
                                                        if r.startswith("related:embedding:")]}
                    for row in pair]
            if sum(map(_estimate_tokens, refs)) <= 240:
                leads = {row["id"]: row for row in refs}
    selected: list[dict[str, Any]] = []
    estimated = 0
    for item in ordered:
        if len(selected) >= 3:
            if outcomes is not None:
                outcomes[item["record"]["id"]] = "related-limit"
            continue
        projected = leads.get(item["record"]["id"]) or _related_cue(item)
        cost = _estimate_tokens(projected)
        if estimated + cost <= 240:
            selected.append(projected)
            estimated += cost
            if outcomes is not None:
                outcomes[item["record"]["id"]] = "delivered-related"
        elif outcomes is not None:
            outcomes[item["record"]["id"]] = "related-budget"
    return selected, estimated


def _entry_catalogue(eligible: list[dict[str, Any]], budget: int) -> tuple[list[dict[str, Any]], int]:
    """Bounded discovery, not a relevance assertion. Do not rank using guesses."""
    selected: list[dict[str, Any]] = []
    estimated = 0
    ordered = sorted(eligible, key=lambda item: (
        item["record"]["kind"] not in {"decision", "requirement", "constraint"},
        item["record"]["subject"], item["record"]["id"]))
    for item in ordered:
        projected = _cue(item, full=False, cue_limit=240)
        # A catalogue is not a scored selection; don't spend its budget on
        # ranking metadata or describe its entries as relevance matches.
        projected.pop("score", None)
        projected.pop("reason", None)
        projected["mode"] = "catalogue-cue"
        cost = _estimate_tokens(projected)
        if estimated + cost <= budget:
            selected.append(projected)
            estimated += cost
    return selected, estimated


def _mentioned_sources(query: str, sources: dict) -> set[str]:
    """Match only registered relative paths, without resolving user-supplied paths."""
    text = query.replace("\\", "/")
    paths = {source["relativePath"] for source in sources.values() if source["kind"] == "markdown"}
    return {path for path in paths if path in text and re.search(
        r"(?<![\w./-])(?:\./)?" + re.escape(path) + r"(?=$|[^\w./-]|\.(?:\s|$))", text)}


def eligible_status(record, status):
    allowed_semantic = {
        "decision": {"active"},
        "requirement": {"active"}, "constraint": {"active"},
        "finding": {"open", "confirmed"},
        "assumption": {"active", "confirmed"},
        "open_question": {"open"},
        "evidence": {"active"},
        "source": {"active"},
    }.get(str(record.get("kind") or ""), {status})
    return status in allowed_semantic


def prepare_context(
    root: Path,
    *,
    task: str | None = None,
    stage: str | None = None,
    scope: Iterable[str] = (),
    paths: Iterable[str] = (),
    budget: int = DEFAULT_BUDGET,
    dedup_threshold: float = DEFAULT_DEDUP_THRESHOLD,
    include_historical: bool = False,
    sanitation: dict[str, Any] | None = None,
    entry_catalogue: bool = False,
    include_domains: bool = False,
    adapt_domains: bool = True,
    preview: bool = False,
    language_profile_override: Any = _PROFILE_UNSET,
    preview_embeddings: tuple[dict[str, float], str] | None = None,
) -> dict[str, Any]:
    if preview_embeddings is not None and not (preview and entry_catalogue and not include_historical):
        raise ContextProjectionError("embedding replay requires an entry preview")
    if language_profile_override is not _PROFILE_UNSET and not preview:
        raise ContextProjectionError("language profile overrides are preview-only")
    if preview and sanitation is not None:
        raise ContextProjectionError("comparison preview cannot run sanitation")
    from agent_devtools.core.configuration import read_config, require_locks, ConfigurationError
    try:
        project_config = read_config(root)
        require_locks(root, project_config)
    except ConfigurationError as exc:
        raise ContextProjectionError(str(exc)) from exc
    if sanitation is not None and include_historical:
        raise ContextProjectionError("sanitation does not accept historical retrieval")
    if budget < 128:
        raise ContextProjectionError("context budget must be at least 128 approximate tokens")
    if not (0.0 <= dedup_threshold <= 1.0):
        raise ContextProjectionError("dedup threshold must be between 0 and 1")
    state = load_task_state(root)
    selected_stage = _normalize_stage(stage) if stage else derive_stage(root, state)
    task_info = task_projection(root, state)
    operational = {} if preview else operational_projection(root, stage=selected_stage, state=state)
    query = str(task or task_info.get("currentObjective") or "").strip()
    query_scopes = _strings([*task_info.get("activeScope", []), *scope])
    query_paths = _strings([*((state or {}).get("changedFiles", []) if isinstance(state, dict) else []), *paths])
    task_id = str((state or {}).get("taskId") or "") if isinstance(state, dict) else ""

    from .knowledge import KnowledgeError
    try:
        inventory = require_project_inventory(root)
    except KnowledgeError as exc:
        raise ContextProjectionError(str(exc)) from exc
    records = list(inventory.records) if inventory is not None else load_records(root)
    sources = inventory.sources if inventory is not None else {}
    lifecycle = effective_lifecycle_statuses(records)
    semantic_status = effective_statuses(records)
    eligible_records: list[dict[str, Any]] = []
    scored_records: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    related_candidates: list[dict[str, Any]] = []
    lifecycle_omitted = 0
    semantic_omitted = 0
    relevance_omitted = 0
    for record in records:
        life = lifecycle.get(record["id"], "active")
        if life != "active" and not include_historical:
            lifecycle_omitted += 1
            continue
        status = semantic_status.get(record["id"], str(record.get("status") or ""))
        if not eligible_status(record, status) and not include_historical:
            semantic_omitted += 1
            continue
        eligible_records.append(record)
    language, language_error = load_profile(root)
    if language_profile_override is not _PROFILE_UNSET:
        from agent_devtools.core.lexical import parse_profile, LexicalProfileError
        try:
            language = None if language_profile_override is None else parse_profile(language_profile_override)
            language_error = None
        except LexicalProfileError as exc:
            raise ContextProjectionError(str(exc)) from exc
    lexical = LexicalCorpus(language, query, eligible_records) if language is not None else None
    mentioned = _mentioned_sources(query, sources)
    for record in eligible_records:
        life = lifecycle.get(record["id"], "active")
        score, reasons, matched = _score_record(
            record,
            stage=selected_stage,
            query=query,
            query_scopes=query_scopes,
            paths=query_paths,
            task_id=task_id,
            lexical=lexical,
        )
        source = sources.get(record["id"])
        if source and source.get("kind") == "markdown" and (
                source["relativePath"] in query_paths or source["relativePath"] in mentioned):
            score += 30
            reasons.append("path:markdown-source+30")
            matched = True
        item = {"record": record, "score": score, "reason": reasons, "lifecycle": life, "source": source}
        if lexical is not None:
            match = lexical.record(record)
            item["lexicalWeight"] = match.weight
            identifiers = [e.query.form for e in match.evidence if e.channel == "identifier"]
            if identifiers:
                item["exactIdentifiers"] = identifiers
        scored_records.append(item)
        if not matched:
            related, related_reasons = _possibly_related(record, query=query, task_id=task_id, lexical=lexical)
            if related:
                related_candidates.append({**item, "reason": related_reasons})
            else:
                relevance_omitted += 1
            continue
        candidates.append(item)
    candidates.sort(key=lambda item: (-float(item["score"]), str(item["record"]["id"])))
    prepared = prepare_relevance(root)
    # Alias matches are derived hints, not edits to the task's declared scope.
    alias_matches = (prepared.mapping.match_query_aliases(query, language=language)
                     if prepared.mapping is not None and not query_scopes else [])
    alias_scopes = sorted({scope for match in alias_matches for scope in match["scopes"]})
    selection_scopes = query_scopes or alias_scopes
    outcomes: dict[str, str] = {}
    selected, estimated, budget_omitted, duplicate_omitted = _select_primary(
        candidates, budget=budget, dedup_threshold=dedup_threshold, outcomes=outcomes,
    )
    legacy_selected = selected
    legacy_candidates = candidates
    legacy_related_candidates = related_candidates
    preference_error = None
    preference_elapsed_ms = 0.0
    if prepared.mapping is not None and prepared.mapping.selection_mode == "prefer":
        preference_started = perf_counter()
        try:
            preferred = prefer_candidates(prepared.mapping, query_scopes, candidates)
            if preferred != candidates:
                selected, estimated, budget_omitted, duplicate_omitted = _select_primary(
                    preferred, budget=budget, dedup_threshold=dedup_threshold, outcomes=outcomes,
                )
        except Exception as exc:
            # Optional preference must fail back to the canonical result.
            preference_error = f"{type(exc).__name__}: {exc}"
        preference_elapsed_ms = (perf_counter() - preference_started) * 1000

    if (prepared.mapping is not None and prepared.mapping.selection_mode == "applicable"
            and not include_historical):
        preference_started = perf_counter()
        try:
            proposed, related = applicable_candidates(prepared.mapping, selection_scopes,
                                                        scored_records, candidates, related_candidates)
            if alias_scopes:
                for item in (*proposed, *related):
                    if item.get("applicability") in {"direct", "related"}:
                        item["reason"] = [*item["reason"], "applicability:query-alias"]
            selected, estimated, budget_omitted, duplicate_omitted = _select_primary(
                proposed, budget=budget, dedup_threshold=dedup_threshold, outcomes=outcomes)
            candidates, related_candidates = proposed, related
            relevance_omitted = len(eligible_records) - len(candidates) - len(related_candidates)
        except Exception as exc:
            preference_error = f"{type(exc).__name__}: {exc}"
        preference_elapsed_ms = (perf_counter() - preference_started) * 1000

    embedding_info = None
    inference_policy = project_config.get("inference")
    similarities = {}
    if preview_embeddings is not None:
        similarities, ranking = preview_embeddings
        embedding_info = {"status": "ready", "ranking": ranking}
    elif (entry_catalogue and not preview and not include_historical and sanitation is None and eligible_records
            and ("inference" not in project_config or (isinstance(inference_policy, dict) and "retrieval" in inference_policy))):
        from ..core.embedding_cache import entry_matches
        similarities, embedding_info = entry_matches(root, eligible_records, query)
    if similarities:
        primary_ids = {item["record"]["id"] for item in candidates}
        weak = {item["record"]["id"]: item for item in related_candidates}
        for item in scored_records:
            key = item["record"]["id"]
            if key in primary_ids or key not in similarities:
                continue
            previous = weak.get(key, item)
            score = similarities[key]
            weak[key] = {**previous, "embeddingScore": score,
                         "reason": [*previous["reason"], f"related:embedding:{score:.3f}"]}
        related_candidates = list(weak.values())
        relevance_omitted = len(eligible_records) - len(primary_ids) - len(weak)
    possibly_related, related_estimated = _select_related(related_candidates, outcomes)
    # The entry call may offer a tiny catalogue when no useful primary item
    # fits/is found. Never mark catalogue entries as relevance matches or
    # feed them into protected context sanitation. Keep one primary budget.
    catalogue: list[dict[str, Any]] = []
    catalogue_estimated = 0
    if (entry_catalogue and not selected and not include_historical and sanitation is None
            and 0 < len(scored_records) <= 12):
        vector_ids = {r["id"] for r in possibly_related
                      if any(reason.startswith("related:embedding:") for reason in r["reason"])}
        catalogue, catalogue_estimated = _entry_catalogue(
            [r for r in scored_records if r["record"]["id"] not in vector_ids], budget)
        # Avoid showing the same record as both a catalogue and a related cue.
        catalogue_ids = {item["id"] for item in catalogue}
        possibly_related, related_estimated = _select_related([
            item for item in related_candidates if item["record"]["id"] not in catalogue_ids], outcomes)
    # Outcomes are diagnostic only. Share identical baseline selection without
    # sharing a mutable list with the later sanitation stage.
    if related_candidates is legacy_related_candidates:
        legacy_related = list(possibly_related)
    else:
        baseline = legacy_related_candidates
        if catalogue:
            baseline = [item for item in baseline if item["record"]["id"] not in catalogue_ids]
        legacy_related, _ = _select_related(baseline)

    payload = {
        "format": PROJECTION_FORMAT,
        "formatVersion": PROJECTION_VERSION,
        "task": task_info,
        "stage": selected_stage,
        "query": query,
        "scope": query_scopes,
        "paths": query_paths,
        "operational": operational,
        "budget": budget,
        "estimatedTokens": estimated,
        "candidateRecords": len(candidates),
        "selectedRecords": len(selected),
        "possiblyRelatedRecords": len(possibly_related),
        "relatedEstimatedTokens": related_estimated,
        "possiblyRelated": possibly_related,
        "omitted": {
            "lifecycle": lifecycle_omitted,
            "semanticStatus": semantic_omitted,
            "irrelevant": relevance_omitted,
            "duplicateOverlap": duplicate_omitted,
            "contextBudget": budget_omitted,
        },
        "knowledge": selected,
        "canonicalDurableStore": ".agent-knowledge",
        "runtimeProjectionState": ".agent-work",
    }
    if inventory is not None:
        payload["canonicalDurableStore"] = "project JSON and configured Markdown"
        from agent_devtools.core.hashing import stable_fingerprint
        payload["knowledgeRevisionFingerprint"] = stable_fingerprint({
            "schema": "agent-devtools-project-knowledge-v2", "records": sorted(records, key=lambda row: row["id"])})
    if preview:
        from agent_devtools.core.hashing import stable_fingerprint
        payload["comparisonCorpusFingerprint"] = stable_fingerprint({"records": sorted(records, key=lambda row: row["id"]),
            "sources": sources, "eligibleIds": sorted(r["id"] for r in eligible_records)})
    coverage = {"jsonRecords": len(records) if inventory is None else
                sum(loc["kind"] == "json" for loc in sources.values()),
                "markdownConfigured": inventory is not None}
    if inventory is not None:
        marked_paths = {loc["relativePath"] for loc in sources.values() if loc["kind"] == "markdown"}
        coverage.update(markdownFiles=len(inventory.sections), markdownFilesWithKnowledge=len(marked_paths),
                        markdownRecords=sum(loc["kind"] == "markdown" for loc in sources.values()))
    payload["knowledgeCoverage"] = coverage
    from .knowledge_maintenance import linkage_coverage
    linkage = linkage_coverage(eligible_records, prepared.mapping if (
        prepared.mapping is not None and prepared.mapping.selection_mode != "shadow") else None,
        focus_ids=[row["id"] for row in selected])
    payload["knowledgeLinkage"] = linkage
    facts = {"eligibleRecords": len(eligible_records), "primaryCandidates": len(candidates),
             "relatedCandidates": len(related_candidates), "budgetOmitted": budget_omitted,
             "hasScope": bool(query_scopes), "hasPaths": bool(query_paths),
             "eligibleWithoutScope": sum(not r.get("scope") for r in eligible_records),
             "queryTerms": len(lexical.query) if lexical else len(_lexical_terms(query)),
             "aliasMatches": alias_matches, "aliasScopesUsed": alias_scopes if (
                 prepared.mapping is not None and prepared.mapping.selection_mode == "applicable"
                 and not preference_error and not include_historical) else []}
    if embedding_info is not None:
        # Count only final visible leads, including any overlap with lexical retrieval.
        facts["embeddings"] = {**embedding_info, "relatedDelivered": sum(
            any(reason.startswith("related:embedding:") for reason in row["reason"])
            for row in possibly_related)}
        if embedding_info.get("ranking") == "hybrid" and similarities:
            facts["embeddings"]["readingOrder"] = _reading_order(
                selected, possibly_related, candidates, similarities)
    if not selected:
        facts["emptyPrimaryReason"] = ("no-records" if not records else
            "no-lifecycle-eligible-records" if not eligible_records else
            "no-primary-candidates" if not candidates else
            "budget" if budget_omitted else "selection-filtered")
    if lexical is not None:
        facts["lexicalAnalysis"] = lexical.diagnostics()
        # Admission counts are lexical only; structural authority may admit a
        # row independently. Retain bounded details outside the delivery budget.
        facts["lexicalAnalysis"]["selectedEvidence"] = [
            {"id": row["id"], **lexical.record({"id": row["id"]}).explain()}
            for row in (selected + possibly_related)[:12]]
        selected_ids = {row["id"] for row in selected + possibly_related}
        facts["lexicalAnalysis"]["rejectedExamples"] = [
            {"id": item["record"]["id"], **lexical.record(item["record"]).explain(),
             "terms": lexical.display_terms(lexical.record(item["record"]))[:4]}
            for item in sorted(scored_records, key=lambda x: (-x.get("lexicalWeight", 0), x["record"]["id"]))
            if item["record"]["id"] not in selected_ids and
               lexical.record(item["record"]).admission == "rejected" and lexical.record(item["record"]).terms][:4]
    elif language_error:
        facts["lexicalAnalysis"] = {"mode": "legacy-fallback", "error": language_error}
    elif re.search(r"[А-Яа-яЁё]", query) and any(re.search(r"[A-Za-z]", str(r.get("subject") or "")) for r in eligible_records):
        # Script observation, not automatic language identification or translation.
        facts["lexicalAnalysis"] = {"mode": "legacy", "mixedScriptEvidence": True}
    payload["retrievalDiagnostics"] = facts
    quality = []
    if language_error:
        quality.append("LANGUAGE_PROFILE_INVALID: using legacy lexical analysis; review agent-tools.json languageProfile")

    if not selected:
        cause = {"no-records": "no records in configured sources",
                 "no-lifecycle-eligible-records": "no lifecycle/status-eligible records",
                 "no-primary-candidates": "no primary candidates (budget was not the cause)",
                 "budget": "primary candidates exist but do not fit the budget",
                 "selection-filtered": "primary candidates were filtered"}[facts["emptyPrimaryReason"]]
        if relevance_omitted:
            cause += f"; {relevance_omitted} active record(s) did not match"
        if facts["emptyPrimaryReason"] == "no-primary-candidates" and facts["eligibleWithoutScope"]:
            cause += f"; {facts['eligibleWithoutScope']} eligible record(s) without scope"
        if not query_scopes and not query_paths and not facts["aliasScopesUsed"] and eligible_records:
            cause += "; no task scope/paths supplied; use known scope or native source search"
        quality.append("KNOWLEDGE_INSUFFICIENT: " + cause)
    if entry_catalogue and not preview:
        from .knowledge_inventory import registration_hints
        paths_found = registration_hints(root, inventory)
        if paths_found:
            coverage["unregisteredMarkdown"] = paths_found
            quality.append("UNREGISTERED_MARKDOWN: " + ", ".join(paths_found))
    if budget_omitted:
        quality.append("PROJECTION_LIMIT: candidates omitted by budget")
    if inventory is not None and not coverage["markdownRecords"]:
        if coverage["markdownFiles"]:
            quality.append(f"SEMANTIC_COVERAGE_GAP: Markdown configured, {coverage['markdownFiles']} file(s), 0 knowledge records; when editing reusable facts, mark the canonical section, do not mirror it into JSON")
        else:
            quality.append("SEMANTIC_COVERAGE_GAP: Markdown configured, no source files matched; check include patterns if documentation is expected")
    if not selected and prepared.mapping is not None:
        task_class = prepared.mapping.classify(query_scopes or facts["aliasScopesUsed"])
        unknown = sum(prepared.mapping.record(r).state == "UNKNOWN" for r in eligible_records)
        facts.update(taskClassification=task_class.state, unknownEligibleRecords=unknown)
        if eligible_records and (task_class.state == "UNKNOWN" or unknown):
            quality.append(f"CLASSIFICATION_GAP: task={task_class.state}, unknown eligible records={unknown}; not proof of irrelevance")
    if linkage["eligibleRecords"] and not linkage["linkedRecords"]:
        quality.append("KNOWLEDGE_LINKAGE_GAP: no eligible record has a supported source anchor or mapped component; improve links when using existing knowledge")
    if linkage.get("selectedWithoutKnownLinks"):
        ident = linkage["selectedWithoutKnownLinks"][0]
        quality.append("Linkage opportunity: knowledge:" + ident +
                       "; if used, link its canonical record to an implementation source you actually identify. No repository-wide classification needed.")
    if prepared.configured and (prepared.error or preference_error):
        quality.append("RETRIEVAL_CONFIGURATION: applicability unavailable; canonical fallback used")
    selected_by_id = {r["id"]: r for r in selected}
    direct_omitted = [item["record"]["id"] for item in candidates
                      if _protected_delivery(item) and item["record"]["id"] not in selected_by_id]
    partial_constraints = [item["record"]["id"] for item in candidates if _protected_delivery(item)
                           and selected_by_id.get(item["record"]["id"], {}).get("mode") == "cue"
                           and compact_status(item["record"]) != "bound"]
    delivered = {row["id"]: row for row in (*selected, *possibly_related)}
    admitted = {item["record"]["id"]: item["record"] for item in (*candidates, *related_candidates)}
    qualifier_omissions = [ident for ident, record in admitted.items() if _declares_qualifiers(record)
                           and (ident not in delivered or compact_status(record) == "stale")]
    unreviewed_cues = [ident for ident, row in delivered.items()
                       if row.get("kind") in {"decision", "requirement", "constraint"} and row.get("mode") != "full"
                       and row.get("compactStatus") != "bound"]
    payload["deliveryDiagnostics"] = {"full": sum(r["mode"] == "full" for r in selected),
                                      "cue": sum(r["mode"] == "cue" for r in selected),
                                      "undeliveredConstraints": direct_omitted,
                                      "partialConstraints": partial_constraints,
                                      "undeliveredDeclaredQualifiers": qualifier_omissions,
                                      "unreviewedCues": unreviewed_cues,
                                      "semanticCompleteness": "not-inferred"}
    if qualifier_omissions:
        quality.append("Declared qualifiers not delivered or stale; read exact canonical knowledge: " +
                       ", ".join(qualifier_omissions[:8]))
    if unreviewed_cues:
        quality.append("Unreviewed decision/requirement/constraint excerpts are incomplete; expand before relying on them (" +
                       str(len(unreviewed_cues)) + ").")
    if lexical is not None or preview or entry_catalogue:
        # Distinguish admission from final delivery. Bounded diagnostics for
        # the last projection, never included in the normal rendered cue.
        catalogue_ids = {row["id"] for row in catalogue}
        rows = []
        for item in sorted(scored_records, key=lambda x: (x["record"]["id"] not in admitted, x["record"]["id"])):
            ident = item["record"]["id"]
            row = {"id": ident, "outcome": "catalogue-only" if ident in catalogue_ids else outcomes.get(ident, "not-admitted"),
                   "score": round(float(item["score"]), 3)}
            direct = [reason for reason in item["reason"] if reason.startswith(("reference:", "path:markdown-source"))]
            if direct:
                row["directReferences"] = direct
            if lexical is not None:
                match = lexical.record(item["record"])
                row.update(lexicalAdmission=match.admission, lexicalReason=match.admission_reason,
                           exactIdentifier=bool(item.get("exactIdentifiers")))
            rows.append(row)
        facts["candidateOutcomes"] = rows[:MAX_OUTCOME_ROWS]
        facts["candidateOutcomesOmitted"] = max(0, len(rows) - MAX_OUTCOME_ROWS)
    if partial_constraints:
        quality.append("Applicable constraints delivered incompletely; expand exact content: " +
                       ", ".join(partial_constraints[:8]) + (f" (+{len(partial_constraints)-8})" if len(partial_constraints) > 8 else ""))
    if direct_omitted:
        quality.append("Applicable constraints not delivered: " + ", ".join(direct_omitted[:8]) +
                       (f" (+{len(direct_omitted)-8})" if len(direct_omitted) > 8 else ""))
    if quality:
        payload["knowledgeDiagnostics"] = quality
    if catalogue:
        payload["entryCatalogue"] = catalogue
        payload["entryCatalogueEstimatedTokens"] = catalogue_estimated
        payload["entryCatalogueOmitted"] = len(scored_records) - len(catalogue)
    if include_domains and not include_historical and selected:
        from .domain_cues import domain_cues
        payload["domainCues"] = domain_cues(root, selected, admitted, prepared.mapping,
                                           query=query if adapt_domains else "")
    if preview:
        payload["preview"] = True
        return payload
    if sanitation is not None:
        # Experimental report/preview, not a delivered canonical projection.
        # Do not publish it to the last-projection, usage or delta caches.
        from .context_sanitation import build_sanitation
        from .task_history import TaskHistoryError, pending_boundaries
        try:
            closeout = semantic_checkpoint(root) if state is not None else None
        except Exception:
            closeout = None
        try:
            pending_tasks = pending_boundaries(root, current_task_id=task_id)
        except TaskHistoryError:
            pending_tasks = None
        if sanitation.get("residency_root") is not None:
            sanitation = dict(sanitation)
            sanitation["residency_matches"] = {item["record"]["id"] for item in (*candidates, *related_candidates)}
        return build_sanitation(baseline=payload, records=records, lifecycle=lifecycle,
                                statuses=semantic_status, state=state, closeout=closeout,
                                pending_tasks=pending_tasks, mapping=prepared.mapping, **sanitation)
    runtime_warnings: list[str] = []
    # Aliases are optional delivery metadata, not canonical content or retention.
    if task_id:
        from .short_refs import issue
        from .projection_delta import fingerprint
        from .task_history import valid_id
        by_id = {r['id']: r for r in records}
        rows = [*selected, *possibly_related, *catalogue]
        refs = {row['id']: f"knowledge:{row['id']}@{fingerprint(by_id[row['id']])}"
                for row in rows if valid_id(row['id'])}
        try:
            aliases = issue(root, task_id, list(refs.values()))
            for row in rows:
                ref = refs.get(row['id'])
                if ref in aliases:
                    row['shortRef'] = aliases[ref]
                    row['revisionRef'] = ref
        except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
            runtime_warnings.append(f"short references unavailable: {str(exc)[:200]}")
    usage_warning = _record_usage(root, task_id=task_id, stage=selected_stage, selected=selected)
    if usage_warning:
        runtime_warnings.append(usage_warning)
    efficiency, efficiency_warning = _record_projection_efficiency(
        root,
        task_id=task_id,
        stage=selected_stage,
        payload=payload,
        primary=selected,
        related=possibly_related,
        primary_tokens=estimated,
        related_tokens=related_estimated,
    )
    if efficiency is not None:
        payload["efficiency"] = efficiency
    if entry_catalogue:
        streak = efficiency["emptyProjectionStreak"] if efficiency is not None else 0
        if streak >= 2:
            payload.setdefault("knowledgeDiagnostics", []).append(
                f"EMPTY_RETRIEVAL: {streak}{'+' if streak == 32 else ''} consecutive projections "
                "without primary or related matches.")
        if coverage.get("unregisteredMarkdown") or streak >= 2:
            reason = "unregistered-markdown" if coverage.get("unregisteredMarkdown") else facts.get("emptyPrimaryReason")
            action = {
                "unregistered-markdown": "Inspect markers. If authorized, add only canonical files to "
                    "knowledgeSources.markdown.include in agent-tools.json and run knowledge validate.",
                "no-records": "Check source coverage and include patterns with knowledge validate. "
                    "If no durable knowledge exists, skip tuning.",
                "no-lifecycle-eligible-records": "Check lifecycle and supersession. Do not revive stale rules.",
                "budget": "Inspect omitted IDs and budget. Expand relevant IDs directly before tuning.",
                "selection-filtered": "Check selection filters and scope before changing language settings.",
            }.get(reason, "Check task scope, source terminology and rejected matches before tuning aliases.")
            facts["agentDiagnosis"] = reason
            payload.setdefault("knowledgeDiagnostics", []).append(
                f"AGENT_DIAGNOSIS: {action} Expand instruction:config. If applicable, test before/after "
                "with config compare --current --stage start --query GOAL --watch ID and an unrelated control.")
    if efficiency_warning:
        runtime_warnings.append(efficiency_warning)
    if runtime_warnings:
        payload["runtimeWarnings"] = runtime_warnings
    atomic_json_write(last_projection_path(root), payload)
    record_shadow(
        root,
        report_path=last_projection_path(root).with_name("last-relevance-shadow.json"),
        projection=payload,
        records=eligible_records,
        candidates=legacy_candidates,
        related_candidates=legacy_related_candidates,
        prepared=prepared,
        legacy_selected=legacy_selected,
        legacy_related=legacy_related,
        preference_error=preference_error,
        preference_elapsed_ms=preference_elapsed_ms,
    )
    return payload


def current_context(root: Path, *, stage: str | None = None) -> dict[str, Any]:
    state = load_task_state(root)
    selected_stage = _normalize_stage(stage) if stage else derive_stage(root, state)
    return {
        "format": "agent-devtools-current-task-projection",
        "formatVersion": 1,
        "task": task_projection(root, state),
        "operational": operational_projection(root, stage=selected_stage, state=state),
    }


def why_selected(root: Path, knowledge_id: str) -> dict[str, Any]:
    path = last_projection_path(root)
    if not path.is_file():
        raise ContextProjectionError("no context projection exists; run context prepare first")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContextProjectionError(f"cannot read last context projection: {exc}") from exc
    item = next((row for row in payload.get("knowledge", []) if row.get("id") == knowledge_id), None)
    if item is None:
        item = next((row for row in payload.get("possiblyRelated", []) if row.get("id") == knowledge_id), None)
    outcome = next((row for row in (payload.get("retrievalDiagnostics") or {}).get("candidateOutcomes", [])
                    if row["id"] == knowledge_id), None)
    if item is None:
        if outcome is not None:
            return {"format": "agent-devtools-context-selection-explanation", "formatVersion": 1,
                    "id": knowledge_id, "stage": payload.get("stage"), "query": payload.get("query"),
                    "outcome": outcome, "score": outcome.get("score"), "reason": [outcome["outcome"]],
                    "mode": "not-delivered", "expandRef": f"knowledge:{knowledge_id}"}
        raise ContextProjectionError(f"knowledge record was not selected or observed by the last context projection: {knowledge_id}")
    return {
        "format": "agent-devtools-context-selection-explanation",
        "formatVersion": 1,
        "id": knowledge_id,
        "stage": payload.get("stage"),
        "query": payload.get("query"),
        "score": item.get("score"),
        "reason": list(item.get("reason", [])),
        "mode": item.get("mode"),
        **({"outcome": outcome} if outcome else {}),
        "expandRef": item.get("expandRef"),
    }


def expand_context(root: Path, reference: str) -> dict[str, Any]:
    value = str(reference or "").strip()
    if value.startswith("instruction:"):
        from ..instructions import expand
        try:
            return expand(value)
        except ValueError as exc:
            raise ContextProjectionError(str(exc)) from exc
    from .short_refs import resolve
    try:
        value = resolve(root, value)
    except ValueError as exc:
        raise ContextProjectionError(str(exc)) from exc
    if value.startswith("knowledge:"):
        value = value.split(":", 1)[1]
    if not value:
        raise ContextProjectionError("context expand requires a knowledge id or knowledge:<id> reference")
    from .task_history import valid_digest
    if "@" in value and valid_digest(value.rsplit("@", 1)[1]):
        from .context_units import resolve_unit
        try:
            resolved = resolve_unit(root, "knowledge:" + value, include_content=True)
        except ValueError as exc:
            raise ContextProjectionError(str(exc)) from exc
        if resolved["status"] != "ok":
            raise ContextProjectionError("exact knowledge revision unavailable: " + resolved["status"])
        return {"format": "agent-devtools-knowledge-explanation", "formatVersion": 1,
                "record": resolved["content"], "effectiveLifecycleStatus": resolved["validity"],
                "reference": resolved["reference"], "source": resolved.get("sourceLocator"),
                "scope": resolved.get("scope", []),
                "evidenceRefs": resolved["content"].get("evidenceRefs", [])}
    from .knowledge import KnowledgeError
    try:
        return explain(root, value)
    except KnowledgeError as exc:
        raise ContextProjectionError(str(exc)) from exc
