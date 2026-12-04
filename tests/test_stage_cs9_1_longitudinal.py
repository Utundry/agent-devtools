from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from scripts.qualify_context_runtime import (INSTRUCTIONS, approval, init_workspace, knowledge_record,
                                             protected_rows, run_qualification, write_json)
from agent_devtools.handoff import HandoffError, create_handoff, resume_handoff
from agent_devtools.work.context_recovery import rehydrate
from agent_devtools.work.context_residency import retain_knowledge
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.history_transfer import export_history
from agent_devtools.work.host_context import HostContextAdapter, HostContextError
from agent_devtools.work.journal import journal_path
from agent_devtools.work.state import align_task, load_task_state, start_task, update_task
from agent_devtools.workspace_snapshot import create_snapshot


class LongitudinalTests(unittest.TestCase):
    def test_return_after_fifty_turns_and_real_handoff(self):
        # Full canonical retrieval and preservation; only model transport simulated.
        report = run_qualification(turns=80, user_chars=120, assistant_chars=180)
        self.assertEqual("pass", report["status"])
        self.assertEqual(80, report["checks"]["global-invariant"])
        self.assertEqual(80, report["checks"]["exact-transport-input"])
        self.assertEqual({"task-drift": 1, "knowledge-drift": 1, "foreign-session": 1}, report["rejectedPlans"])
        self.assertEqual(3, report["checks"]["exact-unit-transfer-parity"])
        self.assertGreater(report["volumes"]["utf8BytesSaved"], 0)
        self.assertIsNone(report["actualModelUsage"])
        self.assertFalse(report["semanticQualityMeasured"])

    def test_unrelated_protected_corpus_does_not_expand_reserve_manifest_in_input(self):
        report = run_qualification(turns=20, reserve_records=64)
        self.assertEqual(20, report["checks"]["extra-reserve-retained"])
        self.assertTrue(all(row["reserveCount"] >= 64 for row in report["trace"]))
        self.assertEqual(20, report["checks"]["compact-reserve-only"])


class FaultQualificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
        self.base = Path(temp.name)
        self.root = self.base / "source"
        init_workspace(self.root)
        start_task(self.root, goal="Typography layout", scope=["docs"])
        align_task(self.root, no_material_gaps=True)
        self.ref = knowledge_record(self.root, "packaging", "release", "Preserve packaging signature.")
        retain_knowledge(self.root, [self.ref], reason="Fixture: release packaging only")
        self.host = HostContextAdapter(self.root, instructions=INSTRUCTIONS,
                                       history=[{"role": "user", "content": "Continue typography"}])

    def establish_input(self):
        plan = self.host.prepare()
        self.host.replace(plan, approval=approval(plan))
        return self.host.active_input

    def test_corrupt_retained_revision_stops_replacement_and_batch_recovery(self):
        before = self.establish_input()
        self.assertEqual(1, before["contextData"]["reserveSummary"]["count"])
        plan = self.host.prepare()
        with closing(sqlite3.connect(journal_path(self.root))) as conn, conn:
            conn.execute("UPDATE context_retained_knowledge SET body='{}'")
        with self.assertRaisesRegex(HostContextError, "retained residency unavailable"):
            self.host.replace(plan, approval=approval(plan), transport=lambda _: self.fail("unexpected transport"))
        self.assertEqual(before, self.host.active_input)
        batch = rehydrate(self.root, [self.ref])
        self.assertEqual("blocked", batch["status"])
        self.assertNotIn("units", batch)

    def test_protected_overflow_stops_replacement_without_truncating(self):
        before = self.establish_input()
        knowledge_record(self.root, "large-rule", "project", "Protected: " + "x" * 20000)
        with self.assertRaisesRegex(HostContextError, "protected context exceeds budget"):
            self.host.prepare()
        self.assertEqual(before, self.host.active_input)
        plan = self.host.prepare(protected_budget=12000)
        self.assertEqual(20011, len(protected_rows(plan["request"])["large-rule"]["statement"]))

    def test_divergent_history_preserves_target_even_with_force(self):
        update_task(self.root, add_findings=["Source observation"])
        bundle = self.base / "handoff.zip"
        create_handoff(self.root, out=bundle, include_context=False)
        target = self.base / "target"
        init_workspace(target)
        start_task(target, goal="Independent work")
        update_task(target, add_findings=["Different observation"])
        before, history = load_task_state(target), export_history(target)
        with self.assertRaisesRegex(HandoffError, "divergent semantic history"):
            resume_handoff(target, bundle, force=True, include_context=False)
        self.assertEqual(before, load_task_state(target))
        self.assertEqual(history, export_history(target))
        self.assertFalse((target / ".agent-knowledge").exists())

    def test_filesystem_conflict_rolls_back_journal_merge(self):
        update_task(self.root, add_findings=["Source observation"])
        bundle = self.base / "handoff.zip"
        create_handoff(self.root, out=bundle, include_context=False)
        target = self.base / "target"
        target.mkdir()
        # No independent semantic history, but a conflicting preserved artifact.
        config = target / "agent-tools.json"
        config.write_text('{"conflicting": true}', encoding="utf-8")
        before = export_history(target)
        with self.assertRaisesRegex(HandoffError, "restore conflicts"):
            resume_handoff(target, bundle, include_context=False)
        self.assertEqual(before, export_history(target))
        self.assertEqual('{"conflicting": true}', config.read_text(encoding="utf-8"))
        self.assertIsNone(load_task_state(target))

    def test_sensitive_filename_collision_fails_handoff_not_secret_exclusion(self):
        # A harmless decision fixture, NOT actual credentials. The ordinary
        # snapshot exclusion remains enabled, but handoff must not silently lose it.
        reference = knowledge_record(self.root, "credentials", "auth", "Reject expired session credentials.")
        (self.root / ".env").write_text("FIXTURE_SECRET=not-a-real-secret", encoding="utf-8")
        snapshot = self.base / "ordinary.zip"
        create_snapshot(self.root, out=snapshot)
        import zipfile
        with zipfile.ZipFile(snapshot) as archive:
            self.assertNotIn("artifacts/.env", archive.namelist())
            self.assertNotIn("artifacts/.agent-knowledge/decisions/credentials.json", archive.namelist())
        bundle = self.base / "handoff.zip"
        with self.assertRaisesRegex(HandoffError, "omits 1 canonical knowledge file"):
            create_handoff(self.root, out=bundle, include_context=False)
        self.assertFalse(bundle.exists())
        path = self.root / ".agent-knowledge/decisions/credentials.json"
        path.rename(path.with_name("auth-policy.json"))
        create_handoff(self.root, out=bundle, include_context=False)
        target = self.base / "target"
        target.mkdir()
        resume_handoff(target, bundle, include_context=False)
        self.assertFalse((target / ".env").exists())
        self.assertEqual(resolve_unit(self.root, reference, include_content=True),
                         resolve_unit(target, reference, include_content=True))

    def test_explicit_knowledge_exclusion_blocks_new_handoff(self):
        config = self.root / "agent-tools.json"
        import json
        value = json.loads(config.read_text(encoding="utf-8"))
        value["preserve"] = {"exclude": [".agent-knowledge/**"]}
        write_json(config, value)
        bundle = self.base / "handoff.zip"
        # Existing output is not destroyed by a rejected replacement.
        bundle.write_bytes(b"previous archive fixture")
        with self.assertRaisesRegex(HandoffError, "canonical knowledge file"):
            create_handoff(self.root, out=bundle, include_context=False)
        self.assertEqual(b"previous archive fixture", bundle.read_bytes())


if __name__ == "__main__":
    unittest.main()
