from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent_devtools.work.context_residency import retain_knowledge
from agent_devtools.work.context_sanitation import build_sanitation
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION, load_records, effective_statuses, effective_lifecycle_statuses
from agent_devtools.work.projection_delta import fingerprint


class PolicyFixture:
    global_bit, unknown_bit = 8, 16

    def expand(self, mask):
        return mask | (1 if mask & 4 else 0), ()

    def classify(self, paths):
        mask = 0
        for path in paths:
            mask |= {"docs/a.md": 1, "release/a.py": 2}.get(path, self.unknown_bit)
        return mask, {}


class MappingFixture:
    policy = PolicyFixture()

    def classify(self, scopes):
        names = {"docs": 1, "release": 2, "core": 4}
        roots = {s.split("/")[0] for s in scopes}
        if "global" in roots:
            return SimpleNamespace(state="GLOBAL", mask=0)
        if not roots or roots - names.keys():
            return SimpleNamespace(state="UNKNOWN", mask=0)
        return SimpleNamespace(state="SCOPED", mask=sum(names[s] for s in roots))

    def record(self, record):
        return self.classify(record["scope"])

    def expand(self, classification):
        return classification.mask | (1 if classification.mask & 4 else 0)


class Fixture:
    def __init__(self, owner):
        tmp = tempfile.TemporaryDirectory()
        owner.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        owner.addCleanup(env.stop)
        self.root = Path(tmp.name) / "source"
        self.root.mkdir()
        self.target = Path(tmp.name) / "target"
        self.target.mkdir()
        self.row = self.record("rule", statement="Release-specific invariant. " * 100)
        self.ref = "knowledge:rule@" + fingerprint(self.row)

    def record(self, ident, **overrides):
        row = {"format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
               "id": ident, "kind": "decision", "subject": "release/packaging", "statement": "Preserve release history.",
               "status": "active", "lifecycleStatus": "active", "scope": ["release"],
               "anchors": [], "supersedes": [], "changedFiles": [], "sourceRefs": [], "evidenceRefs": [],
               "sourceSession": {}, **overrides}
        path = self.root / ".agent-knowledge" / (row["kind"] + "s") / (ident + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row), encoding="utf-8")
        return next(r for r in load_records(self.root) if r["id"] == ident)

    def retain(self, refs=None):
        return retain_knowledge(self.root, refs or [self.ref], reason="Reviewed: applicable only within declared release scope")

    def preview(self, *, scope=None, matches=None, pending=None, paths=None, mapping=MappingFixture(), **opts):
        records = load_records(self.root)
        scope = ["docs"] if scope is None else scope
        baseline = {"task": {"taskId": "current", "currentObjective": "Edit docs", "activeScope": scope},
                    "operational": {}, "scope": scope, "paths": paths or [], "knowledge": [], "possiblyRelated": []}
        args = {"baseline": baseline, "records": records, "lifecycle": effective_lifecycle_statuses(records),
                "statuses": effective_statuses(records), "state": {"taskId": "current", "evidence": []},
                "closeout": {"taskId": "current", "requiredPromotions": []}, "pending_tasks": pending or [],
                "mapping": mapping, "include_preview": True, "residency_root": self.root,
                "residency_matches": set() if matches is None else matches}
        args.update(opts)
        return build_sanitation(**args)



class LayeredWorkingSetTests(unittest.TestCase):
    def setUp(self):
        self.case = Fixture(self)

    def test_layers_keep_pinned_and_scoped_resident_content(self):
        self.case.retain()
        self.case.record("global", scope=["global"], statement="Global requirement.")
        self.case.record("unknown", scope=["unmapped"], statement="Unmapped applicability.")
        self.case.record("local", scope=["docs"], statement="Local decision.")
        self.case.record("question", kind="open_question", status="open", scope=["docs"])
        result = self.case.preview(layered=True)
        self.assertEqual("ok", result["status"], result)
        view = result["preview"]
        self.assertEqual("agent-devtools-layered-working-set-preview", view["format"])
        self.assertEqual({"global", "unknown", "question"}, {r["id"] for r in view["pinnedKnowledge"]})
        self.assertEqual({"local"}, {r["id"] for r in view["protectedKnowledge"]})
        self.assertEqual(1, view["reserveSummary"]["count"])
        self.assertNotIn("protectedReserve", view)
        self.assertNotIn("reserveManifest", result)
        self.assertEqual(0, result["counts"]["unaccountedLosses"])
        self.assertFalse(result["changesHostContext"])

    def test_manifest_exact_recomputation_and_scope_drift(self):
        self.case.retain()
        report = self.case.preview(layered=True)
        digest = report["preview"]["reserveSummary"]["fingerprint"]
        full = self.case.preview(layered=True, reserve_manifest=digest)
        self.assertEqual("ok", full["status"], full)
        manifest = full["reserveManifest"]
        self.assertEqual(digest, fingerprint(manifest))
        self.assertEqual(self.case.ref, manifest["entries"][0]["reference"])
        changed = self.case.preview(layered=True, reserve_manifest=digest, scope=["release"])
        self.assertEqual("blocked", changed["status"])
        self.assertNotIn("preview", changed)
        self.assertNotIn("reserveManifest", changed)
        restored = self.case.preview(layered=True, scope=["release"])
        self.assertEqual(0, restored["preview"]["reserveSummary"]["count"])
        self.assertEqual("rule", restored["preview"]["protectedKnowledge"][0]["id"])

    def test_large_reserve_does_not_fill_model_budget(self):
        refs = [self.case.ref]
        for i in range(99):
            record = self.case.record(f"rule-{i:03d}", statement="Release invariant " * 20)
            refs.append(f"knowledge:{record['id']}@{fingerprint(record)}")
        for i in range(0, len(refs), 32):
            self.case.retain(refs[i:i+32])
        legacy = self.case.preview(protected_budget=1000)
        self.assertEqual("blocked", legacy["status"])
        layered = self.case.preview(layered=True, protected_budget=1000)
        self.assertEqual("ok", layered["status"], layered)
        self.assertEqual(100, layered["preview"]["reserveSummary"]["count"])
        self.assertEqual(0, layered["residency"]["protectedResident"])
        self.assertNotIn(self.case.ref, json.dumps(layered))
        self.assertLess(layered["protected"]["volume"]["utf8Bytes"], legacy["protected"]["volume"]["utf8Bytes"])

    def test_invalid_modes_and_resident_budget_overflow_remain_blocked(self):
        self.case.retain()
        for opts in ({"residency_root": None}, {"include_preview": False}, {"reserve_manifest": "bad"}):
            self.assertEqual("blocked", self.case.preview(layered=True, **opts)["status"])
        self.case.record("large-global", scope=["global"], statement="Mandatory invariant. " * 1000)
        report = self.case.preview(layered=True, protected_budget=500)
        self.assertEqual("blocked", report["status"])
        self.assertNotIn("preview", report)

    def test_pending_scope_remains_applicable_until_explicit_discharge(self):
        self.case.retain()
        pending = [{"taskId": "old", "scope": ["release"], "evidence": [], "goal": "Old work"}]
        self.assertEqual(0, self.case.preview(layered=True, pending=pending)["residency"]["protectedDeferred"])
        self.assertEqual(1, self.case.preview(layered=True, pending=[])["residency"]["protectedDeferred"])


if __name__ == "__main__":
    unittest.main()
