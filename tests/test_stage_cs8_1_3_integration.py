from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools.context.cli import configure_parser, main
from agent_devtools.handoff import create_handoff, inspect_handoff, resume_handoff
from agent_devtools.work.context_projection import last_projection_path, prepare_context
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
from agent_devtools.work.state import start_task, align_task, update_task


class ResidencyIntegrationTests(unittest.TestCase):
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
        start_task(self.root, goal="Typography layout", scope=["docs"])
        align_task(self.root, no_material_gaps=True)
        self.record = self.root / ".agent-knowledge/decisions/packaging.json"
        self.record.parent.mkdir(parents=True)
        self.record.write_text(json.dumps({
            "format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
            "id": "packaging", "kind": "decision", "subject": "release/packaging",
            "statement": "Preserve packaging signature.", "scope": ["release"],
            "status": "active", "lifecycleStatus": "active", "sourceSession": {},
            "anchors": [], "sourceRefs": [], "evidenceRefs": [], "supersedes": [], "changedFiles": [],
        }), encoding="utf-8")
        self.ref = resolve_unit(self.root, "knowledge:packaging")["reference"]
        self.parser = argparse.ArgumentParser()
        configure_parser(self.parser)

    def cli(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(self.root, self.parser.parse_args(argv))
        self.assertEqual(0, code, out.getvalue())
        return json.loads(out.getvalue())

    def test_cli_retained_residency_and_path_restoration(self):
        prepare_context(self.root, stage="orient")
        previous = last_projection_path(self.root).read_bytes()
        self.assertEqual(1, self.cli(["retain", self.ref, "--reason", "Only release packaging applies."])["added"])
        preview = self.cli(["sanitize", "--preview", "--residency"])
        self.assertEqual(1, preview["residency"]["protectedDeferred"], preview)
        self.assertEqual(self.ref, preview["preview"]["protectedReserve"][0]["reference"])
        self.assertEqual(previous, last_projection_path(self.root).read_bytes())
        update_task(self.root, changed_files=["release/pack.py"])
        restored = self.cli(["sanitize", "--preview", "--residency"])
        self.assertEqual(0, restored["residency"]["protectedDeferred"])
        self.assertEqual("packaging", restored["preview"]["protectedKnowledge"][0]["id"])

    def test_handoff_includes_retained_revision_when_live_record_absent(self):
        old = resolve_unit(self.root, self.ref, include_content=True)["content"]
        self.cli(["retain", self.ref, "--reason", "Only release packaging applies."])
        self.record.unlink()
        target = self.base / "target"
        target.mkdir()
        bundle = self.base / "handoff.zip"
        created = create_handoff(self.root, out=bundle, include_context=False)
        self.assertEqual(1, created["semanticHistory"]["retainedKnowledge"])
        self.assertEqual(1, inspect_handoff(bundle)["semanticHistory"]["retainedKnowledge"])
        restored = resume_handoff(target, bundle, include_context=False)
        self.assertEqual(1, restored["semanticHistory"]["retainedKnowledgeAdded"])
        resolved = resolve_unit(target, self.ref, include_content=True)
        self.assertEqual("historical-retained-revision", resolved["validity"])
        self.assertEqual(old, resolved["content"])


if __name__ == "__main__":
    unittest.main()
