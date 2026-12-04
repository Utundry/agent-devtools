from __future__ import annotations

from copy import deepcopy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools.work.context_projection import last_projection_path, prepare_context
from agent_devtools.work.context_residency import retain_knowledge
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.host_context import HostContextAdapter, HostContextError
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
from agent_devtools.work.projection_delta import fingerprint
from agent_devtools.work.state import start_task, align_task, update_task


def approval(plan):
    return {"planFingerprint": plan["planFingerprint"], "scopeCurrent": True,
            "historyRetained": True, "reason": "Fixture: omitted dialogue and scope reviewed"}


class HostContextIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(temp.name)
        (self.root / "agent-tools.json").write_text(json.dumps({
            "version": 1, "work": {"profile": "research"},
            "check": {"policy": "agent-check.policy.json", "suiteOrder": ["tests"],
                      "commands": {"tests": {"argv": ["{python}", "-V"]}}},
        }), encoding="utf-8")
        (self.root / "agent-check.policy.json").write_text(json.dumps({
            "format": "agent-devtools-check-policy", "formatVersion": 1,
            "features": {"docs": {"affects": []}, "release": {"affects": []}},
            "sources": [{"patterns": ["docs/**"], "impact": ["docs"]},
                        {"patterns": ["release/**"], "impact": ["release"]}],
            "suites": {"tests": {"impact": ["docs", "release"]}},
            "profiles": {"affected": {"selection": "affected", "suites": ["tests"]}},
            "knowledgeRelevance": {"version": 1, "scopeMap": {}},
        }), encoding="utf-8")
        start_task(self.root, goal="Typography layout", scope=["docs"])
        align_task(self.root, no_material_gaps=True)
        path = self.root / ".agent-knowledge/decisions/packaging.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
            "id": "packaging", "kind": "decision", "subject": "release/packaging",
            "statement": "Preserve packaging signature.", "scope": ["release"],
            "status": "active", "lifecycleStatus": "active", "sourceSession": {},
            "anchors": [], "sourceRefs": [], "evidenceRefs": [], "supersedes": [], "changedFiles": [],
        }), encoding="utf-8")
        ref = resolve_unit(self.root, "knowledge:packaging")["reference"]
        retain_knowledge(self.root, [ref], reason="Only release packaging applies.")
        self.history = [{"role": "user", "content": "Earlier discussion"},
                        {"role": "assistant", "content": "Earlier answer"},
                        {"role": "user", "content": "Continue typography"}]
        self.host = HostContextAdapter(self.root, instructions="Preserve original instructions", history=self.history)

    def test_real_layered_replacement_and_scope_drift(self):
        prepare_context(self.root, stage="orient")
        before = last_projection_path(self.root).read_bytes()
        first = self.host.prepare(keep_from=2)
        self.assertEqual(1, first["request"]["contextData"]["reserveSummary"]["count"], first)
        sent = []
        def transport(request):
            sent.append(deepcopy(request))
            return {"mode": "simulated", "stateless": True, "requestFingerprint": fingerprint(request)}
        first_receipt = self.host.replace(first, approval=approval(first), transport=transport)
        stale = self.host.prepare(keep_from=2)
        update_task(self.root, changed_files=["release/pack.py"])
        with self.assertRaisesRegex(HostContextError, "stale or modified"):
            self.host.replace(stale, approval=approval(stale), transport=transport)
        self.assertEqual(1, len(sent))
        self.assertEqual(first["request"], self.host.active_input)
        fresh = self.host.prepare(keep_from=2)
        data = fresh["request"]["contextData"]
        self.assertEqual(0, data["reserveSummary"]["count"])
        self.assertIn("packaging", {row["id"] for key in ("pinnedKnowledge", "protectedKnowledge") for row in data[key]})
        second_receipt = self.host.replace(fresh, approval=approval(fresh), transport=transport)
        self.assertEqual(first_receipt["requestFingerprint"], second_receipt["previousInputFingerprint"])
        self.assertEqual(fresh["request"], sent[-1])
        self.assertEqual(self.history[-1:], sent[-1]["messages"])
        self.assertEqual(self.history, self.host.history)
        self.assertEqual(before, last_projection_path(self.root).read_bytes())

    def test_real_protected_overflow_never_replaces(self):
        plan = self.host.prepare(keep_from=2)
        self.host.replace(plan, approval=approval(plan))
        update_task(self.root, add_requirements=["Unabridged requirement " * 400])
        with self.assertRaisesRegex(HostContextError, "layered working set unavailable"):
            self.host.prepare(keep_from=2, protected_budget=128)
        self.assertEqual(plan["request"], self.host.active_input)


if __name__ == "__main__":
    unittest.main()
