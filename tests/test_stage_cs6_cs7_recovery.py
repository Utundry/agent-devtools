from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agent_devtools.work.context_recovery import boundary_receipt, rehydrate
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.history_transfer import (HistoryTransferError, decode_history, export_history,
                                                  guard_preservation, merge_history)
from agent_devtools.work.journal import events_for_task, journal_path
from agent_devtools.work.state import load_task_state, start_task, update_task
from agent_devtools.work.task_history import list_history, pending_boundaries


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
        self.base = Path(temp.name)
        self.source = self.base / "source"
        self.target = self.base / "target"
        self.source.mkdir()
        self.target.mkdir()
        self.a = start_task(self.source, goal="A", constraints=["Keep the exception"])
        update_task(self.source, add_findings=["session-only observation"], add_blockers=["A is not finished"])
        self.a_state = load_task_state(self.source)
        self.task_ref = resolve_unit(self.source, f"task:{self.a['taskId']}")["reference"]
        event = events_for_task(self.source, self.a["taskId"])[0]
        self.event_ref = resolve_unit(self.source, f"event:{self.a['taskId']}:{event['id']}")["reference"]
        self.b = start_task(self.source, goal="B", replace=True)

    def test_roundtrip_exact_old_task_event_and_pending_obligation(self):
        blob = export_history(self.source)
        with merge_history(self.target, blob) as counts:
            self.assertEqual(2, counts["eventsAdded"])
            self.assertEqual(1, counts["taskSnapshotsAdded"])
        self.assertEqual(blob, export_history(self.target))
        report = rehydrate(self.target, [self.task_ref, self.event_ref])
        self.assertEqual("ok", report["status"], report)
        self.assertEqual(self.a_state, report["units"][0]["content"])
        self.assertEqual("session-only observation", report["units"][1]["content"]["text"])
        self.assertEqual(["A is not finished"], pending_boundaries(self.target, current_task_id=self.b["taskId"])[0]["blockers"])
        self.assertIsNone(load_task_state(self.target))

    def test_retry_and_older_prefix_do_not_duplicate_or_erase(self):
        old = export_history(self.source)
        with merge_history(self.target, old):
            pass
        update_task(self.source, add_findings=["new event in B"])
        new = export_history(self.source)
        with merge_history(self.target, new) as counts:
            self.assertEqual(1, counts["eventsAdded"])
        with merge_history(self.target, old) as counts:
            self.assertEqual(0, counts["eventsAdded"])
            self.assertEqual(0, counts["taskSnapshotsAdded"])
        self.assertEqual(new, export_history(self.target))

    def test_independent_history_rejected_before_restore_callback(self):
        start_task(self.target, goal="Independent history")
        update_task(self.target, add_findings=["Different event"])
        original = export_history(self.target)
        with self.assertRaisesRegex(HistoryTransferError, "divergent semantic history"):
            with merge_history(self.target, export_history(self.source), preserve_outgoing=True):
                self.fail("restore must not execute")
        self.assertEqual(original, export_history(self.target))

    def test_restore_failure_rolls_back_both_journal_tables(self):
        with self.assertRaisesRegex(RuntimeError, "restore failed"):
            with merge_history(self.target, export_history(self.source)):
                raise RuntimeError("restore failed")
        self.assertEqual([], decode_history(export_history(self.target))["events"])
        self.assertEqual([], list_history(self.target)["snapshots"])

    def test_force_archives_outgoing_task_without_history_overwrite(self):
        old = start_task(self.target, goal="local task", constraints=["Do not lose this"])
        old_state = load_task_state(self.target)
        with merge_history(self.target, export_history(self.source), preserve_outgoing=True) as counts:
            ref = counts["outgoingTaskReference"]
        self.assertEqual(old_state, resolve_unit(self.target, ref, include_content=True)["content"])
        self.assertEqual(old["taskId"], load_task_state(self.target)["taskId"])
        self.assertEqual(2, len(list_history(self.target)["snapshots"]))

    def test_tampered_snapshot_and_bad_event_metadata_rejected(self):
        payload = decode_history(export_history(self.source))
        payload["snapshots"][0][3] = "{}"
        with self.assertRaises(HistoryTransferError):
            decode_history(json.dumps(payload).encode())
        payload = decode_history(export_history(self.source))
        payload["events"][0][6] = "[]"
        with self.assertRaises(HistoryTransferError):
            decode_history(json.dumps(payload).encode())
        self.assertFalse(journal_path(self.target).exists())

    def test_export_damaged_journal_and_size_limit_fail_closed(self):
        with patch("agent_devtools.work.history_transfer.MAX_BYTES", 128):
            with self.assertRaisesRegex(HistoryTransferError, "limit|exceeds"):
                export_history(self.source)
        with closing(sqlite3.connect(journal_path(self.source))) as conn, conn:
            conn.execute("UPDATE task_boundary_snapshots SET body='{}'")
        with self.assertRaises(HistoryTransferError):
            export_history(self.source)

    def test_empty_export_and_merge_do_not_create_journal(self):
        empty = self.base / "empty"
        empty.mkdir()
        payload = export_history(empty)
        self.assertFalse(journal_path(empty).exists())
        with merge_history(self.target, payload) as counts:
            self.assertEqual(0, counts["eventsAdded"])
        self.assertFalse(journal_path(self.target).exists())

    def test_rehydration_is_exact_all_or_nothing_and_bounded(self):
        good = rehydrate(self.source, [self.task_ref, self.task_ref, self.event_ref])
        self.assertEqual(2, len(good["units"]))
        bad = rehydrate(self.source, [self.task_ref, "task:missing@" + "0" * 64])
        self.assertEqual("blocked", bad["status"])
        self.assertNotIn("units", bad)
        bad = rehydrate(self.source, [self.task_ref], max_bytes=1024)
        self.assertEqual("blocked", bad["status"])
        self.assertNotIn("units", bad)
        with self.assertRaises(ValueError):
            rehydrate(self.source, ["task:" + self.a["taskId"]])

    def test_boundary_receipt_is_not_an_archive_or_host_reset(self):
        before = export_history(self.source)
        receipt = boundary_receipt(self.source, inspect_pending=True)
        self.assertEqual("available", receipt["status"])
        self.assertEqual(1, receipt["pendingTaskBoundaries"])
        self.assertFalse(receipt["changesHostContext"])
        self.assertEqual(before, export_history(self.source))
        self.assertEqual("ok", resolve_unit(self.source, receipt["taskReference"])["status"])
        update_task(self.source, next_step="different")
        self.assertEqual("revision-mismatch", resolve_unit(self.source, receipt["taskReference"])["status"])

    def test_guard_rejects_journal_replacement_and_deletion(self):
        path = self.base / "preservation.zip"
        for member in ("files/.agent-work/semantic-journal.sqlite3", "artifacts/.agent-work/semantic-journal.sqlite3-wal"):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(member, b"untrusted")
            with self.assertRaisesRegex(HistoryTransferError, "semantic journal files"):
                guard_preservation(self.target, path)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("checkpoint.json", json.dumps({"deleted": [{"path": ".agent-work/semantic-journal.sqlite3"}]}))
        with self.assertRaises(HistoryTransferError):
            guard_preservation(self.target, path)


if __name__ == "__main__":
    unittest.main()
