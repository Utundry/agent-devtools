"""Run against the complete Agent DevTools source checkout."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_devtools import cli
from agent_devtools.work.context_projection import context_efficiency_status, prepare_context
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
from agent_devtools.work.state import align_task, start_task, update_task


class ContextAccountingIntegrationTests(unittest.TestCase):
    def test_repeat_knowledge_across_task_change_and_changed_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "agent-tools.json").write_text(json.dumps({"version": 1, "work": {"profile": "research"}}), encoding="utf-8")
            state = start_task(root, goal="Evaluate a migration", scope=["migration"])
            align_task(root, no_material_gaps=True, resolution="ready")
            record = {
                "format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
                "id": "migration-rule", "kind": "decision", "subject": "migration/rule",
                "status": "active", "lifecycleStatus": "active", "statement": "Preserve the authoritative source.",
                "scope": ["migration"], "anchors": [], "supersedes": [], "sourceRefs": [],
                "evidenceRefs": [], "changedFiles": [], "sourceSession": {},
            }
            path = root / ".agent-knowledge" / "decisions" / "migration-rule.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(record), encoding="utf-8")
            first = prepare_context(root, stage="orient")
            self.assertTrue(first["knowledge"])
            self.assertFalse(first["efficiency"]["repeatedProjection"])
            second = prepare_context(root, stage="orient")
            self.assertTrue(second["efficiency"]["repeatedProjection"])
            update_task(root, next_step="Inspect evidence")
            third = prepare_context(root, stage="orient")
            self.assertFalse(third["efficiency"]["repeatedProjection"])
            stats = context_efficiency_status(root, state["taskId"])["contextAccounting"]
            self.assertEqual(3, stats["measuredProjections"])
            self.assertEqual(2, stats["repeatCounts"]["knowledgeContent"])
            self.assertEqual(1, stats["repeatCounts"]["canonicalProjection"])
            record["statement"] = "Preserve the authoritative source and its checksum."
            path.write_text(json.dumps(record), encoding="utf-8")
            prepare_context(root, stage="orient")
            stats = context_efficiency_status(root, state["taskId"])["contextAccounting"]
            self.assertEqual(4, stats["measuredProjections"])
            self.assertEqual(2, stats["repeatCounts"]["knowledgeContent"])
            self.assertEqual(0, stats["unmeasuredProjections"])

    def test_empty_status_and_no_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            status = context_efficiency_status(root)
            self.assertFalse(status["trackingAvailable"])
            self.assertEqual(0, status["contextAccounting"]["measuredProjections"])
            self.assertFalse((root / ".agent-work" / "context-usage.sqlite3").exists())

    def test_cli_counts_text_output_without_changing_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def run(args):
                print("Привет")
                import sys
                print("Warning 😀", file=sys.stderr)
                return 0
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.object(cli, "_main_impl", side_effect=run), patch.object(cli, "discover_project_root", return_value=root):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    self.assertEqual(0, cli.main(["context", "prepare"]))
            self.assertEqual("Привет\n", stdout.getvalue())
            self.assertEqual("Warning 😀\n", stderr.getvalue())
            row = json.loads((root / ".agent-work" / "cli-overhead.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(len(stdout.getvalue().encode("utf-8")), row["stdoutBytes"])
            self.assertEqual(len(stderr.getvalue().encode("utf-8")), row["stderrBytes"])
            self.assertEqual(len(stdout.getvalue()), row["stdoutCharacters"])
            self.assertEqual(len(stderr.getvalue()), row["stderrCharacters"])
            self.assertIsNone(row["actualModelTokens"])


if __name__ == "__main__":
    unittest.main()
