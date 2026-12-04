from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools.context.cli import configure_parser, main
from agent_devtools.work.context_projection import last_projection_path, prepare_context, usage_path
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
from agent_devtools.work.state import align_task, load_task_state, start_task, update_task


class SanitationIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
        (self.root / "agent-tools.json").write_text(json.dumps({
            "version": 1, "work": {"profile": "research"},
            "check": {"policy": "agent-check.policy.json", "suiteOrder": ["tests"],
                      "commands": {"tests": {"argv": ["{python}", "-V"]}}},
        }), encoding="utf-8")
        (self.root / "agent-check.policy.json").write_text(json.dumps({
            "format": "agent-devtools-check-policy", "formatVersion": 1,
            "features": {"docs": {"affects": []}, "release": {"affects": []}},
            "sources": [{"patterns": ["docs/**"], "impact": ["docs"]}],
            "suites": {"tests": {"impact": ["docs", "release"]}},
            "profiles": {"affected": {"selection": "affected", "suites": ["tests"]}},
            "knowledgeRelevance": {"version": 1, "scopeMap": {"documents": ["docs"], "release-tooling": ["release"]}},
        }), encoding="utf-8")
        self.old = start_task(self.root, goal="Prior release", scope=["release-tooling"])
        update_task(self.root, add_blockers=["review prior release"], add_requirements=["retain acceptance evidence"])
        self.current = start_task(self.root, goal="Document revision lifecycle", scope=["documents"], replace=True)
        align_task(self.root, no_material_gaps=True)
        update_task(self.root, add_requirements=["Protect the original source"],
                    semantic_subjects={"requirements": "documents/original"})
        self.write_record("unrelated-decision", "decision", "release-tooling/identity", "Keep original release provenance.", ["release-tooling"], "active")
        self.write_record("ordinary", "finding", "documents/preview", "Preview fixture is deterministic.", ["documents"], "confirmed")
        self.parser = argparse.ArgumentParser()
        configure_parser(self.parser)

    def write_record(self, ident, kind, subject, statement, scope, status):
        path = self.root / ".agent-knowledge" / (kind + "s") / (ident + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
            "id": ident, "kind": kind, "subject": subject, "statement": statement,
            "scope": scope, "status": status, "lifecycleStatus": "active",
            "confidence": "high", "sourceSession": {}, "anchors": [], "sourceRefs": [],
            "evidenceRefs": [], "supersedes": [], "changedFiles": [],
            "createdAtUtc": "2026-10-19T00:00:00Z", "updatedAtUtc": "2026-10-19T00:00:00Z",
        }), encoding="utf-8")

    def run_cli(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(self.root, self.parser.parse_args(argv))
        return code, out.getvalue()

    def test_preview_keeps_authority_and_does_not_publish_legacy_projection(self):
        baseline = prepare_context(self.root, stage="orient", budget=1400)
        self.assertIn("ordinary", {r["id"] for r in baseline["knowledge"]})
        prior_projection = last_projection_path(self.root).read_bytes()
        with contextlib.closing(sqlite3.connect(usage_path(self.root))) as conn:
            count = conn.execute("SELECT COUNT(*) FROM context_projections").fetchone()[0]
        ref = resolve_unit(self.root, "knowledge:ordinary")["reference"]
        report = prepare_context(self.root, stage="orient", budget=1400, sanitation={
            "include_preview": True, "defer": [ref],
        })
        self.assertEqual("ok", report["status"], report)
        view = report["preview"]
        self.assertIn("unrelated-decision", {r["id"] for r in view["protectedKnowledge"]})
        self.assertNotIn("ordinary", {r["id"] for r in view["knowledge"]})
        self.assertEqual([ref], view["deferredReferences"])
        self.assertEqual("ok", resolve_unit(self.root, ref, include_content=True)["status"])
        self.assertEqual("Protect the original source", view["operational"]["requiredPromotions"][0]["text"])
        self.assertEqual(["review prior release"], view["pendingTaskBoundaries"][0]["blockers"])
        self.assertEqual(self.old["taskId"], view["pendingTaskBoundaries"][0]["taskId"])
        self.assertEqual(self.current["taskId"], load_task_state(self.root)["taskId"])
        self.assertEqual(prior_projection, last_projection_path(self.root).read_bytes())
        with contextlib.closing(sqlite3.connect(usage_path(self.root))) as conn:
            self.assertEqual(count, conn.execute("SELECT COUNT(*) FROM context_projections").fetchone()[0])

    def test_cli_shadow_preview_and_revision_mismatch(self):
        code, output = self.run_cli(["sanitize", "--json"])
        self.assertEqual(0, code, output)
        self.assertNotIn("preview", json.loads(output))
        ref = resolve_unit(self.root, "knowledge:ordinary")["reference"]
        code, output = self.run_cli(["sanitize", "--preview", "--defer", ref])
        self.assertEqual(0, code, output)
        self.assertEqual([ref], json.loads(output)["preview"]["deferredReferences"])
        self.write_record("ordinary", "finding", "documents/preview", "Changed fixture.", ["documents"], "confirmed")
        code, output = self.run_cli(["sanitize", "--preview", "--defer", ref])
        self.assertEqual(2, code, output)
        self.assertNotIn("preview", json.loads(output))
        code, output = self.run_cli(["prepare", "--json"])
        self.assertEqual(0, code, output)
        self.assertEqual("agent-devtools-context-projection", json.loads(output)["format"])


if __name__ == "__main__":
    unittest.main()
