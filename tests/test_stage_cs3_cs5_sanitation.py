from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from agent_devtools.work.context_sanitation import build_sanitation, _reference
from agent_devtools.work.journal import journal_path
from agent_devtools.work.state import start_task, align_task, update_task, complete_task, load_task_state
from agent_devtools.work.task_history import archive_task, pending_boundaries, TaskHistoryError
from agent_devtools.work.context_units import resolve_unit


class MaskFixture:
    """Use the real mapping protocol; real policy integration is tested separately."""
    def classify(self, scopes):
        if not scopes or "unknown" in scopes:
            return SimpleNamespace(state="UNKNOWN", mask=0)
        if "global" in scopes:
            return SimpleNamespace(state="GLOBAL", mask=0)
        return SimpleNamespace(state="SCOPED", mask=sum({"docs": 1, "release": 2, "core": 4}[s] for s in set(scopes)))

    def record(self, record):
        return self.classify(record.get("scope", []))

    def expand(self, task):
        return task.mask | 4


def record(ident, kind="finding", status="confirmed", **extra):
    return {"id": ident, "kind": kind, "status": status, "subject": ident,
            "statement": f"Full semantic content of {ident}.", "scope": ["release"],
            "lifecycleStatus": "active", "sourceSession": {}, "evidenceRefs": [],
            "sourceRefs": [], **extra}


def cue(row):
    return {"id": row["id"], "kind": row["kind"], "subject": row["subject"],
            "statement": row["statement"], "mode": "full", "score": 17,
            "scope": row["scope"], "reason": ["example"]}


class SanitationTests(unittest.TestCase):
    def setUp(self):
        self.state = {"taskId": "current", "status": "active", "goal": "Current task",
                      "taskAlignment": {"status": "clarification-required", "materialGaps": ["must clarify"]},
                      "verification": ["unverified"], "evidence": []}
        self.closeout = {"taskId": "current", "requiredPromotions": [{"eventId": "E", "text": "unpromoted requirement"}]}
        self.rows = [record("decision", "decision", "active"),
                     record("requirement", "requirement", "active", scope=[]),
                     record("question", "open_question", "open"),
                     record("assumption", "assumption", "active"),
                     record("same-task", sourceSession={"taskId": "current"}),
                     record("ordinary", statement="Long historical finding " * 180),
                     record("unknown", scope=[]), record("global", scope=["global"]),
                     record("dependent", scope=["core"]),
                     record("qualified", compactKnowledge={"summary": "short", "exceptions": ["not for old records"]}),
                     record("evidence", "evidence", "active"),
                     record("historical", "decision", "active", lifecycleStatus="superseded")]
        self.base = {"task": {"taskId": "current", "currentObjective": "Current task", "constraints": ["keep constraint"],
                              "blockers": ["active blocker"], "requirements": ["local requirement"], "activeScope": ["docs"]},
                     "operational": {"requiredBeforeNextStage": ["verify"], "nextSafeAction": "clarify"},
                     "scope": ["docs"], "stage": "orient", "query": "Current task", "paths": [], "omitted": {},
                     "knowledge": [cue(r) for r in self.rows if r["id"] in {"decision", "ordinary", "unknown", "global", "dependent", "qualified", "evidence"}],
                     "possiblyRelated": [cue(self.rows[2])]}

    def run_report(self, **options):
        args = dict(baseline=self.base, records=self.rows,
                    lifecycle={r["id"]: r["lifecycleStatus"] for r in self.rows},
                    statuses={r["id"]: r["status"] for r in self.rows},
                    state=self.state, closeout=self.closeout, pending_tasks=[], mapping=MaskFixture())
        args.update(options)
        return build_sanitation(**args)

    def test_shadow_never_changes_input_or_emits_preview(self):
        before = deepcopy((self.base, self.rows, self.state, self.closeout))
        report = self.run_report()
        self.assertEqual("ok", report["status"])
        self.assertEqual(before, (self.base, self.rows, self.state, self.closeout))
        self.assertNotIn("preview", report)
        self.assertFalse(report["changesRetrieval"])
        self.assertFalse(report["changesHostContext"])
        self.assertEqual(0, report["counts"]["explicitlyDeferred"])
        self.assertEqual(0, report["counts"]["unaccountedLosses"])

    def test_protection_is_independent_of_scope_budget_and_rank(self):
        preview = self.run_report(include_preview=True)["preview"]
        by_id = {r["id"]: r for r in preview["protectedKnowledge"]}
        self.assertEqual({"decision", "requirement", "question", "assumption", "same-task", "qualified"}, set(by_id))
        self.assertEqual(["not for old records"], by_id["qualified"]["exceptions"])
        self.assertEqual("Full semantic content of requirement.", by_id["requirement"]["statement"])
        self.assertEqual(self.state["taskAlignment"], preview["task"]["taskAlignment"])
        self.assertEqual(self.closeout["requiredPromotions"], preview["operational"]["requiredPromotions"])
        self.assertEqual(["active blocker"], preview["task"]["blockers"])
        self.assertNotIn("decision", {r["id"] for r in preview["knowledge"]})
        self.assertNotIn("question", {r["id"] for r in preview["possiblyRelated"]})

    def test_advisory_only_for_disjoint_unprotected_findings(self):
        result = self.run_report(include_preview=True)
        self.assertEqual([_reference(self.rows[5])], [r["reference"] for r in result["advisory"]["candidates"]])
        self.assertIn("ordinary", {r["id"] for r in result["preview"]["knowledge"]})
        self.assertEqual([], self.run_report(mapping=None)["advisory"]["candidates"])

    def test_explicit_revision_bound_deferral_and_negative_or_positive_savings(self):
        ref = _reference(self.rows[5])
        report = self.run_report(include_preview=True, defer=[ref])
        self.assertEqual("ok", report["status"])
        self.assertEqual([ref], report["preview"]["deferredReferences"])
        self.assertNotIn("ordinary", {r["id"] for r in report["preview"]["knowledge"]})
        self.assertEqual(0, report["counts"]["unaccountedLosses"])
        self.assertEqual(1, report["counts"]["explicitlyDeferred"])
        self.assertIsNone(report["actualModelTokens"])
        self.assertEqual(report["volumes"]["baselineAgentViewJson"]["utf8Bytes"] - report["volumes"]["candidateWorkingSetJson"]["utf8Bytes"], report["volumes"]["utf8BytesSaved"])
        self.rows[5]["statement"] += "Changed at the same ID."
        result = self.run_report(include_preview=True, defer=[ref])
        self.assertEqual("blocked", result["status"])
        self.assertNotIn("preview", result)

    def test_protected_and_unversioned_references_rejected(self):
        for ref in (_reference(self.rows[0]), _reference(self.rows[9]), _reference(self.rows[10]), "knowledge:ordinary", "task:current"):
            with self.subTest(ref=ref):
                result = self.run_report(include_preview=True, defer=[ref])
                self.assertEqual("blocked", result["status"])
                self.assertNotIn("preview", result)
        self.assertEqual("blocked", self.run_report(defer=[_reference(self.rows[5])])["status"])

    def test_explicit_source_dependency_protected(self):
        self.rows[0]["evidenceRefs"] = [_reference(self.rows[5])]
        result = self.run_report(include_preview=True)
        row = next(r for r in result["preview"]["protectedKnowledge"] if r["id"] == "ordinary")
        self.assertEqual("explicit-source-or-evidence-reference", row["protectionReason"])
        self.assertEqual("blocked", self.run_report(include_preview=True, defer=[_reference(self.rows[5])])["status"])

    def test_overflow_is_visible_and_never_truncated(self):
        result = self.run_report(protected_budget=128, include_preview=True)
        self.assertEqual("blocked", result["status"])
        self.assertTrue(result["protected"]["overflow"])
        self.assertNotIn("preview", result)
        self.assertEqual(6, result["protected"]["records"])
        self.assertTrue(any("nothing truncated" in e for e in result["errors"]))

    def test_missing_state_closeout_archive_and_source_are_blocking(self):
        for options in ({"state": None}, {"closeout": None}, {"pending_tasks": None}, {"records": self.rows[1:]}):
            with self.subTest(options=options.keys()):
                result = self.run_report(include_preview=True, **options)
                self.assertEqual("blocked", result["status"])
                self.assertNotIn("preview", result)

    def test_pending_boundary_included_in_budget_and_preview(self):
        pending = [{"reference": "task:old@" + "a" * 64, "goal": "Other task", "blockers": ["pending obligation"], "evidence": []}]
        result = self.run_report(include_preview=True, pending_tasks=pending)
        self.assertEqual(pending, result["preview"]["pendingTaskBoundaries"])
        self.assertEqual(1, result["protected"]["pendingTaskBoundaries"])
        self.assertGreater(result["protected"]["volume"]["utf8Bytes"], self.run_report()["protected"]["volume"]["utf8Bytes"])


class PendingBoundaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)

    def test_unfinished_archived_task_survives_switch(self):
        start_task(self.root, goal="A", constraints=["never lose A"], definition_of_done=["test A"], next_step="continue A")
        update_task(self.root, add_blockers=["open blocker"], add_requirements=["pending requirement"])
        a = load_task_state(self.root)
        b = start_task(self.root, goal="B", replace=True)
        pending = pending_boundaries(self.root, current_task_id=b["taskId"])
        self.assertEqual(1, len(pending))
        self.assertEqual(a["taskId"], pending[0]["taskId"])
        self.assertEqual(["open blocker"], pending[0]["blockers"])
        self.assertEqual(["pending requirement"], pending[0]["requirements"])
        self.assertEqual(a, resolve_unit(self.root, pending[0]["reference"], include_content=True)["content"])
        self.assertEqual(b["taskId"], load_task_state(self.root)["taskId"])

    def test_latest_boundary_not_stale_predecessor_and_pending_review(self):
        start_task(self.root, goal="A")
        align_task(self.root, no_material_gaps=True)
        active = load_task_state(self.root)
        archive_task(self.root, active, reason="replace")
        complete_task(self.root, summary="done")
        completed = load_task_state(self.root)
        archive_task(self.root, completed, reason="replace")
        self.assertEqual([], pending_boundaries(self.root, current_task_id="other"))
        completed["completionReview"] = {"acceptanceReview": "pending"}
        archive_task(self.root, completed, reason="replace")
        pending = pending_boundaries(self.root, current_task_id="other")
        self.assertEqual(1, len(pending))
        self.assertEqual("pending", pending[0]["completionReview"]["acceptanceReview"])
        self.assertEqual([], pending_boundaries(self.root, current_task_id=active["taskId"]))

    def test_corrupted_latest_boundary_cannot_be_ignored(self):
        start_task(self.root, goal="A")
        start_task(self.root, goal="B", replace=True)
        with sqlite3.connect(journal_path(self.root)) as conn:
            conn.execute("UPDATE task_boundary_snapshots SET body='{}'")
        with self.assertRaises(TaskHistoryError):
            pending_boundaries(self.root, current_task_id="other")


if __name__ == "__main__":
    unittest.main()
