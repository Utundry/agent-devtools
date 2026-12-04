from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_devtools.check.policy import load_policy
from agent_devtools.work.context_projection import last_projection_path, prepare_context
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
from agent_devtools.work.state import align_task, start_task

ROOT = Path(__file__).resolve().parents[1]


class ShadowIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        config = {"version": 1, "work": {"profile": "research"}, "check": {
            "policy": "agent-check.policy.json", "suiteOrder": ["tests"],
            "commands": {"tests": {"argv": ["{python}", "-V"]}},
        }}
        (self.root / "agent-tools.json").write_text(json.dumps(config), encoding="utf-8")
        self.policy = {
            "format": "agent-devtools-check-policy", "formatVersion": 1,
            "features": {"docs": {"affects": []}, "contracts": {"affects": []}},
            "sources": [{"patterns": ["docs/**"], "impact": ["docs"]}],
            "suites": {"tests": {"impact": ["docs", "contracts"]}},
            "profiles": {"affected": {"selection": "affected", "suites": ["tests"]}},
        }
        self.policy_path = self.root / "agent-check.policy.json"
        self.write_policy()
        start_task(self.root, goal="contract signature", scope=["documents/revision"])
        align_task(self.root, no_material_gaps=True, resolution="ready")
        self.record("direct", "documents/revision", "Document revision is immutable.", ["documents/revision"])
        self.record("cross", "contracts/signed", "Contract signature must remain valid.", ["contracts/signed"])
        self.record("extra", "documents/preview", "Preview uses stable fixture.", ["documents/preview"])
        self.record("unknown", "unmapped", "Contract signature has a distinct lifecycle.", [])

    def write_policy(self):
        self.policy_path.write_text(json.dumps(self.policy), encoding="utf-8")

    def record(self, record_id, subject, statement, scope):
        record = {
            "format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
            "id": record_id, "kind": "finding", "subject": subject,
            "status": "confirmed", "lifecycleStatus": "active", "statement": statement,
            "scope": scope, "confidence": "high", "evidenceRefs": [], "anchors": [],
            "supersedes": [], "sourceRefs": [], "sourceSession": {}, "changedFiles": [],
            "createdAtUtc": "2026-10-19T00:00:00Z", "updatedAtUtc": "2026-10-19T00:00:00Z",
        }
        path = self.root / ".agent-knowledge" / "findings" / f"{record_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record), encoding="utf-8")

    def projection(self):
        return prepare_context(self.root, stage="orient", budget=1400)

    def shadow_path(self):
        return last_projection_path(self.root).with_name("last-relevance-shadow.json")

    def test_shadow_is_opt_in_and_does_not_change_legacy_projection_or_check_plan(self):
        before = self.projection()
        self.assertFalse(self.shadow_path().exists())
        plan = load_policy(self.policy_path).plan("affected", ["docs/a.md"]).to_dict()
        self.policy["knowledgeRelevance"] = {"version": 1, "scopeMap": {
            "documents": ["docs"], "contracts": ["contracts"],
        }}
        self.write_policy()
        after = self.projection()
        self.assertEqual({k: v for k, v in before.items() if k != "efficiency"},
                         {k: v for k, v in after.items() if k != "efficiency"})
        self.assertEqual(plan, load_policy(self.policy_path).plan("affected", ["docs/a.md"]).to_dict())
        report = json.loads(self.shadow_path().read_text(encoding="utf-8"))
        self.assertEqual("ok", report["status"])
        self.assertFalse(report["changesRetrieval"])
        self.assertEqual(after["efficiency"]["projectionId"], report["projectionId"])
        self.assertIn("cross", report["disjointLegacySelectedIds"])
        self.assertIn("extra", report["additionalComponentMatchIds"])
        self.assertIn("unknown", report["unknownLegacySelectedIds"])
        self.assertNotIn("relevanceShadow", after)

    def test_invalid_mapping_and_removal_do_not_block_projection(self):
        self.policy["knowledgeRelevance"] = {"version": 1, "scopeMap": {"documents": ["missing"]}}
        self.write_policy()
        first = self.projection()
        self.assertTrue(first["knowledge"])
        self.assertEqual("unavailable", json.loads(self.shadow_path().read_text())["status"])
        del self.policy["knowledgeRelevance"]
        self.write_policy()
        second = self.projection()
        self.assertEqual(first["knowledge"], second["knowledge"])
        self.assertEqual("disabled", json.loads(self.shadow_path().read_text())["status"])

    def test_r2_persistent_scope_index_and_history_do_not_change_projection(self):
        self.policy["knowledgeRelevance"] = {"version": 1, "scopeMap": {
            "documents": ["docs"], "contracts": ["contracts"],
        }, "persistIndex": True}
        self.policy["features"]["docs"]["affects"] = ["contracts"]
        self.write_policy()
        first = self.projection()
        initial = json.loads(self.shadow_path().read_text())
        self.assertEqual("ok", initial["status"])
        self.assertEqual(4, initial["index"]["misses"])
        self.assertEqual(["cross"], initial["indirectIds"])
        self.assertIn("cross", initial["disjointLegacySelectedIds"])
        self.assertNotIn("cross", initial["expandedDisjointLegacySelectedIds"])
        second = self.projection()
        latest = json.loads(self.shadow_path().read_text())
        self.assertEqual(4, latest["index"]["persistedHits"])
        self.assertEqual(0, latest["index"]["misses"])
        self.assertEqual(first["knowledge"], second["knowledge"])
        self.assertEqual(first["possiblyRelated"], second["possiblyRelated"])
        state_path = self.shadow_path().with_name("relevance-shadow-state.json")
        state = json.loads(state_path.read_text())
        self.assertEqual(2, len(state["history"]))
        self.assertEqual(latest["projectionId"], state["history"][-1]["projectionId"])
        self.record("extra", "documents/preview", "Preview uses stable fixture.", ["contracts/preview"])
        self.projection()
        changed = json.loads(self.shadow_path().read_text())
        self.assertEqual(3, changed["index"]["persistedHits"])
        self.assertEqual(1, changed["index"]["misses"])
        self.assertEqual(1, changed["index"]["prunedInputs"])
        self.policy["knowledgeRelevance"]["persistIndex"] = False
        self.write_policy()
        self.projection()
        self.assertIsNone(json.loads(state_path.read_text())["index"])
        self.assertEqual(4, len(json.loads(state_path.read_text())["history"]))

    def test_r2_unwritable_index_is_nonblocking(self):
        self.policy["knowledgeRelevance"] = {"version": 1, "scopeMap": {
            "documents": ["docs"], "contracts": ["contracts"],
        }, "persistIndex": True}
        self.write_policy()
        state_path = self.shadow_path().with_name("relevance-shadow-state.json")
        state_path.mkdir(parents=True)
        result = self.projection()
        report = json.loads(self.shadow_path().read_text())
        self.assertTrue(result["knowledge"])
        self.assertEqual("ok", report["status"])
        self.assertEqual("unavailable", report["stateWriteStatus"])

    def test_self_host_mapping_uses_existing_feature_ids(self):
        from agent_devtools.work.relevance_shadow import ScopeMapping
        policy = load_policy(ROOT / "agent-check.policy.json")
        model = ScopeMapping(policy, policy.knowledge_relevance)
        self.assertEqual(["release"], model.describe(model.classify(["agent-devtools/release-tooling"]))["features"])
        self.assertEqual("UNKNOWN", model.classify(["unknown-topic"]).state)
        # CE6 classifies known work modules explicitly without narrowing checks.
        path = "agent_devtools/work/relevance_shadow.py"
        _, by_file = policy.classify([path])
        self.assertEqual(("context",), by_file[path])
        plan = policy.plan("affected", [path])
        self.assertFalse(plan.fallback_full)
        self.assertEqual((), plan.fallback_reasons)
        self.assertEqual(["compile", "tests"], sorted(item["id"] for item in plan.selected))
        # Unclassified future modules must still select the full safe fallback.
        unknown = "agent_devtools/work/future_unclassified_module.py"
        _, by_file = policy.classify([unknown])
        self.assertEqual(("unknown",), by_file[unknown])
        plan = policy.plan("affected", [unknown])
        self.assertTrue(plan.fallback_full)
        self.assertIn("unknown source classification", plan.fallback_reasons)
        self.assertEqual(["compile", "tests"], sorted(item["id"] for item in plan.selected))


if __name__ == "__main__":
    unittest.main()
