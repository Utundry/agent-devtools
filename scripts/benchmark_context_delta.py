"""Synthetic wire-size and CPU benchmark; no model, retrieval or disk timing."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import platform
import statistics
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_devtools.work.projection_delta import _bytes, apply_delta, build_delta, fingerprint


def projection(size: int) -> dict:
    return {"format": "agent-devtools-context-projection", "formatVersion": 1,
            "task": {"taskId": "benchmark-task", "currentObjective": "compare projection delta",
                     "requirements": [f"Durable requirement {i}: preserve existing behavior and record provenance." for i in range(10)],
                     "findings": ["Initial finding"]},
            "stage": "implementation", "query": "compare projection delta", "scope": ["documents"],
            "paths": [], "budget": size * 100, "estimatedTokens": size * 80,
            "operational": {"nextSafeAction": "verify", "requiredBeforeNextStage": ["collect evidence"]},
            "knowledge": [{"id": f"knowledge-{i:06d}", "kind": "finding", "subject": f"documents/fact-{i}",
                           "summary": f"Fact {i}: preserve the exact invariant and source provenance. " * 3,
                           "reason": ["scope:exact:documents"], "score": 55.0, "mode": "cue"}
                          for i in range(size)],
            "possiblyRelated": [], "efficiency": {"projectionId": "baseline"}}


def measure(size: int, modified: int, repeats: int) -> dict:
    base = projection(size)
    target = deepcopy(base)
    target["task"]["findings"].append("Next finding")
    target["efficiency"]["projectionId"] = "target"
    for i in range(modified):
        target["knowledge"][i]["summary"] += " Corrected."
    build_times, apply_times = [], []
    for _ in range(repeats):
        start = perf_counter(); envelope = build_delta(base, target)
        build_times.append((perf_counter() - start) * 1000)
        start = perf_counter(); recovered = apply_delta(base, envelope)
        apply_times.append((perf_counter() - start) * 1000)
        assert fingerprint(recovered) == fingerprint(target)
    full_bytes, delta_bytes = len(_bytes(target)), len(_bytes(envelope))
    return {"records": size, "modifiedRecords": modified, "mode": envelope["mode"],
            "fullCompactBytes": full_bytes, "envelopeCompactBytes": delta_bytes,
            "byteReductionPercent": round((1 - delta_bytes / full_bytes) * 100, 2),
            "medianBuildMs": round(statistics.median(build_times), 4),
            "medianApplyMs": round(statistics.median(apply_times), 4), "exactReconstruction": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=9)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    print(json.dumps({"python": platform.python_version(), "repeats": args.repeats,
                      "measurement": "synthetic compact JSON bytes; not actual LLM tokens",
                      "cases": [measure(size, modified, args.repeats)
                                for size, modified in ((20, 1), (100, 1), (100, 10), (100, 100), (1000, 10))]},
                     indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
