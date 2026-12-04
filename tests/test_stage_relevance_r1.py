from __future__ import annotations

import unittest
from copy import deepcopy

from agent_devtools.work.relevance_shadow import (
    ScopeMapping, ShadowConfigError, compare_projection, relation,
)


class RegistryFixture:
    """Minimal registry protocol; actual CheckPolicy is exercised in integration tests."""

    def __init__(self, names=("docs", "contracts", "payments")):
        self.features = {name: () for name in names}
        self.feature_bits = {name: 1 << i for i, name in enumerate(sorted(set(names) | {"global", "unknown"}))}

    def mask_for(self, names):
        result = 0
        for name in names:
            result |= self.feature_bits[name]
        return result

    def names_for_mask(self, mask, *, include_reserved=True):
        return tuple(sorted(name for name, bit in self.feature_bits.items()
                            if mask & bit and (include_reserved or name in self.features)))


def mapping(policy=None, **rules):
    return ScopeMapping(policy or RegistryFixture(), {"version": 1, "scopeMap": rules})


class ScopeMappingTests(unittest.TestCase):
    def test_explicit_prefix_and_segment_boundary(self):
        model = mapping(**{"documents": ["docs"], "documents/signed": ["docs", "contracts"]})
        self.assertEqual("SCOPED", model.classify(["Documents\\revision"]).state)
        self.assertEqual(["docs"], model.describe(model.classify(["documents/revision"]))["features"])
        self.assertEqual(["contracts", "docs"], model.describe(model.classify(["documents/signed/scan"]))["features"])
        self.assertEqual("UNKNOWN", model.classify(["documents-old"]).state)
        self.assertEqual(["docs"], model.describe(model.classify(["documents/signed-old/scan"]))["features"])

    def test_mixed_unknown_and_global_not_disjoint(self):
        model = mapping(documents=["docs"])
        task = model.classify(["documents"])
        other = model.classify(["payments"])
        mixed = model.classify(["payments", "unmapped"])
        self.assertEqual("UNKNOWN", mixed.state)
        self.assertEqual(["payments"], model.describe(mixed)["features"])
        self.assertEqual("unknown", relation(task, mixed))
        self.assertEqual("disjoint", relation(task, other))
        self.assertEqual("unknown", relation(task, model.classify([])))
        self.assertEqual("global", relation(task, model.classify(["project", "unmapped"])))
        self.assertEqual("global", relation(model.classify(["global"]), other))
        self.assertEqual("unknown", relation(model.classify([]), other))

    def test_subject_fallback_and_explicit_scope_precedence(self):
        model = mapping(documents=["docs"])
        self.assertEqual("SCOPED", model.record({"scope": [], "subject": "documents/revision"}).state)
        self.assertEqual("UNKNOWN", model.record({"scope": ["other"], "subject": "documents/revision"}).state)
        self.assertEqual("UNKNOWN", model.record({"scope": "documents"}).state)
        self.assertEqual("UNKNOWN", model.record({}).state)

    def test_mapping_validation(self):
        policy = RegistryFixture()
        for raw in ([], {"version": True, "scopeMap": {}}, {"version": 2, "scopeMap": {}},
                    {"version": 1, "scopeMap": {"x": ["missing"]}},
                    {"version": 1, "scopeMap": {"x": ["global"]}},
                    {"version": 1, "scopeMap": {"X": ["docs"], "x": ["docs"]}},
                    {"version": 1, "scopeMap": {"x": []}},
                    {"version": 1, "scopeMap": {"x": ["docs", "docs"]}},
                    {"version": 1, "scopeMap": {"x": ["docs"]}, "filter": True}):
            with self.subTest(raw=raw), self.assertRaises(ShadowConfigError):
                ScopeMapping(policy, raw)

    def test_arbitrary_precision_and_registry_fingerprint(self):
        policy = RegistryFixture(tuple(f"component-{i:03d}" for i in range(90)))
        model = mapping(policy, high=["component-089"])
        self.assertGreater(model.classify(["high"]).mask.bit_length(), 64)
        self.assertEqual("direct", relation(model.classify(["high"]), model.classify(["component-089"])))
        self.assertEqual(model.fingerprint, mapping(policy, high=["component-089"]).fingerprint)
        self.assertNotEqual(model.fingerprint, mapping(policy, high=["component-088"]).fingerprint)
        changed = RegistryFixture(tuple(policy.features) + ("aaa",))
        self.assertNotEqual(model.fingerprint, mapping(changed, high=["component-089"]).fingerprint)
        self.assertEqual(mapping(**{"one": ["docs", "payments"], "two": ["contracts"]}).fingerprint,
                         mapping(**{"two": ["contracts"], "one": ["payments", "docs"]}).fingerprint)

    def test_comparison_does_not_mutate_records_or_legacy_selection(self):
        model = mapping(documents=["docs"])
        records = [
            {"id": "direct", "scope": ["documents/revision"]},
            {"id": "disjoint", "scope": ["payments"]},
            {"id": "unknown", "scope": ["other"]},
            {"id": "extra", "scope": ["documents/other"]},
            {"id": "global", "scope": ["project"]},
            {"id": "related", "scope": ["contracts"]},
        ]
        before = deepcopy(records)
        candidates = {"direct", "disjoint", "unknown", "global"}
        result = compare_projection(model, scopes=["documents"], records=records,
                                    candidate_ids=candidates, related_ids={"related"},
                                    selected_ids={"direct", "disjoint", "unknown"},
                                    selected_related_ids={"related"})
        self.assertEqual(before, records)
        self.assertEqual({"direct", "disjoint", "unknown", "global"}, candidates)
        self.assertEqual(["disjoint"], result["disjointLegacySelectedIds"])
        self.assertEqual(["related"], result["disjointLegacySelectedRelatedIds"])
        self.assertEqual(["extra"], result["additionalComponentMatchIds"])
        self.assertEqual(["unknown"], result["unknownLegacySelectedIds"])
        self.assertEqual(6, result["eligibleRecords"])
        self.assertEqual({"direct": 2, "global": 1, "unknown": 1, "disjoint": 2}, result["relations"])


if __name__ == "__main__":
    unittest.main()
