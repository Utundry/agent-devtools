from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agent_devtools.work.boundary_obligations import (BoundaryObligationError, list_obligations,
                                                      record_disposition, KIND)
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.history_transfer import HistoryTransferError, decode_history, export_history, merge_history
from agent_devtools.work.journal import append_event, events_for_task, journal_path, SemanticJournalError
from agent_devtools.work.projection_delta import fingerprint
from agent_devtools.work.state import start_task, update_task, load_task_state, align_task, complete_task, utc_now
from agent_devtools.work.task_history import archive_task, pending_boundaries, TaskHistoryError


class BoundaryObligationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(temp.name) / "source"
        self.target = Path(temp.name) / "target"
        self.root.mkdir()
        self.target.mkdir()
        self.a = start_task(self.root, goal="A", scope=["release"], definition_of_done=["Deliver"], constraints=["Keep original"])
        update_task(self.root, add_blockers=["Pending evidence"])
        self.old = load_task_state(self.root)
        self.ref = "task:" + self.a["taskId"] + "@" + fingerprint(self.old)
        self.b = start_task(self.root, goal="B", scope=["docs"], replace=True)

    def pending(self):
        return pending_boundaries(self.root, current_task_id=load_task_state(self.root)["taskId"])

    def record(self, status, **kwargs):
        return record_disposition(self.root, self.ref, status=status, reason="Reviewed boundary obligations", **kwargs)

    def test_fulfill_keeps_archive_and_current_unchanged_idempotently(self):
        self.assertEqual(1, len(self.pending()))
        current = load_task_state(self.root)
        receipt = self.record("fulfilled", evidence=["verified acceptance report"])
        self.assertTrue(receipt["added"])
        self.assertEqual([], self.pending())
        self.assertEqual(self.old, resolve_unit(self.root, self.ref, include_content=True)["content"])
        self.assertEqual(current, load_task_state(self.root))
        event = resolve_unit(self.root, receipt["disposition"]["eventReference"], include_content=True)
        self.assertEqual(KIND, event["content"]["kind"])
        blob = export_history(self.root)
        self.assertFalse(self.record("fulfilled", evidence=["verified acceptance report"])["added"])
        self.assertEqual(blob, export_history(self.root))

    def test_blocked_and_delegated_remain_pending_then_reopen(self):
        self.record("blocked")
        self.assertEqual("blocked", self.pending()[0]["obligationDisposition"]["status"])
        self.record("delegated", delegate="QA operator")
        row = self.pending()[0]
        self.assertEqual("QA operator", row["obligationDisposition"]["delegate"])
        self.assertEqual(["Pending evidence"], row["blockers"])
        self.record("cancelled", user_approved=True)
        self.assertEqual([], self.pending())
        self.record("open")
        self.assertEqual("open", list_obligations(self.root)["items"][0]["status"])

    def test_invalid_requests_do_not_append(self):
        original = export_history(self.root)
        for status, opts in (("fulfilled", {}), ("cancelled", {}), ("delegated", {}), ("superseded", {}),
                             ("blocked", {"delegate": "not applicable"}), ("open", {"evidence": ["", "bad"]})):
            with self.subTest(status=status), self.assertRaises(BoundaryObligationError):
                self.record(status, **opts)
        for ref in (self.ref.split("@")[0], "task:missing@" + "0" * 64,
                    "task:" + self.b["taskId"] + "@" + fingerprint(self.b)):
            with self.assertRaises(BoundaryObligationError):
                record_disposition(self.root, ref, status="open", reason="bad target")
        with self.assertRaises(SemanticJournalError):
            append_event(self.root, task_id=self.a["taskId"], kind=KIND, text="bypass", created_at_utc=utc_now())
        self.assertEqual(original, export_history(self.root))

    def test_disposition_does_not_apply_to_new_snapshot(self):
        self.record("cancelled", user_approved=True)
        newer = {**self.old, "nextStep": "newly identified work"}
        new_ref = archive_task(self.root, newer, reason="replace")
        self.assertNotEqual(self.ref, new_ref)
        self.assertEqual(new_ref, self.pending()[0]["reference"])
        self.assertNotIn("obligationDisposition", self.pending()[0])
        with self.assertRaisesRegex(BoundaryObligationError, "latest"):
            self.record("open")

    def test_supersession_requires_newer_unresolved_archived_successor(self):
        b = load_task_state(self.root)
        b_ref = "task:" + b["taskId"] + "@" + fingerprint(b)
        with self.assertRaises(BoundaryObligationError):
            self.record("superseded", successor=b_ref)
        start_task(self.root, goal="C", replace=True)
        receipt = self.record("superseded", successor=b_ref)
        self.assertEqual(b_ref, receipt["disposition"]["successor"])
        self.assertEqual([b_ref], [r["reference"] for r in self.pending()])
        with self.assertRaises(BoundaryObligationError):
            record_disposition(self.root, b_ref, status="superseded", reason="cycle", successor=self.ref)

    def test_completed_no_pending_cannot_be_reopened_as_obligation(self):
        align_task(self.root, no_material_gaps=True)
        b = complete_task(self.root, summary="B delivered")
        b_ref = "task:" + b["taskId"] + "@" + fingerprint(b)
        start_task(self.root, goal="C", replace=True)
        with self.assertRaisesRegex(BoundaryObligationError, "no unresolved"):
            record_disposition(self.root, b_ref, status="open", reason="not a task reactivation")

    def test_history_transfer_preserves_disposition_and_rejects_missing_anchor(self):
        self.record("fulfilled", evidence=["acceptance"])
        data = export_history(self.root)
        with merge_history(self.target, data):
            pass
        self.assertEqual(data, export_history(self.target))
        self.assertEqual([], pending_boundaries(self.target, current_task_id=""))
        invalid = decode_history(data)
        invalid["snapshots"] = []
        with self.assertRaisesRegex(HistoryTransferError, "snapshot missing"):
            decode_history(json.dumps(invalid).encode())

    def test_corrupt_disposition_is_not_evidence_of_closure(self):
        self.record("cancelled", user_approved=True)
        with closing(sqlite3.connect(journal_path(self.root))) as conn, conn:
            conn.execute("UPDATE semantic_events SET metadata_json='{}' WHERE kind=?", (KIND,))
        with self.assertRaises(TaskHistoryError):
            self.pending()
        with self.assertRaises(HistoryTransferError):
            export_history(self.root)

    def test_projection_list_is_bounded_and_preserves_pending_count(self):
        start_task(self.root, goal="C", replace=True)
        first = list_obligations(self.root, limit=1)
        self.assertEqual(2, first["count"])
        self.assertEqual(1, first["nextOffset"])
        second = list_obligations(self.root, limit=1, offset=first["nextOffset"])
        self.assertNotEqual(first["items"][0]["reference"], second["items"][0]["reference"])
        self.assertIsNone(second["nextOffset"])


if __name__ == "__main__":
    unittest.main()
