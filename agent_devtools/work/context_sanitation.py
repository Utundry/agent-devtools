"""Opt-in working-set experiment. Never edits the journal, knowledge or host history."""
from __future__ import annotations

from copy import deepcopy
from itertools import chain
import json
from pathlib import Path
from typing import Any, Iterable

from .agent_context_view import agent_view
from .context_units import parse_reference
from .knowledge_compact import qualifiers
from .projection_delta import fingerprint

PROTECTED_KINDS = {"decision", "requirement", "constraint", "open_question", "assumption"}
MAX_DEFER = 32
ADVISORY_LIMIT = 20
ACTIVE_STATUS = {
    "decision": {"active"}, "requirement": {"active"}, "constraint": {"active"}, "open_question": {"open"},
    "assumption": {"active", "confirmed"}, "finding": {"open", "confirmed"},
    "evidence": {"active"}, "source": {"active"},
}


def _volume(value: Any) -> dict[str, int]:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {"characters": len(text), "utf8Bytes": len(text.encode("utf-8")),
            "estimatedTokens": (len(text) + 3) // 4}


def _reference(record: dict[str, Any]) -> str:
    ref = f"knowledge:{record['id']}@{fingerprint(record)}"
    parse_reference(ref)
    return ref


def _source_task(record: dict[str, Any]) -> str:
    return str((record.get("sourceSession") or {}).get("taskId") or "")


def _is_active(record: dict[str, Any], lifecycle: dict[str, str], statuses: dict[str, str]) -> bool:
    ident = record["id"]
    return (lifecycle.get(ident) == "active"
            and statuses.get(ident) in ACTIVE_STATUS.get(record.get("kind"), set()))


def _protected_row(record: dict[str, Any], status: str, reason: str) -> dict[str, Any]:
    return {"id": record["id"], "kind": record["kind"], "subject": record["subject"],
            "statement": record["statement"], "scope": list(record.get("scope", [])),
            "confidence": record.get("confidence"), "semanticStatus": status,
            "protectionReason": reason, "reference": _reference(record),
            "evidenceRefs": list(record.get("evidenceRefs", [])),
            "sourceRefs": list(record.get("sourceRefs", [])), **qualifiers(record)}


def _mask_relation(mapping: Any, query_scope: list[str], record: dict[str, Any]) -> str:
    if mapping is None:
        return "unknown"
    try:
        task = mapping.classify(query_scope)
        other = mapping.record(record)
        if "GLOBAL" in (task.state, other.state):
            return "global"
        if task.state != "SCOPED" or other.state != "SCOPED":
            return "unknown"
        if task.mask & other.mask:
            return "direct"
        return "indirect" if mapping.expand(task) & other.mask else "disjoint"
    except (ValueError, TypeError, KeyError, AttributeError):
        return "unknown"


def build_sanitation(*, baseline: dict[str, Any], records: list[dict[str, Any]],
                     lifecycle: dict[str, str], statuses: dict[str, str],
                     state: dict[str, Any] | None, closeout: dict[str, Any] | None,
                     pending_tasks: list[dict[str, Any]] | None,
                     mapping: Any = None, protected_budget: int = 4000,
                     defer: Iterable[str] = (), include_preview: bool = False,
                     residency_root: Path | None = None,
                     residency_matches: set[str] | None = None,
                     layered: bool = False, reserve_manifest: str | None = None) -> dict[str, Any]:
    """Use the SAME loaded record snapshot as canonical retrieval; no cache evidence.

    This is deliberately not a replacement context projection. Mask mismatch only
    produces a cue. Explicit exact-revision deferrals are restricted to ordinary
    confirmed findings; everything else in the legacy selection is retained.
    """
    result: dict[str, Any] = {"format": "agent-devtools-context-sanitation", "formatVersion": 1,
                             "mode": "preview" if include_preview else "shadow",
                             "status": "blocked", "changesRetrieval": False,
                             "changesHostContext": False, "actualModelTokens": None}
    errors: list[str] = []
    if type(protected_budget) is not int or protected_budget < 128:
        errors.append("protected budget must be at least 128 approximate tokens")
    if residency_root is not None and (not include_preview or defer):
        errors.append("retained residency requires preview and cannot be combined with legacy deferrals")
    if residency_root is not None and not isinstance(residency_matches, set):
        errors.append("retained residency requires complete pre-budget retrieval match identities")
    if (layered or reserve_manifest is not None) and (residency_root is None or not include_preview or not layered):
        errors.append("layered working set requires retained residency preview")
    if reserve_manifest is not None:
        from .task_history import valid_digest
        if not valid_digest(reserve_manifest):
            errors.append("reserve manifest requires the exact SHA256 from a layered preview")
    view = agent_view(baseline)
    task_id = view["taskId"]
    if not task_id or not isinstance(state, dict) or state.get("taskId") != task_id:
        errors.append("no matching current task; use ordinary context recovery")
    if not isinstance(closeout, dict) or closeout.get("taskId") != task_id or not isinstance(closeout.get("requiredPromotions"), list):
        errors.append("semantic closeout unavailable; protection coverage cannot be assessed")
    if not isinstance(pending_tasks, list):
        errors.append("task-boundary history unavailable; archived obligations cannot be assessed")
    if errors:
        return {**result, "errors": errors}

    index = {r["id"]: r for r in records}
    if len(index) != len(records):
        return {**result, "errors": ["duplicate source knowledge identity"]}
    active = {i: r for i, r in index.items() if _is_active(r, lifecycle, statuses)}
    protected: dict[str, dict[str, Any]] = {}
    # Explicit, typed references only. Never infer dependency from similar words.
    linked: set[str] = set()
    references = (raw for record in active.values()
                  for raw in (*record.get("evidenceRefs", []), *record.get("sourceRefs", [])))
    for raw in chain(references, state.get("evidence", []),
                     *(item.get("evidence", []) for item in pending_tasks)):
        if isinstance(raw, str) and raw in active:
            linked.add(raw)
        elif isinstance(raw, str) and raw.startswith("knowledge:"):
            try:
                _, ids, _ = parse_reference(raw)
            except ValueError:
                continue
            linked.add(ids[0])
    # Conservative pilot: global protection of these kinds until applicability
    # can be established authoritatively. No scope/score/budget ranking here.
    for ident, record in active.items():
        reason = None
        if record["kind"] in PROTECTED_KINDS:
            reason = "active-semantic-invariant"
        elif _source_task(record) == task_id:
            reason = "current-task-source"
        elif qualifiers(record):
            reason = "authored-constraints-or-exceptions"
        elif ident in linked:
            reason = "explicit-source-or-evidence-reference"
        if reason:
            try:
                protected[ident] = _protected_row(record, statuses[ident], reason)
            except (ValueError, TypeError, KeyError) as exc:
                errors.append(f"cannot bind protected record {ident}: {exc}")
    # Keep task and operational information in full, including alignment and
    # pending semantic promotions not ordinarily visible in the compact view.
    candidate = deepcopy(view)
    for key in ("status", "taskAlignment", "completionReview", "summary", "verification"):
        if key in state:
            candidate["task"][key] = deepcopy(state[key])
    candidate["operational"]["requiredPromotions"] = deepcopy(closeout["requiredPromotions"])
    reserve_ids: set[str] = set()
    if residency_root is not None:
        from .context_residency import ResidencyError, plan_residency
        try:
            placement = plan_residency(residency_root, protected=protected, active=active,
                                       baseline=baseline, state=state, pending_tasks=pending_tasks,
                                       linked=linked, mapping=mapping, matched_ids=residency_matches)
        except (ResidencyError, ValueError, TypeError) as exc:
            return {**result, "errors": [f"retained residency unavailable: {exc}"]}
        for ident, revocation in placement["revokedAttestations"].items():
            protected[ident]["scopeAttestation"] = "revoked"
            protected[ident]["applicabilityRevocation"] = revocation
        reserve_ids = {parse_reference(row["reference"])[1][0] for row in placement["reserve"]}
        candidate["protectedReserve"] = placement["reserve"]
        candidate["restoreWhen"] = placement["restoreWhen"]
        result["residency"] = {"basis": placement["basis"], "protectedDeferred": len(reserve_ids),
                               "protectedResident": len(protected) - len(reserve_ids),
                               "retainedButResident": placement["retainedResident"],
                               "changesHostContext": False}
    candidate["protectedKnowledge"] = [protected[i] for i in sorted(set(protected) - reserve_ids)]
    candidate["pendingTaskBoundaries"] = deepcopy(pending_tasks)
    manifest = None
    if layered:
        from .context_residency import layer_working_set
        manifest = layer_working_set(candidate, active=active, state=state, pending_tasks=pending_tasks,
                                     linked=linked, mapping=mapping)
        # An on-demand manifest request must reproduce prospective targets and
        # budgets, rather than silently reverting to the old current task scope.
        from shlex import join
        flags = [f"--scope={value}" for value in baseline.get("scope", []) if value not in state.get("scope", [])]
        flags.extend(f"--path={value}" for value in baseline.get("paths", []) if value not in state.get("changedFiles", []))
        if baseline.get("budget", 1400) != 1400:
            flags.append(f"--budget={baseline['budget']}")
        if protected_budget != 4000:
            flags.append(f"--protected-budget={protected_budget}")
        if flags:
            candidate["reserveSummary"]["manifestCommand"] += " " + join(flags)
        if reserve_manifest is not None and fingerprint(manifest) != reserve_manifest:
            errors.append("reserve manifest changed; rebuild layered preview before retrieving it")
        result["residency"]["manifestFingerprint"] = fingerprint(manifest)
        result["residency"]["manifestVolume"] = _volume(manifest)
        result["residency"]["pinnedResident"] = len(candidate["pinnedKnowledge"])
        result["residency"]["scopedResident"] = len(candidate["protectedKnowledge"])
    protected_volume = _volume({k: candidate[k] for k in ("task", "operational", "protectedKnowledge", "pendingTaskBoundaries", "protectedReserve", "restoreWhen", "pinnedKnowledge", "reserveSummary", "levels") if k in candidate})
    result["protected"] = {"records": len(protected), "volume": protected_volume,
                           "budget": protected_budget, "overflow": protected_volume["estimatedTokens"] > protected_budget,
                           "unrepresentedRequiredEvents": len(closeout["requiredPromotions"]),
                           "pendingTaskBoundaries": len(pending_tasks)}
    if result["protected"]["overflow"]:
        errors.append("protected context exceeds budget; consolidate explicitly or increase protected budget; nothing truncated")

    rows = {r["id"]: r for name in ("knowledge", "possiblyRelated") for r in view[name]}
    # Only explicit deferral of ordinary confirmed findings. Do not treat source
    # references, evidence, unknown scope or lifecycle as permission to erase.
    eligible: dict[str, str] = {}
    advisory: list[dict[str, str]] = []
    for ident in sorted(rows):
        record = active.get(ident)
        if record is None:
            errors.append(f"selected knowledge {ident} lacks a current validated source")
            continue
        if (ident in protected or record["kind"] != "finding" or statuses[ident] != "confirmed"
                or record.get("evidenceRefs") or record.get("sourceRefs")):
            continue
        try:
            ref = _reference(record)
        except (ValueError, TypeError):
            continue
        eligible[ident] = ref
        if _mask_relation(mapping, baseline.get("scope", []), record) == "disjoint":
            advisory.append({"reference": ref, "reason": "component-disjoint-hint", "recovery": "validated-source-snapshot"})
    requested = list(dict.fromkeys(defer))
    if len(requested) > MAX_DEFER:
        errors.append(f"at most {MAX_DEFER} explicit deferrals per preview")
    if requested and not include_preview:
        errors.append("explicit deferral requires preview mode")
    deferred: dict[str, str] = {}
    for ref in requested[:MAX_DEFER]:
        try:
            kind, ids, digest = parse_reference(ref)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if kind != "knowledge" or digest is None or eligible.get(ids[0]) != ref:
            errors.append(f"deferral rejected: {ref} (not eligible or revision mismatch)")
            continue
        deferred[ids[0]] = ref
    result["advisory"] = {"count": len(advisory), "candidates": advisory[:ADVISORY_LIMIT],
                          "omitted": max(0, len(advisory) - ADVISORY_LIMIT),
                          "explicitlyDeferrable": len(eligible)}
    for name in ("knowledge", "possiblyRelated"):
        candidate[name] = [row for row in candidate[name] if row["id"] not in protected and row["id"] not in deferred]
    candidate["deferredReferences"] = sorted(deferred.values())
    if not layered:
        candidate["format"] = "agent-devtools-sanitized-working-set-preview"
    candidate["formatVersion"] = 1
    retained = (set(protected) - reserve_ids) | {row["id"] for name in ("knowledge", "possiblyRelated") for row in candidate[name]}
    missing = set(rows) - retained - set(deferred) - reserve_ids
    if missing:
        errors.append("unaccounted selection losses: " + ", ".join(sorted(missing)))
    before, after = _volume(view), _volume(candidate)
    result.update(counts={"baselineSelected": len(rows), "protectedAdded": len(set(protected) - reserve_ids - set(rows)),
                          "retainedBaseline": len(set(rows) & retained), "explicitlyDeferred": len(deferred),
                          "unaccountedLosses": len(missing)},
                  volumes={"baselineAgentViewJson": before, "candidateWorkingSetJson": after,
                           "utf8BytesSaved": before["utf8Bytes"] - after["utf8Bytes"]},
                  measurementBasis="compact-json-not-actual-model-tokens",
                  recoveryBasis=("retained-local-exact-revisions-not-backup-or-host-delivery" if residency_root is not None
                                 else "same-validated-record-snapshot-not-future-retention"))
    if errors:
        return {**result, "errors": errors}
    result["status"] = "ok"
    if include_preview:
        result["preview"] = candidate
    if reserve_manifest is not None:
        result["reserveManifest"] = manifest
    return result
