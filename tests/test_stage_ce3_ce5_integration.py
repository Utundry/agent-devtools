from __future__ import annotations

import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_devtools.context.cli import configure_parser as configure_context, main as context_main
from agent_devtools.work.cli import configure_cognition_parser, main_cognition
from agent_devtools.work.context_projection import prepare_context
from agent_devtools.work.journal import events_for_task
from agent_devtools.work.knowledge import load_records, remember
from agent_devtools.work.state import align_task, load_task_state, start_task


class AgentContextIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "agent-tools.json").write_text(
            json.dumps({"version": 1, "work": {"profile": "research"}}), encoding="utf-8"
        )
        self.task = start_task(self.root, goal="Document revision lifecycle", scope=["documents"])
        align_task(self.root, no_material_gaps=True, resolution="ready")
        self.cognition_parser = argparse.ArgumentParser()
        configure_cognition_parser(self.cognition_parser)
        self.context_parser = argparse.ArgumentParser()
        configure_context(self.context_parser)

    def cognition(self, argv, stdin=None):
        out = io.StringIO()
        if stdin is not None:
            from unittest.mock import patch
            with patch("sys.stdin", io.StringIO(stdin)), contextlib.redirect_stdout(out):
                result = main_cognition(self.root, self.cognition_parser.parse_args(argv))
        else:
            with contextlib.redirect_stdout(out):
                result = main_cognition(self.root, self.cognition_parser.parse_args(argv))
        return result, out.getvalue()

    def context(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = context_main(self.root, self.context_parser.parse_args(argv))
        return result, out.getvalue()

    def test_authored_compact_survives_normal_checkpoint(self):
        statement = "A fixed document revision is immutable except for external operational metadata."
        code, output = self.cognition([
            "decision", statement, "--subject", "documents/revision",
            "--summary", "Fixed revisions are immutable.", "--constraint", "Create a successor.",
            "--exception", "External metadata only."
        ])
        self.assertEqual(0, code, output)
        code, output = self.cognition(["checkpoint", "--promote-required", "--json"])
        self.assertEqual(0, code, output)
        records = load_records(self.root)
        self.assertEqual(1, len(records))
        self.assertEqual(statement, records[0]["statement"])
        self.assertEqual({"summary": "Fixed revisions are immutable.",
                          "constraints": ["Create a successor."], "exceptions": ["External metadata only."]},
                         records[0]["compactKnowledge"])
        payload = prepare_context(self.root, stage="orient", budget=1400)
        row = next(item for item in payload["knowledge"] if item["id"] == records[0]["id"])
        self.assertEqual(["External metadata only."], row["exceptions"])
        self.assertEqual(["Create a successor."], row["constraints"])

    def test_batch_preflight_and_authored_cue(self):
        valid = {"kind": "finding", "subject": "documents/revision", "text": "Long observation " * 25,
                 "compactKnowledge": {"summary": "Revision observation.", "exceptions": ["Only signed PDFs."]}}
        invalid = {"kind": "finding", "subject": "documents/other", "text": "Invalid later item",
                   "compactKnowledge": {"exceptions": ["No summary"]}}
        code, output = self.cognition(["batch", "--stdin", "--json"], json.dumps([valid, invalid]))
        self.assertEqual(2, code, output)
        self.assertEqual([], load_task_state(self.root)["findings"])
        code, output = self.cognition(["batch", "--stdin", "--json"], json.dumps([valid]))
        self.assertEqual(0, code, output)
        event = next(e for e in events_for_task(self.root, self.task["taskId"]) if e.get("subject") == valid["subject"])
        saved = remember(self.root, event_id=event["id"])
        self.assertEqual(valid["compactKnowledge"], saved["compactKnowledge"])
        payload = prepare_context(self.root, stage="orient", budget=1400)
        row = next(item for item in payload["knowledge"] if item["id"] == saved["id"])
        self.assertEqual("authored", row["summarySource"])
        self.assertEqual("Revision observation.", row["summary"])
        self.assertEqual(["Only signed PDFs."], row["exceptions"])

    def test_cli_view_receipt_and_machine_contract(self):
        args = ["prepare", "--stage", "orient"]
        code, output = self.context(args)
        self.assertEqual(0, code, output)
        self.assertTrue(output.startswith("CONTEXT · "), output)
        handle = output.splitlines()[0].split(" · ")[1]
        code, output = self.context([*args, "--since", handle])
        self.assertEqual(0, code, output)
        self.assertEqual(f"CONTEXT UNCHANGED · {handle}", output.strip())
        code, output = self.context([*args, "--json"])
        self.assertEqual(0, code, output)
        self.assertEqual("agent-devtools-context-projection", json.loads(output)["format"])
        code, output = self.context([*args, "--details"])
        self.assertEqual(0, code, output)
        self.assertTrue(output.startswith("context projection"), output)
        code, output = self.context([*args, "--since", handle, "--json"])
        self.assertEqual(2, code, output)


if __name__ == "__main__":
    unittest.main()
