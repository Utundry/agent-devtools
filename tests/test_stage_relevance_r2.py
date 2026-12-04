from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_devtools.work.relevance_index import HISTORY_LIMIT, RelevanceIndex, ShadowState
from agent_devtools.work.relevance_shadow import ScopeMapping, ShadowConfigError, compare_projection
from test_stage_relevance_r1 import RegistryFixture, mapping


def compare(model, records, index=None):
    return compare_projection(model, scopes=["documents"], records=records,
                              candidate_ids={"direct", "next", "far", "unknown"},
                              related_ids={"reverse"}, selected_ids={"direct", "next", "unknown"},
                              selected_related_ids={"reverse"},
                              classify_record=index.record if index is not None else None)


class RelevanceR2Tests(unittest.TestCase):
    def test_dependency_expansion_direction_depth_and_cycles(self):
        policy = RegistryFixture(("docs", "contracts", "payments", "reverse"))
        policy.features.update(docs=("contracts",), contracts=("payments",),
                               payments=("docs",), reverse=("docs",))
        records = [
            {"id": "direct", "scope": ["docs"]},
            {"id": "next", "scope": ["contracts"]},
            {"id": "far", "scope": ["payments"]},
            {"id": "reverse", "scope": ["reverse"]},
            {"id": "unknown", "scope": ["contracts", "unmapped"]},
            {"id": "global", "scope": ["project"]},
        ]
        for depth, indirect in ((0, []), (1, ["next"]), (2, ["far", "next"]), (3, ["far", "next"])):
            with self.subTest(depth=depth):
                model = ScopeMapping(policy, {"version": 1, "scopeMap": {"documents": ["docs"]},
                                              "dependencyDepth": depth})
                result = compare(model, records)
                self.assertEqual(indirect, result["indirectIds"])
                self.assertEqual(["far", "next", "reverse"], result["disjointIds"])
                self.assertIn("reverse", result["expandedDisjointIds"])
                self.assertIn("unknown", result["unknownLegacySelectedIds"])
                self.assertEqual(1, result["expandedRelations"]["global"])
                self.assertEqual(6, sum(result["expandedRelations"].values()))
                self.assertNotIn("unknown", result["indirectIds"])
                self.assertEqual(result, compare(model, records, RelevanceIndex(model)))
                self.assertEqual(model.classify(["docs", "missing"]).mask,
                                 model.expand(model.classify(["docs", "missing"])))

    def test_configuration_is_strict_and_persistence_opt_in(self):
        self.assertFalse(mapping().persist_index)
        self.assertEqual(1, mapping().dependency_depth)
        for bad in (-1, 4, True, "1", None):
            with self.subTest(depth=bad), self.assertRaises(ShadowConfigError):
                ScopeMapping(RegistryFixture(), {"version": 1, "scopeMap": {}, "dependencyDepth": bad})
        for bad in (0, 1, "true", None):
            with self.subTest(persist=bad), self.assertRaises(ShadowConfigError):
                ScopeMapping(RegistryFixture(), {"version": 1, "scopeMap": {}, "persistIndex": bad})

    def test_shared_classification_inputs_and_incremental_snapshot(self):
        model = mapping(documents=["docs"])
        records = [{"id": "one", "scope": ["documents/revision"], "statement": "old"},
                   {"id": "two", "scope": ["documents/revision"]},
                   {"id": "old", "scope": [], "subject": "payments"}]
        cold = RelevanceIndex(model)
        for record in records:
            self.assertEqual(model.record(record), cold.record(record))
        self.assertEqual(1, cold.local_hits)
        self.assertEqual(2, cold.misses)
        warm = RelevanceIndex(model, json.loads(json.dumps(cold.snapshot())))
        changed = [{**records[0], "statement": "new"}, records[1],
                   {"id": "new", "scope": ["contracts"]}]
        for record in changed:
            self.assertEqual(model.record(record), warm.record(record))
        self.assertEqual(1, warm.persisted_hits)
        self.assertEqual(1, warm.local_hits)
        self.assertEqual(1, warm.misses)
        self.assertEqual(1, warm.metrics()["prunedInputs"])
        self.assertEqual(2, len(warm.snapshot()["entries"]))
        remapped = mapping(documents=["contracts"])
        reset = RelevanceIndex(remapped, warm.snapshot())
        self.assertEqual("registry", reset.reset)
        self.assertEqual(remapped.record(changed[0]), reset.record(changed[0]))
        self.assertEqual(0, reset.persisted_hits)
        self.assertEqual(1, reset.misses)

    def test_invalid_cached_input_and_mask_are_rebuilt(self):
        model = mapping(documents=["docs"])
        record = {"id": "doc", "scope": ["documents"]}
        cold = RelevanceIndex(model)
        cold.record(record)
        for mask in ("invalid", "0x0", "0xffffffffffffffff", "0x-1"):
            with self.subTest(mask=mask):
                snapshot = cold.snapshot()
                snapshot["entries"][0]["maskHex"] = mask
                warm = RelevanceIndex(model, snapshot)
                self.assertEqual(model.record(record), warm.record(record))
                self.assertEqual(1, warm.invalid)
                self.assertEqual(0, warm.persisted_hits)
        snapshot = cold.snapshot()
        snapshot["entries"] *= 2
        self.assertEqual("invalid", RelevanceIndex(model, snapshot).reset)
        invalid = {"id": "bad", "scope": [None, "docs"]}
        self.assertEqual(model.record(invalid), cold.record(invalid))
        self.assertEqual(1, cold.metrics()["uniqueInputs"])

    def test_high_bits_survive_json_and_unknown_global_parity(self):
        policy = RegistryFixture(tuple(f"component-{i:03d}" for i in range(90)))
        model = mapping(policy, high=["component-089"])
        records = [{"id": "high", "scope": ["high"]}, {"id": "mixed", "scope": ["high", "missing"]},
                   {"id": "global", "scope": ["project", "high"]}, {"id": "fallback", "subject": "high"}]
        cold = RelevanceIndex(model)
        for record in records:
            cold.record(record)
        warm = RelevanceIndex(model, json.loads(json.dumps(cold.snapshot())))
        for record in records:
            self.assertEqual(model.record(record), warm.record(record))
        self.assertGreater(warm.record(records[0]).mask.bit_length(), 64)
        self.assertEqual(3, warm.persisted_hits)
        self.assertEqual(0, warm.misses)

    def test_bounded_history_roundtrip_and_corrupt_state_recovery(self):
        model = mapping(documents=["docs"])
        report = compare(model, [{"id": "direct", "scope": ["documents"]}])
        index = RelevanceIndex(model)
        index.record({"id": "direct", "scope": ["documents"]})
        report.update(index=index.metrics(), elapsedMs=1.2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            for i in range(HISTORY_LIMIT + 3):
                state = ShadowState.load(path)
                state.save(index.snapshot(), {**report, "projectionId": str(i)})
            state = ShadowState.load(path)
            self.assertEqual(HISTORY_LIMIT, len(state.history))
            self.assertEqual("3", state.history[0]["projectionId"])
            self.assertEqual(str(HISTORY_LIMIT + 2), state.history[-1]["projectionId"])
            self.assertNotIn("disjointIds", state.history[-1])
            self.assertEqual(index.snapshot(), state.cache)
            state.save(None, {**report, "projectionId": "no-cache"})
            self.assertIsNone(ShadowState.load(path).cache)
            path.write_text("{broken", encoding="utf-8")
            recovered = ShadowState.load(path)
            self.assertEqual([], recovered.history)
            self.assertIsNone(recovered.cache)
            recovered.save(index.snapshot(), report)
            self.assertEqual(1, len(ShadowState.load(path).history))


if __name__ == "__main__":
    unittest.main()
