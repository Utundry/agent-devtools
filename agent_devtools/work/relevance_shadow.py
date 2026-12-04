"""Optional, non-authoritative relevance experiment over the CheckPolicy registry."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable


class ShadowConfigError(ValueError):
    pass


def _scope(value: str) -> str:
    return value.strip().replace("\\", "/").strip("/").casefold()


@dataclass(frozen=True)
class Classification:
    mask: int
    state: str
    unmapped: tuple[str, ...] = ()


class ScopeMapping:
    """Compile human-readable prefixes to the existing policy's ephemeral bits.

    This is deliberately separate from CheckPolicy's selection semantics: scope
    hints never become evidence of exhaustive applicability.
    """

    def __init__(self, policy: Any, raw: Any):
        if not isinstance(raw, dict) or type(raw.get("version")) is not int or raw["version"] != 1:
            raise ShadowConfigError("knowledgeRelevance requires version=1")
        if set(raw) - {"version", "scopeMap"}:
            raise ShadowConfigError("unknown knowledgeRelevance field")
        rules = raw.get("scopeMap")
        if not isinstance(rules, dict):
            raise ShadowConfigError("knowledgeRelevance.scopeMap must be an object")
        self.policy = policy
        self.rules: dict[str, int] = {}
        canonical: dict[str, list[str]] = {}
        for prefix, features in rules.items():
            key = _scope(prefix) if isinstance(prefix, str) else ""
            if (not key or key in {"global", "unknown", "project"} or key in canonical
                    or any(not part or part in {".", ".."} for part in key.split("/"))):
                raise ShadowConfigError(f"invalid or duplicate scope prefix: {prefix!r}")
            if (not isinstance(features, list) or not features
                    or any(not isinstance(f, str) or f not in policy.features for f in features)
                    or len(set(features)) != len(features)):
                raise ShadowConfigError(f"invalid feature list for scope {prefix!r}")
            canonical[key] = sorted(features)
            self.rules[key] = policy.mask_for(features)
        self.fingerprint = hashlib.sha256(json.dumps({
            "version": 1,
            "featureBits": policy.feature_bits,
            "affects": {k: sorted(v) for k, v in policy.features.items()},
            "scopeMap": canonical,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def classify(self, scopes: Iterable[str]) -> Classification:
        mask = 0
        unmapped: set[str] = set()
        global_scope = False
        seen = False
        for raw in scopes:
            seen = True
            if not isinstance(raw, str):
                unmapped.add("<invalid-scope>")
                continue
            key = _scope(raw)
            if key in {"global", "project"}:
                global_scope = True
                continue
            # Explicit, segment-boundary prefixes; longest declaration wins.
            # Exact feature IDs are also accepted, but no fuzzy matching.
            probe = key
            while probe and probe not in self.rules:
                probe = probe.rpartition("/")[0]
            if probe:
                mask |= self.rules[probe]
            elif key in self.policy.features:
                mask |= self.policy.mask_for((key,))
            else:
                unmapped.add(key or "<empty-scope>")
        state = "GLOBAL" if global_scope else "UNKNOWN" if unmapped or not seen or not mask else "SCOPED"
        return Classification(mask, state, tuple(sorted(unmapped)))

    def record(self, record: dict[str, Any]) -> Classification:
        scopes = record.get("scope") or [record.get("subject") or ""]
        if not isinstance(scopes, (list, tuple)):
            return Classification(0, "UNKNOWN", ("<invalid-scope>",))
        return self.classify(scopes)

    def describe(self, value: Classification) -> dict[str, Any]:
        return {
            "state": value.state,
            "features": list(self.policy.names_for_mask(value.mask, include_reserved=False)),
            "maskHex": hex(value.mask),
            "unmapped": list(value.unmapped),
        }


def relation(task: Classification, record: Classification) -> str:
    if task.state == "GLOBAL" or record.state == "GLOBAL":
        return "global"
    if task.state != "SCOPED" or record.state != "SCOPED":
        return "unknown"
    return "direct" if task.mask & record.mask else "disjoint"


def compare_projection(
    mapping: ScopeMapping,
    *,
    scopes: Iterable[str],
    records: Iterable[dict[str, Any]],
    candidate_ids: set[str],
    related_ids: set[str],
    selected_ids: set[str],
    selected_related_ids: set[str],
) -> dict[str, Any]:
    task = mapping.classify(scopes)
    states = dict.fromkeys(("SCOPED", "GLOBAL", "UNKNOWN"), 0)
    relations = dict.fromkeys(("direct", "global", "unknown", "disjoint"), 0)
    disjoint, extra, unknown = set(), set(), set()
    for record in records:
        record_id = str(record["id"])
        classification = mapping.record(record)
        result = relation(task, classification)
        states[classification.state] += 1
        relations[result] += 1
        if result == "disjoint":
            disjoint.add(record_id)
        elif result == "unknown":
            unknown.add(record_id)
        elif record_id not in candidate_ids and record_id not in related_ids:
            extra.add(record_id)
    # These are hypothetical comparisons, never changes to retrieval. An extra
    # component match is not proof of semantic relevance; a disjoint record
    # can still be important (anchors, cross-cutting invariant, prior task).
    return {
        "registryFingerprint": mapping.fingerprint,
        "taskScope": mapping.describe(task),
        "eligibleRecords": sum(states.values()),
        "recordStates": states,
        "relations": relations,
        "legacyCandidateCount": len(candidate_ids),
        "legacyRelatedCandidateCount": len(related_ids),
        "legacySelectedCount": len(selected_ids),
        "legacySelectedRelatedCount": len(selected_related_ids),
        "disjointIds": sorted(disjoint),
        "disjointLegacyCandidateIds": sorted(disjoint & candidate_ids),
        "disjointLegacyRelatedIds": sorted(disjoint & related_ids),
        "disjointLegacySelectedIds": sorted(disjoint & selected_ids),
        "disjointLegacySelectedRelatedIds": sorted(disjoint & selected_related_ids),
        "additionalComponentMatchIds": sorted(extra),
        "unknownLegacySelectedIds": sorted(unknown & selected_ids),
    }


def record_shadow(
    root: Path,
    *,
    report_path: Path,
    projection: dict[str, Any],
    records: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    related_candidates: list[dict[str, Any]],
) -> None:
    """Best effort diagnostic sidecar; no influence on the canonical projection."""
    from agent_devtools.check.config import load_check_config
    from agent_devtools.check.policy import load_policy
    from agent_devtools.core.io import atomic_json_write

    started = perf_counter()
    report: dict[str, Any] = {
        "format": "agent-devtools-relevance-shadow",
        "formatVersion": 1,
        "mode": "shadow",
        "changesRetrieval": False,
        "taskId": projection.get("task", {}).get("taskId"),
        "projectionId": (projection.get("efficiency") or {}).get("projectionId"),
        "stage": projection.get("stage"),
        "scope": projection.get("scope", []),
        "paths": projection.get("paths", []),
    }
    configured = False
    try:
        config = load_check_config(root)
        policy = load_policy(config.policy_path)
        raw = policy.knowledge_relevance
        if raw is None:
            if not report_path.exists():
                return
            report["status"] = "disabled"
        else:
            configured = True
            mapping = ScopeMapping(policy, raw)
            report.update(compare_projection(
                mapping,
                scopes=projection.get("scope", []),
                records=records,
                candidate_ids={str(item["record"]["id"]) for item in candidates},
                related_ids={str(item["record"]["id"]) for item in related_candidates},
                selected_ids={str(item["id"]) for item in projection["knowledge"]},
                selected_related_ids={str(item["id"]) for item in projection["possiblyRelated"]},
            ))
            report["status"] = "ok"
    except Exception as exc:
        # An absent policy is ordinary for research-only projects. A stale report
        # must not look current after a disabled/broken experiment.
        if not configured and not report_path.exists():
            return
        report.update(status="unavailable", error=f"{type(exc).__name__}: {exc}")
    report["elapsedMs"] = round((perf_counter() - started) * 1000, 3)
    try:
        atomic_json_write(report_path, report)
    except OSError:
        # Optional diagnostics must never prevent successful legacy retrieval.
        pass
