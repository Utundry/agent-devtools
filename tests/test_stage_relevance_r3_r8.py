from __future__ import annotations

from copy import deepcopy
import unittest
import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from agent_devtools.work.projection_delta import apply_delta, build_delta, fingerprint, _bytes
from agent_devtools.work.relevance_evaluation import evaluate
from agent_devtools.work.relevance_preference import PreparedRelevance, prefer_candidates
from agent_devtools.work.relevance_shadow import ScopeMapping, ShadowConfigError, record_shadow
from agent_devtools.work.scope_provenance import resolve_scope, scope_origin
from test_stage_relevance_r1 import RegistryFixture, mapping


def projection(count=12):
    return {"format": "agent-devtools-context-projection", "formatVersion": 1,
            "task": {"taskId": "task-one", "currentObjective": "verify contract", "findings": ["prior finding"],
                     "requirements": ["unchanged requirement " * 20]},
            "stage": "implementation", "query": "verify contract", "scope": ["documents"],
            "paths": [], "budget": 1400, "estimatedTokens": 900, "relatedEstimatedTokens": 30,
            "operational": {"nextSafeAction": "verify", "requiredBeforeNextStage": ["review"]},
            "knowledge": [{"id": f"k{i}", "subject": f"documents/{i}", "statement": f"fact {i} " * 30}
                          for i in range(count)],
            "possiblyRelated": [{"id": "related", "summary": "prior cue"}],
            "efficiency": {"projectionId": "one"}}


class ScopeProvenanceTests(unittest.TestCase):
    def test_event_time_scope_and_explicit_override(self):
        task = {"scope": ["documents", "contracts"]}
        event = {"metadata": {"taskScope": ["documents"]}}
        scope, provenance = resolve_scope([], task, event)
        self.assertEqual(["documents"], scope)
        self.assertEqual({"origin": "event-task", "coverage": "unconfirmed"}, provenance)
        self.assertEqual((["contracts"], {"origin": "explicit", "coverage": "unconfirmed"}),
                         resolve_scope(["contracts", "contracts"], task, event))
        self.assertEqual("promotion-task", resolve_scope([], task, {})[1]["origin"])

    def test_empty_capture_does_not_inherit_later_task(self):
        scope, provenance = resolve_scope([], {"scope": ["later"]}, {"metadata": {"taskScope": []}})
        self.assertEqual([], scope)
        self.assertEqual("subject-fallback", provenance["origin"])
        self.assertEqual("legacy", scope_origin({"scope": ["docs"]}))
        self.assertEqual("legacy", scope_origin({"scopeProvenance": {"origin": []}}))
        self.assertEqual("event-task", scope_origin({"scopeProvenance": {"origin": "event-task"}}))

    def test_malformed_capture_falls_back_to_promotion_task(self):
        self.assertEqual((['docs'], {'origin': 'promotion-task', 'coverage': 'unconfirmed'}),
                         resolve_scope([], {"scope": ["docs"]}, {"metadata": {"taskScope": "docs"}}))


class PreferenceTests(unittest.TestCase):
    def test_preference_does_not_remove_candidates_or_change_legacy_score(self):
        policy = RegistryFixture(("docs", "contracts", "payments"))
        policy.features["docs"] = ("contracts",)
        model = ScopeMapping(policy, {"version": 1, "scopeMap": {}, "selectionMode": "prefer"})
        values = [("a-other-high", "payments", 100), ("b-other", "payments", 50),
                  ("c-indirect", "contracts", 50), ("d-global", "project", 50),
                  ("e-unknown", "missing", 50), ("f-direct", "docs", 50),
                  ("g-direct-low", "docs", 49)]
        candidates = [{"record": {"id": i, "scope": [s]}, "score": score} for i, s, score in values]
        old = deepcopy(candidates)
        result = prefer_candidates(model, ["docs"], candidates)
        self.assertEqual(["a-other-high", "d-global", "e-unknown", "f-direct", "c-indirect", "b-other", "g-direct-low"],
                         [v["record"]["id"] for v in result])
        self.assertEqual(old, candidates)
        self.assertEqual(sorted(values), sorted((v["record"]["id"], v["record"]["scope"][0], v["score"]) for v in result))
        self.assertEqual(candidates, prefer_candidates(model, ["unknown-scope"], candidates))
        self.assertEqual(candidates, prefer_candidates(model, ["project"], candidates))

    def test_preference_opt_in_and_strict_values(self):
        self.assertEqual("shadow", mapping().selection_mode)
        for mode in (False, None, "filter", []):
            with self.subTest(mode=mode), self.assertRaises(ShadowConfigError):
                ScopeMapping(RegistryFixture(), {"version": 1, "scopeMap": {}, "selectionMode": mode})

    def test_shadow_report_compares_actual_and_legacy_selection(self):
        model = ScopeMapping(RegistryFixture(), {"version": 1, "scopeMap": {}, "selectionMode": "prefer"})
        records = [{"id": "legacy", "scope": ["payments"]},
                   {"id": "new", "scope": ["docs"], "scopeProvenance": {"origin": "event-task"}}]
        io = ModuleType("agent_devtools.core.io")
        io.atomic_json_write = lambda path, value: path.write_text(json.dumps(value), encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {"agent_devtools.core.io": io}):
            root = Path(tmp); report_path = root / "shadow.json"
            record_shadow(root, report_path=report_path,
                          projection={"scope": ["docs"], "knowledge": [{"id": "new"}], "possiblyRelated": []},
                          records=records, candidates=[{"record": r} for r in records], related_candidates=[],
                          prepared=PreparedRelevance(model, configured=True, elapsed_ms=1.0),
                          legacy_selected=[{"id": "legacy"}], preference_elapsed_ms=0.5)
            report = json.loads(report_path.read_text())
            self.assertEqual("ok", report["status"])
            self.assertEqual(["legacy"], report["displacedLegacySelectedIds"])
            self.assertEqual(["new"], report["addedSelectedIds"])
            self.assertTrue(report["changesRetrieval"])
            self.assertEqual({"legacy": 1, "event-task": 1}, report["scopeOrigins"])
            self.assertGreaterEqual(report["elapsedMs"], 1.5)
            self.assertEqual("prefer", json.loads((root / "relevance-shadow-state.json").read_text())["history"][-1]["selectionMode"])


class DeltaTests(unittest.TestCase):
    def test_exact_delta_changes_same_id_order_removal_addition_and_task_fields(self):
        base = projection()
        target = deepcopy(base)
        target["knowledge"][0]["statement"] = "corrected fact"
        target["knowledge"].pop(2)
        target["knowledge"].reverse()
        target["knowledge"].append({"id": "new", "statement": "new fact"})
        target["task"]["findings"].append("new finding")
        del target["operational"]["requiredBeforeNextStage"]
        target["operational"]["nextSafeAction"] = "complete"
        del target["efficiency"]
        target["newField"] = {"flag": True}
        target["possiblyRelated"][0]["summary"] = "changed cue"
        old = deepcopy(base)
        delta = build_delta(base, target)
        self.assertEqual("delta", delta["mode"])
        self.assertEqual(target, apply_delta(base, delta))
        self.assertEqual(fingerprint(target), fingerprint(apply_delta(base, delta)))
        self.assertEqual(old, base)
        self.assertIn("findings", delta["maps"]["task"]["set"])
        self.assertNotIn("requirements", delta["maps"]["task"]["set"])
        self.assertLess(len(_bytes(delta)), len(_bytes(target)))

    def test_reject_stale_or_tampered_delta_and_fallback_for_different_task(self):
        base = projection()
        target = deepcopy(base)
        target["knowledge"][0]["statement"] = "change"
        delta = build_delta(base, target)
        stale = deepcopy(base); stale["knowledge"][0]["statement"] = "wrong"
        with self.assertRaisesRegex(ValueError, "baseline fingerprint"):
            apply_delta(stale, delta)
        corrupt = deepcopy(delta); corrupt["targetFingerprint"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "target fingerprint"):
            apply_delta(base, corrupt)
        target["task"]["taskId"] = "another"
        full = build_delta(base, target)
        self.assertEqual("full", full["mode"])
        self.assertEqual(target, apply_delta(None, full))

    def test_fallback_missing_invalid_and_noncanonical_baseline(self):
        target = projection()
        self.assertEqual("full", build_delta(None, target)["mode"])
        invalid = deepcopy(target); invalid["extra"] = float("nan")
        self.assertEqual("invalid-baseline", build_delta(invalid, target)["reason"])
        duplicate = deepcopy(target); duplicate["knowledge"].append(duplicate["knowledge"][0])
        self.assertEqual("noncanonical-items", build_delta(duplicate, target)["reason"])
        target["task"]["taskId"] = None
        self.assertEqual("full", build_delta(target, target)["mode"])

    def test_delta_preserves_json_types_and_missing_sections(self):
        base = projection()
        base["flag"] = True; base["knowledge"][0]["value"] = 1
        target = deepcopy(base)
        target["flag"] = 1; target["knowledge"][0]["value"] = 1.0
        del target["possiblyRelated"]
        result = apply_delta(base, build_delta(base, target))
        self.assertEqual(fingerprint(target), fingerprint(result))
        self.assertIs(type(result["flag"]), int)
        self.assertIs(type(result["knowledge"][0]["value"]), float)

    def test_full_fallback_if_delta_not_smaller(self):
        base = projection(0)
        target = deepcopy(base)
        target["task"]["requirements"] = []
        target["task"]["findings"] = []
        target["knowledge"] = [{"id": "brand-new", "statement": "new text " * 80}]
        # A tiny target with a wholly different projection is cheaper as a full value.
        tiny = {"format": target["format"], "formatVersion": 1, "task": {"taskId": "task-one"}}
        result = build_delta(base, tiny)
        self.assertEqual("full", result["mode"])
        self.assertEqual(tiny, apply_delta(base, result))


class EvaluationTests(unittest.TestCase):
    def test_labeled_selection_failures_are_detected(self):
        base = projection(); target = deepcopy(base)
        target["knowledge"].pop(0)
        target["possiblyRelated"].append({"id": "k0", "summary": "weak cue only"})
        target["knowledge"].append({"id": "bad", "statement": "irrelevant"})
        result = evaluate(base, target, {"requiredPrimaryIds": ["k0"], "requiredRelatedIds": ["related"],
                                         "forbiddenIds": ["bad"]})
        self.assertEqual("pass", result["baseline"]["status"])
        self.assertEqual("fail", result["status"])
        self.assertEqual(["k0"], result["candidate"]["missingPrimaryIds"])
        self.assertEqual(["bad"], result["candidate"]["forbiddenSelectedIds"])
        self.assertTrue(result["delta"]["exactReconstruction"])
        self.assertEqual(["k0"], result["lostBaselinePrimaryIds"])

    def test_explicit_labels_and_comparable_task_required(self):
        base = projection(); candidate = deepcopy(base)
        self.assertEqual("pass", evaluate(base, candidate, {"requiredPrimaryIds": ["k0"]})["status"])
        self.assertEqual("pass", evaluate(base, candidate, {"requiredRelatedIds": ["k0"]})["status"])
        for labels in ({}, {"requiredPrimaryIds": ["k0"], "forbiddenIds": ["k0"]}, {"typo": []}):
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                evaluate(base, candidate, labels)
        candidate["budget"] += 1
        with self.assertRaisesRegex(ValueError, "identical budget"):
            evaluate(base, candidate, {"requiredPrimaryIds": ["k0"]})


if __name__ == "__main__":
    unittest.main()
