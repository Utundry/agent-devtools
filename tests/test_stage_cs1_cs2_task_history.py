from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agent_devtools.work.context_units import parse_reference, resolve_unit
from agent_devtools.work.journal import events_for_task, journal_path
from agent_devtools.work.state import (TaskStateError, align_task, clear_task, complete_task,
                                       load_task_state, start_task, task_state_path, update_task)
from agent_devtools.work.task_history import (TaskHistoryError, archive_task, list_history,
                                              read_archived_task)


class TaskHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)

    def start(self, goal="A", **kwargs):
        return start_task(self.root, goal=goal, **kwargs)

    def test_a_b_a_recovery_including_local_cognition(self):
        a = self.start("Разработка A", scope=["core"], constraints=["Do not lose the exception"],
                       definition_of_done=["test A"], next_step="continue A")
        align_task(self.root, no_material_gaps=True, resolution="ready")
        update_task(self.root, add_findings=["session-only observation"],
                    add_open_questions=["unresolved A"], add_blockers=["block A"],
                    add_requirements=["requirement A"], summary="progress A")
        old = load_task_state(self.root)
        event = events_for_task(self.root, a["taskId"])[0]
        ref = resolve_unit(self.root, f"task:{a['taskId']}")["reference"]
        event_ref = resolve_unit(self.root, f"event:{a['taskId']}:{event['id']}")["reference"]
        b = self.start("B", replace=True, scope=["docs"])
        recovered = resolve_unit(self.root, ref, include_content=True)
        self.assertEqual("task-history", recovered["source"])
        self.assertEqual(old, recovered["content"])
        self.assertEqual(event, resolve_unit(self.root, event_ref, include_content=True)["content"])
        self.assertEqual(b["taskId"], load_task_state(self.root)["taskId"])
        self.assertEqual(1, len(list_history(self.root)["snapshots"]))

    def test_followup_does_not_create_archive(self):
        self.start()
        update_task(self.root, add_findings=["follow-up"])
        self.assertEqual([], list_history(self.root)["snapshots"])
        with self.assertRaises(TaskStateError):
            self.start("B")
        self.assertEqual([], list_history(self.root)["snapshots"])

    def test_completed_and_clear_boundary(self):
        a = self.start()
        align_task(self.root, no_material_gaps=True)
        complete_task(self.root, summary="finished")
        self.assertEqual([], list_history(self.root)["snapshots"])
        self.assertTrue(clear_task(self.root))
        self.assertFalse(clear_task(self.root))
        self.assertIsNone(load_task_state(self.root))
        row = list_history(self.root)["snapshots"][0]
        self.assertEqual("clear", row["reason"])
        self.assertEqual("completed", row["taskStatus"])
        self.assertEqual("finished", read_archived_task(self.root, a["taskId"])["summary"])

    def test_boundary_write_failure_retains_current_bytes(self):
        self.start()
        before = task_state_path(self.root).read_bytes()
        journal_path(self.root).mkdir()
        for action in (lambda: self.start("B", replace=True), lambda: clear_task(self.root)):
            with self.assertRaisesRegex(TaskStateError, "current task retained"):
                action()
            self.assertEqual(before, task_state_path(self.root).read_bytes())

    def test_retry_after_replacement_write_failure_is_idempotent(self):
        self.start()
        before = load_task_state(self.root)
        with patch("agent_devtools.work.state.atomic_json_write", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.start("B", replace=True)
        self.assertEqual(before, load_task_state(self.root))
        self.assertEqual(1, len(list_history(self.root)["snapshots"]))
        self.start("B", replace=True)
        self.assertEqual(1, len(list_history(self.root)["snapshots"]))

    def test_current_change_during_archive_is_detected(self):
        self.start()
        def interleaved(root, state, *, reason):
            ref = archive_task(root, state, reason=reason)
            update_task(root, next_step="interleaved update")
            return ref
        with patch("agent_devtools.work.task_history.archive_task", side_effect=interleaved):
            with self.assertRaisesRegex(TaskStateError, "changed during archival"):
                self.start("B", replace=True)
        self.assertEqual("interleaved update", load_task_state(self.root)["nextStep"])

    def test_distinct_revisions_remain_immutable(self):
        a = self.start()
        one = archive_task(self.root, load_task_state(self.root), reason="replace")
        update_task(self.root, next_step="different revision")
        two = archive_task(self.root, load_task_state(self.root), reason="replace")
        self.assertNotEqual(one, two)
        self.assertEqual("", resolve_unit(self.root, one, include_content=True)["content"]["nextStep"])
        self.assertEqual("different revision", read_archived_task(self.root, a["taskId"])["nextStep"])
        self.assertEqual(2, len(list_history(self.root)["snapshots"]))

    def test_corrupt_archive_never_overwrites_or_recovers(self):
        a = self.start()
        old = load_task_state(self.root)
        ref = archive_task(self.root, old, reason="replace")
        with closing(sqlite3.connect(journal_path(self.root))) as conn, conn:
            conn.execute("UPDATE task_boundary_snapshots SET body='{}'")
        with self.assertRaises(TaskHistoryError):
            archive_task(self.root, old, reason="replace")
        with self.assertRaises(TaskStateError):
            self.start("B", replace=True)
        self.assertEqual(a["taskId"], load_task_state(self.root)["taskId"])
        self.assertEqual("unavailable", list_history(self.root)["snapshots"][0]["recovery"])
        # A current exact copy is still recoverable; the corrupt archive is not used.
        self.assertEqual("current-task", resolve_unit(self.root, ref)["source"])
        task_state_path(self.root).unlink()
        self.assertEqual("unavailable", resolve_unit(self.root, ref)["status"])

    def test_pagination_and_legacy_journal(self):
        self.start()
        update_task(self.root, add_findings=["legacy journal"])
        self.assertEqual([], list_history(self.root)["snapshots"])
        with closing(sqlite3.connect(journal_path(self.root))) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='task_boundary_snapshots'").fetchone())
        for i in range(5):
            self.start(f"task {i}", replace=True)
        refs = []
        page = list_history(self.root, limit=2)
        while True:
            refs.extend(item["reference"] for item in page["snapshots"])
            if not page["more"]:
                break
            page = list_history(self.root, limit=2, before=page["nextBefore"])
        self.assertEqual(5, len(set(refs)))
        with self.assertRaises(TaskHistoryError):
            list_history(self.root, limit=101)

    def test_archived_task_independent_of_corrupt_current_state(self):
        self.start()
        self.start("B", replace=True)
        ref = list_history(self.root)["snapshots"][0]["reference"]
        task_state_path(self.root).write_text("invalid json", encoding="utf-8")
        self.assertEqual("ok", resolve_unit(self.root, ref)["status"])

    def test_exact_ref_never_substitutes_changed_current_content(self):
        a = self.start()
        first = resolve_unit(self.root, f"task:{a['taskId']}")
        self.assertNotIn("content", first)
        update_task(self.root, next_step="new")
        result = resolve_unit(self.root, first["reference"], include_content=True)
        self.assertEqual("revision-mismatch", result["status"])
        self.assertNotIn("content", result)
        self.assertEqual("missing", resolve_unit(self.root, "task:absent")["status"])

    def test_event_corrupt_metadata_and_task_identity(self):
        a = self.start(scope=["context"])
        update_task(self.root, add_findings=["observation"])
        event = events_for_task(self.root, a["taskId"])[0]
        ref = f"event:{a['taskId']}:{event['id']}"
        self.assertEqual(["context"], resolve_unit(self.root, ref)["scope"])
        self.assertEqual("missing", resolve_unit(self.root, f"event:wrong-task:{event['id']}")["status"])
        with closing(sqlite3.connect(journal_path(self.root))) as conn, conn:
            conn.execute("UPDATE semantic_events SET metadata_json='invalid'")
        self.assertEqual("unavailable", resolve_unit(self.root, ref)["status"])

    def test_reference_validation(self):
        for ref in ("file:secret", "task:../x", "task:..", "event:x", "task:a@bad", "knowledge:x@y@z", "event:a:b:c"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                parse_reference(ref)


class KnowledgeAndCliIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)

    def test_knowledge_identity_and_effective_lifecycle(self):
        from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
        def write(ident, text, supersedes=()):
            path = self.root / ".agent-knowledge" / "decisions" / f"{ident}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
                "id": ident, "kind": "decision", "subject": "context/retention", "statement": text,
                "status": "active", "scope": ["context"], "supersedes": list(supersedes)}), encoding="utf-8")
        write("k1", "Original")
        ref = resolve_unit(self.root, "knowledge:k1")["reference"]
        write("k2", "Successor", ["k1"])
        historical = resolve_unit(self.root, ref, include_content=True)
        self.assertEqual("superseded", historical["validity"])
        self.assertEqual("Original", historical["content"]["statement"])
        write("k1", "Edited in place")
        self.assertEqual("revision-mismatch", resolve_unit(self.root, ref)["status"])

    def test_cli_history_and_content(self):
        import argparse
        import io
        from contextlib import redirect_stdout
        from agent_devtools.context.cli import configure_parser, main
        parser = argparse.ArgumentParser()
        configure_parser(parser)
        start_task(self.root, goal="A")
        start_task(self.root, goal="B", replace=True)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(0, main(self.root, parser.parse_args(["task-history", "--json"])))
        ref = json.loads(out.getvalue())["snapshots"][0]["reference"]
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(0, main(self.root, parser.parse_args(["unit", ref, "--content"])))
        self.assertEqual("A", json.loads(out.getvalue())["content"]["goal"])


if __name__ == "__main__":
    unittest.main()
