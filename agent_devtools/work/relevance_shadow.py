"""Optional, non-authoritative relevance experiment over the CheckPolicy registry."""
from __future__ import annotations

import hashlib
import re
import unicodedata
import json
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any, Callable, Iterable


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
        if set(raw) - {"version", "scopeMap", "dependencyDepth", "persistIndex", "selectionMode", "queryAliases"}:
            raise ShadowConfigError("unknown knowledgeRelevance field")
        self.dependency_depth = raw.get("dependencyDepth", 1)
        if type(self.dependency_depth) is not int or not 0 <= self.dependency_depth <= 3:
            raise ShadowConfigError("dependencyDepth must be an integer from 0 to 3")
        self.selection_mode = raw.get("selectionMode", "shadow")
        if self.selection_mode not in ("shadow", "prefer", "applicable"):
            raise ShadowConfigError("selectionMode must be shadow, prefer or applicable")
        self.persist_index = raw.get("persistIndex", False)
        if type(self.persist_index) is not bool:
            raise ShadowConfigError("persistIndex must be a boolean")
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
        aliases = raw.get("queryAliases", {})
        if not isinstance(aliases, dict) or len(aliases) > 256:
            raise ShadowConfigError("knowledgeRelevance.queryAliases must be an object with at most 256 phrases")
        self.query_aliases: dict[tuple[str, ...], tuple[str, ...]] = {}
        for phrase, scopes in aliases.items():
            words = self._query_words(phrase) if isinstance(phrase, str) else ()
            if (not words or len(words) > 8 or len(phrase) > 128 or words in self.query_aliases
                    or not isinstance(scopes, list) or not scopes or len(scopes) > 16
                    or any(not isinstance(scope, str) or self.classify([scope]).state != "SCOPED" for scope in scopes)):
                raise ShadowConfigError(f"invalid or duplicate query alias: {phrase!r}")
            self.query_aliases[words] = tuple(sorted({_scope(scope) for scope in scopes}))
        self.fingerprint = hashlib.sha256(json.dumps({
            "version": 1,
            "featureBits": policy.feature_bits,
            "affects": {k: sorted(v) for k, v in policy.features.items()},
            "scopeMap": canonical,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    @staticmethod
    def _query_words(value: str) -> tuple[str, ...]:
        return tuple(re.findall(r"[^\W_]+", unicodedata.normalize("NFC", value).casefold()))

    def match_query_aliases(self, query: str, *, language=None) -> list[dict[str, Any]]:
        # Exact token sequences remain authoritative. With an explicit profile,
        # light morphology adds a fallback only for unambiguous declarations.
        words = self._query_words(query)
        exact = [{"phrase": " ".join(phrase), "scopes": list(scopes)}
                 for phrase, scopes in sorted(self.query_aliases.items())
                 if any(words[i:i + len(phrase)] == phrase for i in range(len(words) - len(phrase) + 1))]
        if exact or language is None or language.morphology != "light":
            return exact
        normalized = language.phrase(query)
        grouped = {}
        for phrase, scopes in sorted(self.query_aliases.items()):
            key = language.phrase(" ".join(phrase))
            grouped.setdefault(key, []).append((phrase, scopes))
        result = []
        for key, entries in sorted(grouped.items()):
            if not key or len({scopes for _, scopes in entries}) != 1:
                continue
            if any(normalized[i:i + len(key)] == key for i in range(len(normalized) - len(key) + 1)):
                phrase, scopes = entries[0]
                result.append({"phrase": " ".join(phrase), "scopes": list(scopes), "match": "normalized"})
        return result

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

    @staticmethod
    def record_scopes(record: dict[str, Any]) -> Any:
        return record.get("scope") or [record.get("subject") or ""]

    def record(self, record: dict[str, Any]) -> Classification:
        scopes = self.record_scopes(record)
        if not isinstance(scopes, (list, tuple)):
            return Classification(0, "UNKNOWN", ("<invalid-scope>",))
        return self.classify(scopes)

    def expand(self, task: Classification) -> int:
        """Bounded forward impact preference; never use CheckPolicy.expand here."""
        if task.state != "SCOPED":
            return task.mask
        visited = frontier = task.mask
        for _ in range(self.dependency_depth):
            next_mask = 0
            for name in self.policy.names_for_mask(frontier, include_reserved=False):
                next_mask |= self.policy.mask_for(self.policy.features[name])
            frontier = next_mask & ~visited
            if not frontier:
                break
            visited |= frontier
        return visited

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
    classify_record: Callable[[dict[str, Any]], Classification] | None = None,
) -> dict[str, Any]:
    task = mapping.classify(scopes)
    expanded_mask = mapping.expand(task)
    classify_record = classify_record or mapping.record
    from .scope_provenance import scope_origin
    origins: dict[str, int] = {}
    states = dict.fromkeys(("SCOPED", "GLOBAL", "UNKNOWN"), 0)
    relations = dict.fromkeys(("direct", "global", "unknown", "disjoint"), 0)
    expanded_relations = dict.fromkeys(("direct", "indirect", "global", "unknown", "disjoint"), 0)
    disjoint, extra, unknown, indirect = set(), set(), set(), set()
    for record in records:
        record_id = str(record["id"])
        origin = scope_origin(record)
        origins[origin] = origins.get(origin, 0) + 1
        classification = classify_record(record)
        result = relation(task, classification)
        states[classification.state] += 1
        relations[result] += 1
        expanded_result = result
        if result == "disjoint" and expanded_mask & classification.mask:
            expanded_result = "indirect"
            indirect.add(record_id)
        expanded_relations[expanded_result] += 1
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
        "scopeOrigins": dict(sorted(origins.items())),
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
        # Preserve R1 direct-only fields; expose expanded semantics separately.
        "dependencyDepth": mapping.dependency_depth,
        "expandedTaskFeatures": list(mapping.policy.names_for_mask(expanded_mask, include_reserved=False)),
        "expandedTaskMaskHex": hex(expanded_mask),
        "expandedRelations": expanded_relations,
        "indirectIds": sorted(indirect),
        "indirectLegacySelectedIds": sorted(indirect & selected_ids),
        "expandedDisjointIds": sorted(disjoint - indirect),
        "expandedDisjointLegacySelectedIds": sorted((disjoint - indirect) & selected_ids),
        "expandedDisjointLegacySelectedRelatedIds": sorted((disjoint - indirect) & selected_related_ids),
        "expandedAdditionalComponentMatchIds": sorted(extra | (indirect - candidate_ids - related_ids)),
    }


def record_shadow(
    root: Path,
    *,
    report_path: Path,
    projection: dict[str, Any],
    records: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    related_candidates: list[dict[str, Any]],
    prepared: Any = None,
    legacy_selected: list[dict[str, Any]] | None = None,
    legacy_related: list[dict[str, Any]] | None = None,
    preference_error: str | None = None,
    preference_elapsed_ms: float = 0.0,
) -> None:
    """Best effort diagnostic sidecar; no influence on the canonical projection."""
    from agent_devtools.core.io import atomic_json_write
    from .relevance_preference import prepare_relevance, path_hints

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
    prepare_ms = prepared.elapsed_ms if prepared is not None else 0.0
    try:
        prepared = prepared if prepared is not None else prepare_relevance(root)
        configured = prepared.configured
        if prepared.error:
            raise ShadowConfigError(prepared.error)
        mapping = prepared.mapping
        if mapping is None:
            if not report_path.exists():
                return
            report["status"] = "disabled"
        else:
            configured = True
            from .relevance_index import RelevanceIndex, ShadowState

            state = ShadowState.load(report_path.with_name("relevance-shadow-state.json"))
            index = RelevanceIndex(mapping, state.cache if mapping.persist_index else None)
            report["queryAliasHints"] = (projection.get("retrievalDiagnostics") or {}).get("aliasMatches", [])
            report["aliasScopesUsed"] = (projection.get("retrievalDiagnostics") or {}).get("aliasScopesUsed", [])
            report.update(compare_projection(
                mapping,
                scopes=projection.get("scope", []),
                records=records,
                candidate_ids={str(item["record"]["id"]) for item in candidates},
                related_ids={str(item["record"]["id"]) for item in related_candidates},
                selected_ids={str(item["id"]) for item in (legacy_selected if legacy_selected is not None else projection["knowledge"])},
                selected_related_ids={str(item["id"]) for item in (legacy_related if legacy_related is not None else projection["possiblyRelated"])},
                classify_record=index.record,
            ))
            actual = projection["knowledge"]
            baseline = legacy_selected if legacy_selected is not None else actual
            baseline_ids = {str(item["id"]) for item in baseline}
            actual_ids = {str(item["id"]) for item in actual}
            report.update(mode=mapping.selection_mode, selectionMode=mapping.selection_mode,
                          changesRetrieval=(baseline != actual or (legacy_related is not None
                                            and legacy_related != projection["possiblyRelated"])),
                          actualSelectedIds=[str(item["id"]) for item in actual],
                          displacedLegacySelectedIds=sorted(baseline_ids - actual_ids),
                          addedSelectedIds=sorted(actual_ids - baseline_ids),
                          preferenceError=preference_error,
                          prepareMs=round(prepared.elapsed_ms, 3),
                          preferenceMs=round(preference_elapsed_ms, 3))
            if mapping.selection_mode == "applicable":
                report["actualSelectedRelatedIds"] = [str(item["id"]) for item in projection["possiblyRelated"]]
            if projection.get("paths"):
                report["pathHints"] = path_hints(mapping, projection["paths"])
            report["status"] = "ok"
            report["index"] = {**index.metrics(), "persistent": mapping.persist_index}
            report["elapsedMs"] = round(prepare_ms + preference_elapsed_ms + (perf_counter() - started) * 1000, 3)
            state_started = perf_counter()
            try:
                state.save(index.snapshot() if mapping.persist_index else None, report)
                report["stateWriteStatus"] = "ok"
            except OSError:
                report["stateWriteStatus"] = "unavailable"
            report["stateWriteMs"] = round((perf_counter() - state_started) * 1000, 3)
    except Exception as exc:
        # An absent policy is ordinary for research-only projects. A stale report
        # must not look current after a disabled/broken experiment.
        if not configured and not report_path.exists():
            return
        report.update(status="unavailable", error=f"{type(exc).__name__}: {exc}")
    report.setdefault("elapsedMs", round(prepare_ms + preference_elapsed_ms + (perf_counter() - started) * 1000, 3))
    try:
        atomic_json_write(report_path, report)
    except OSError:
        # Optional diagnostics must never prevent successful legacy retrieval.
        pass
