"""Synthetic R2 shadow comparison; excludes LLM, knowledge loading and legacy scoring."""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_devtools.work.relevance_index import RelevanceIndex, ShadowState
from agent_devtools.work.relevance_shadow import ScopeMapping, compare_projection


class Registry:
    def __init__(self):
        self.features = {f"component-{i:02d}": () for i in range(32)}
        self.feature_bits = {name: 1 << i for i, name in enumerate(sorted(set(self.features) | {"global", "unknown"}))}

    def mask_for(self, names):
        result = 0
        for name in names:
            result |= self.feature_bits[name]
        return result

    def names_for_mask(self, mask, *, include_reserved=True):
        return tuple(sorted(name for name, bit in self.feature_bits.items()
                            if mask & bit and (include_reserved or name in self.features)))


def measure(size: int, distinct: int, repeats: int) -> dict:
    policy = Registry()
    model = ScopeMapping(policy, {"version": 1, "scopeMap": {
        f"domain-{i:02d}": [f"component-{i:02d}"] for i in range(32)
    }})
    records = [{"id": f"k-{i}", "scope": [f"domain-{(i % distinct) % 32:02d}/subsystem/feature-{i % distinct}"]}
               for i in range(size)]
    args = dict(scopes=["domain-00"], records=records, candidate_ids=set(), related_ids=set(),
                selected_ids=set(), selected_related_ids=set())
    expected = compare_projection(model, **args)
    seed = RelevanceIndex(model)
    assert expected == compare_projection(model, **args, classify_record=seed.record)
    timings = {name: [] for name in ("direct", "memo", "persistent")}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        state = ShadowState.load(path)
        state.save(seed.snapshot(), {**expected, "index": seed.metrics(), "elapsedMs": 0})
        for _ in range(repeats):
            # Rotate order to reduce systematic first/last timing bias.
            names = list(timings)
            for name in names[_ % 3:] + names[:_ % 3]:
                start = perf_counter()
                if name == "direct":
                    result = compare_projection(model, **args)
                elif name == "memo":
                    index = RelevanceIndex(model)
                    result = compare_projection(model, **args, classify_record=index.record)
                else:
                    state = ShadowState.load(path)
                    index = RelevanceIndex(model, state.cache)
                    result = compare_projection(model, **args, classify_record=index.record)
                    state.save(index.snapshot(), {**result, "index": index.metrics(), "elapsedMs": 0})
                timings[name].append((perf_counter() - start) * 1000)
                assert result == expected, name
        return {"records": size, "distinctScopeInputs": distinct,
                "medianMs": {name: round(statistics.median(values), 4) for name, values in timings.items()},
                "persistentStateBytes": path.stat().st_size, "parity": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=9)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    rows = [measure(n, d, args.repeats) for n, d in ((60, 12), (1000, 32), (1000, 1000), (10000, 32), (10000, 10000))]
    print(json.dumps({"python": platform.python_version(), "repeats": args.repeats,
                      "scope": "synthetic shadow comparison; persistent includes JSON read/write and history; direct/memo omit history I/O",
                      "results": rows}, indent=2))


if __name__ == "__main__":
    main()
