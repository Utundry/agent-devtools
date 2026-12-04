from __future__ import annotations

import argparse
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from agent_devtools.context.cli import configure_parser, main
from agent_devtools.handoff import create_handoff, resume_handoff
from agent_devtools.work.context_projection import last_projection_path, prepare_context
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
from agent_devtools.work.state import start_task, align_task, update_task
from agent_devtools.work.task_history import pending_boundaries


class LayeredIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
        self.base = Path(temp.name)
        self.root = self.base / "source"
        self.root.mkdir()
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
        old = start_task(self.root, goal="Release packaging", scope=["release"])
        update_task(self.root, add_blockers=["Pending release review"])
        self.old_ref = resolve_unit(self.root, "task:" + old["taskId"])["reference"]
        self.current = start_task(self.root, goal="Typography layout", scope=["docs"], replace=True)
        align_task(self.root, no_material_gaps=True)
        record = self.root / ".agent-knowledge/decisions/packaging.json"
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({
            "format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
            "id": "packaging", "kind": "decision", "subject": "release/packaging",
            "statement": "Preserve packaging signature.", "scope": ["release"],
            "status": "active", "lifecycleStatus": "active", "sourceSession": {},
            "anchors": [], "sourceRefs": [], "evidenceRefs": [], "supersedes": [], "changedFiles": [],
        }), encoding="utf-8")
        self.ref = resolve_unit(self.root, "knowledge:packaging")["reference"]
        self.parser = argparse.ArgumentParser()
        configure_parser(self.parser)

    def cli(self, argv, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(self.root, self.parser.parse_args(argv))
        self.assertEqual(expected, code, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue())

    def test_cli_obligation_discharge_changes_residency_without_changing_canonical_projection(self):
        prepare_context(self.root, stage="orient")
        before = last_projection_path(self.root).read_bytes()
        self.cli(["retain", self.ref, "--reason", "Only release packaging applies."])
        self.assertEqual(1, self.cli(["obligations"])["count"])
        pinned = self.cli(["sanitize", "--layered"])
        self.assertEqual(0, pinned["preview"]["reserveSummary"]["count"], pinned)
        receipt = self.cli(["obligation", self.old_ref, "--status", "fulfilled", "--reason", "Reviewed all work",
                            "--evidence", "Acceptance report"])
        self.assertTrue(receipt["added"])
        self.assertEqual(0, self.cli(["obligations"])["count"])
        preview = self.cli(["sanitize", "--layered"])
        summary = preview["preview"]["reserveSummary"]
        self.assertEqual(1, summary["count"], preview)
        self.assertNotIn("reserveManifest", preview)
        manifest = self.cli(["sanitize", "--reserve-manifest", summary["fingerprint"]])
        self.assertEqual(self.ref, manifest["manifest"]["entries"][0]["reference"])
        self.assertEqual(before, last_projection_path(self.root).read_bytes())
        update_task(self.root, changed_files=["release/pack.py"])
        self.assertEqual("blocked", self.cli(["sanitize", "--reserve-manifest", summary["fingerprint"]], 2)["status"])
        restored = self.cli(["sanitize", "--layered"])
        self.assertEqual(0, restored["preview"]["reserveSummary"]["count"])
        self.assertIn("packaging", {r["id"] for k in ("pinnedKnowledge", "protectedKnowledge") for r in restored["preview"][k]})

    def test_real_handoff_retains_terminal_disposition(self):
        receipt = self.cli(["obligation", self.old_ref, "--status", "cancelled", "--reason", "User withdrew request",
                            "--user-approved"])
        target = self.base / "target"
        target.mkdir()
        bundle = self.base / "handoff.zip"
        create_handoff(self.root, out=bundle, include_context=False)
        resume_handoff(target, bundle, include_context=False)
        self.assertEqual([], pending_boundaries(target, current_task_id=self.current["taskId"]))
        ref = receipt["disposition"]["eventReference"]
        self.assertEqual(resolve_unit(self.root, ref, include_content=True), resolve_unit(target, ref, include_content=True))


if __name__ == "__main__":
    unittest.main()
