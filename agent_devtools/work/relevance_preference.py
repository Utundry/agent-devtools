"""Optional relevance preference over already eligible legacy candidates.

No hard gate: all prior candidates, including UNKNOWN, remain available.
The original score and order are preserved within equal preference classes.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable

from .relevance_shadow import ScopeMapping, relation


@dataclass(frozen=True)
class PreparedRelevance:
    mapping: ScopeMapping | None = None
    error: str | None = None
    configured: bool = False
    elapsed_ms: float = 0.0


def prepare_relevance(root: Path) -> PreparedRelevance:
    started = perf_counter()
    configured = False
    try:
        from agent_devtools.check.config import load_check_config
        from agent_devtools.check.policy import load_policy
        policy = load_policy(load_check_config(root).policy_path)
        raw = policy.knowledge_relevance
        if raw is None:
            return PreparedRelevance(elapsed_ms=(perf_counter() - started) * 1000)
        configured = True
        mapping = ScopeMapping(policy, raw)
        return PreparedRelevance(mapping, configured=True, elapsed_ms=(perf_counter() - started) * 1000)
    except Exception as exc:
        # Experimental configuration may never disable canonical retrieval.
        return PreparedRelevance(error=f"{type(exc).__name__}: {exc}", configured=configured,
                                 elapsed_ms=(perf_counter() - started) * 1000)


def prefer_candidates(mapping: ScopeMapping, scopes: Iterable[str],
                      candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only a secondary sort on equal legacy score; never drop candidates."""
    from .relevance_index import RelevanceIndex
    task = mapping.classify(scopes)
    if task.state != "SCOPED":
        return list(candidates)
    expanded = mapping.expand(task)
    index = RelevanceIndex(mapping)

    def key(item: dict[str, Any]) -> tuple[float, int, str]:
        record = item["record"]
        value = index.record(record)
        match = relation(task, value)
        # Keep GLOBAL/UNKNOWN and directly matching records together; ambiguous
        # legacy data must not be disadvantaged by the optional tie breaker.
        rank = 0 if match in {"global", "unknown", "direct"} else 1 if expanded & value.mask else 2
        return (-float(item["score"]), rank, str(record["id"]))

    return sorted(candidates, key=key)


def path_hints(mapping: ScopeMapping, paths: Iterable[str]) -> dict[str, Any]:
    """Independent, non-authoritative classification of explicit task paths."""
    mask, by_file = mapping.policy.classify(paths)
    return {"features": list(mapping.policy.names_for_mask(mask)),
            "byFile": {k: list(v) for k, v in sorted(by_file.items())},
            "usedForSelection": False}
