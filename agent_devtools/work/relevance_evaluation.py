"""Explicit labeled comparison of two context projections; no semantic oracle."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .projection_delta import _bytes, _items, _valid, apply_delta, build_delta, fingerprint

LABELS = ("requiredPrimaryIds", "requiredRelatedIds", "forbiddenIds")
COMPARABLE = ("stage", "query", "scope", "paths", "budget", "task", "operational")


def _labels(raw: Any) -> dict[str, set[str]]:
    if not isinstance(raw, dict) or set(raw) - set(LABELS):
        raise ValueError("labels must use requiredPrimaryIds, requiredRelatedIds, forbiddenIds")
    result = {}
    for name in LABELS:
        values = raw.get(name, [])
        if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
            raise ValueError(f"{name} must be an array of nonempty knowledge IDs")
        if len(set(values)) != len(values):
            raise ValueError(f"duplicate {name}")
        result[name] = set(values)
    if not any(result.values()):
        raise ValueError("at least one explicit relevance label is required")
    if (result["requiredPrimaryIds"] | result["requiredRelatedIds"]) & result["forbiddenIds"]:
        raise ValueError("required and forbidden labels overlap")
    if result["requiredPrimaryIds"] & result["requiredRelatedIds"]:
        raise ValueError("primary and related requirements overlap")
    return result


def _assessment(projection: dict[str, Any], labels: dict[str, set[str]]) -> dict[str, Any]:
    primary = set(_items(projection.get("knowledge", [])))
    related = set(_items(projection.get("possiblyRelated", [])))
    missing_primary = sorted(labels["requiredPrimaryIds"] - primary)
    # Full/primary selection satisfies a requirement for a weaker related cue.
    missing_related = sorted(labels["requiredRelatedIds"] - (primary | related))
    forbidden = sorted(labels["forbiddenIds"] & (primary | related))
    return {"status": "pass" if not (missing_primary or missing_related or forbidden) else "fail",
            "missingPrimaryIds": missing_primary, "missingRelatedIds": missing_related,
            "forbiddenSelectedIds": forbidden,
            "primaryCount": len(primary), "relatedCount": len(related),
            "estimatedPrimaryTokens": projection.get("estimatedTokens"),
            "estimatedRelatedTokens": projection.get("relatedEstimatedTokens"),
            "compactJsonBytes": len(_bytes(projection))}


def evaluate(base: dict[str, Any], candidate: dict[str, Any], raw_labels: Any) -> dict[str, Any]:
    if not _valid(base) or not _valid(candidate):
        raise ValueError("two full v1 context projections are required")
    task_id = base["task"].get("taskId")
    if not isinstance(task_id, str) or not task_id or task_id != candidate["task"].get("taskId"):
        raise ValueError("comparison requires the same explicit task identity")
    for key in COMPARABLE:
        if key not in base or key not in candidate or _bytes(base[key]) != _bytes(candidate[key]):
            raise ValueError(f"comparison requires identical {key}")
    labels = _labels(raw_labels)
    a, b = _assessment(base, labels), _assessment(candidate, labels)
    before = set(_items(base.get("knowledge", [])))
    after = set(_items(candidate.get("knowledge", [])))
    delta = build_delta(base, candidate)
    reconstructed = fingerprint(apply_delta(base, delta)) == fingerprint(candidate)
    return {"format": "agent-devtools-relevance-evaluation", "formatVersion": 1,
            "status": b["status"] if reconstructed else "fail", "taskId": task_id,
            "labels": {k: sorted(v) for k, v in labels.items()},
            "baseline": a, "candidate": b,
            "lostBaselinePrimaryIds": sorted(before - after),
            "gainedPrimaryIds": sorted(after - before),
            "delta": {"mode": delta["mode"], "compactJsonBytes": len(_bytes(delta)),
                      "exactReconstruction": reconstructed},
            "limits": ["explicit labels only; not semantic completeness or proof of model use",
                       "estimated tokens and compact JSON bytes are not measured LLM tokens"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--labels", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = evaluate(*(json.loads(path.read_text(encoding="utf-8"))
                            for path in (args.baseline, args.candidate, args.labels)))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "pass" else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"relevance evaluation: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
