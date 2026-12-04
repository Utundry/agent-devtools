from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent_devtools.work.context_recovery import rehydrate
from agent_devtools.work.context_residency import ResidencyError, retain_knowledge, TABLE
from agent_devtools.work.context_sanitation import build_sanitation
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.history_transfer import HistoryTransferError, decode_history, export_history, merge_history
from agent_devtools.work.journal import journal_path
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


class ResidencyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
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

    def test_retention_idempotent_and_does_not_modify_knowledge(self):
        before = load_records(self.root)
        self.assertEqual(1, self.retain()["added"])
        first = export_history(self.root)
        self.assertEqual(0, self.retain()["added"])
        self.assertEqual(first, export_history(self.root))
        self.assertEqual(before, load_records(self.root))
        self.assertEqual("retained", resolve_unit(self.root, self.ref)["recovery"])
        self.assertEqual("verified", resolve_unit(self.root, "knowledge:rule")["recovery"])

    def test_retain_batch_rejects_bad_reference_without_partial_insert(self):
        with self.assertRaises(ResidencyError):
            self.retain([self.ref, "knowledge:missing@" + "0" * 64])
        self.assertFalse(journal_path(self.root).exists())
        for row in (self.record("global", scope=["global"]), self.record("unknown", scope=[]),
                    self.record("finding", kind="finding", status="confirmed")):
            with self.assertRaises(ResidencyError):
                self.retain(["knowledge:" + row["id"] + "@" + fingerprint(row)])
        self.assertFalse(journal_path(self.root).exists())

    def test_protection_and_placement_are_distinct(self):
        original = self.preview(residency_root=None)
        self.assertEqual(1, original["protected"]["records"])
        self.assertEqual(0, self.preview()["residency"]["protectedDeferred"])
        self.retain()
        report = self.preview()
        self.assertEqual("ok", report["status"], report)
        self.assertEqual(1, report["protected"]["records"])
        self.assertEqual([], report["preview"]["protectedKnowledge"])
        self.assertEqual(self.ref, report["preview"]["protectedReserve"][0]["reference"])
        self.assertIn("scope-overlap", report["preview"]["restoreWhen"])
        self.assertLess(report["protected"]["volume"]["utf8Bytes"], original["protected"]["volume"]["utf8Bytes"])
        self.assertEqual(0, report["counts"]["unaccountedLosses"])
        self.assertEqual(1, len(self.preview(residency_root=None)["preview"]["protectedKnowledge"]))

    def test_restoration_when_scope_or_retrieval_changes(self):
        self.retain()
        for opts in ({"scope": ["release/packaging"]}, {"scope": ["global"]}, {"scope": []},
                     {"scope": ["other"]}, {"matches": {"rule"}}, {"paths": ["unknown.txt"]},
                     {"paths": ["release/a.py"]},
                     {"mapping": None}, {"pending": [{"taskId": "prior", "scope": ["release"], "evidence": []}]},
                     {"pending": [{"taskId": "prior", "scope": [], "evidence": []}]}):
            with self.subTest(opts=opts):
                report = self.preview(**opts)
                self.assertEqual("ok", report["status"], report)
                self.assertEqual(0, report["residency"]["protectedDeferred"])
                self.assertEqual("rule", report["preview"]["protectedKnowledge"][0]["id"])
        self.assertEqual(1, self.preview(paths=["docs/a.md"])["residency"]["protectedDeferred"])
        self.assertEqual("blocked", self.preview(residency_matches=None)["status"])
        self.assertEqual("blocked", self.preview(include_preview=False)["status"])

    def test_reverse_component_dependency_and_explicit_link_stay_resident(self):
        self.retain()
        core = self.record("core-rule", scope=["core"])
        self.retain(["knowledge:core-rule@" + fingerprint(core)])
        report = self.preview()
        self.assertEqual({"core-rule"}, {r["id"] for r in report["preview"]["protectedKnowledge"]})
        self.record("dependency", scope=["docs"], evidenceRefs=[self.ref])
        report = self.preview()
        self.assertIn("rule", {r["id"] for r in report["preview"]["protectedKnowledge"]})

    def test_revision_change_is_not_new_deferral_permission(self):
        self.retain()
        changed = self.record("rule", statement="New instruction.")
        report = self.preview()
        self.assertEqual("New instruction.", report["preview"]["protectedKnowledge"][0]["statement"])
        old = resolve_unit(self.root, self.ref, include_content=True)
        self.assertEqual("historical-retained-revision", old["validity"])
        self.assertEqual("retained", old["recovery"])
        self.assertEqual(self.row, old["content"])
        self.assertEqual(changed, resolve_unit(self.root, "knowledge:rule", include_content=True)["content"])
        (self.root / ".agent-knowledge/decisions/rule.json").unlink()
        self.assertEqual(self.row, resolve_unit(self.root, self.ref, include_content=True)["content"])

    def test_history_v2_transfer_and_v1_compatibility(self):
        legacy = export_history(self.root)
        self.assertEqual(1, decode_history(legacy)["formatVersion"])
        self.retain()
        data = export_history(self.root)
        self.assertEqual(2, decode_history(data)["formatVersion"])
        with merge_history(self.target, data) as counts:
            self.assertEqual(1, counts["retainedKnowledgeAdded"])
        self.assertEqual(data, export_history(self.target))
        result = rehydrate(self.target, [self.ref])
        self.assertEqual("ok", result["status"], result)
        self.assertEqual(self.row, result["units"][0]["content"])
        with merge_history(self.target, data) as counts:
            self.assertEqual(0, counts["retainedKnowledgeAdded"])
        with merge_history(self.target, legacy):
            pass
        self.assertEqual(data, export_history(self.target))

    def test_corrupt_retention_blocks_preview_and_transfer(self):
        self.retain()
        with closing(sqlite3.connect(journal_path(self.root))) as conn, conn:
            conn.execute(f"UPDATE {TABLE} SET body='{{}}'")
        self.assertEqual("blocked", self.preview()["status"])
        self.assertEqual("unavailable", resolve_unit(self.root, self.ref)["status"])
        with self.assertRaises(HistoryTransferError):
            export_history(self.root)

    def test_retained_history_rollback_and_conflict(self):
        self.retain()
        blob = export_history(self.root)
        with self.assertRaisesRegex(RuntimeError, "restore failed"):
            with merge_history(self.target, blob):
                raise RuntimeError("restore failed")
        self.assertEqual(1, decode_history(export_history(self.target))["formatVersion"])
        # A conflicting retained sequence is rejected before inner restore.
        changed = decode_history(blob)
        changed["retained"][0][4] += " (different attestation)"
        with merge_history(self.target, json.dumps(changed).encode()):
            pass
        with self.assertRaisesRegex(HistoryTransferError, "divergent semantic history"):
            with merge_history(self.target, blob):
                self.fail("divergent retained history must not restore files")


if __name__ == "__main__":
    unittest.main()
