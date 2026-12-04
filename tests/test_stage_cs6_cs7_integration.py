from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_devtools.handoff import HandoffError, create_handoff, inspect_handoff, resume_handoff
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.history_transfer import MEMBER, export_history
from agent_devtools.work.journal import events_for_task
from agent_devtools.work.state import load_task_state, start_task, update_task


class HandoffHistoryIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
        self.base = Path(temp.name)
        self.source = self.base / "source"
        self.target = self.base / "target"
        for root in (self.source, self.target):
            root.mkdir()
            (root / "agent-tools.json").write_text(json.dumps({"version": 1, "work": {"profile": "research"}}), encoding="utf-8")
        self.old = start_task(self.source, goal="A", constraints=["Keep original"])
        update_task(self.source, add_findings=["Old observation"], add_blockers=["A pending"])
        self.task_ref = resolve_unit(self.source, "task:" + self.old["taskId"])["reference"]
        event = events_for_task(self.source, self.old["taskId"])[0]
        self.event_ref = resolve_unit(self.source, f"event:{self.old['taskId']}:{event['id']}")["reference"]
        self.current = start_task(self.source, goal="B", replace=True)
        self.bundle = self.base / "handoff.zip"

    def make_bundle(self):
        return create_handoff(self.source, out=self.bundle, include_context=False)

    def rewrite(self, mutate):
        with zipfile.ZipFile(self.bundle) as archive:
            entries = {name: archive.read(name) for name in archive.namelist() if name != "MANIFEST.sha256"}
        mutate(entries)
        entries["MANIFEST.sha256"] = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(entries.items())).encode()
        path = self.base / "rewritten.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        return path

    def test_real_handoff_history_roundtrip(self):
        created = self.make_bundle()
        self.assertEqual(2, created["semanticHistory"]["events"])
        self.assertEqual(1, inspect_handoff(self.bundle)["semanticHistory"]["taskSnapshots"])
        restored = resume_handoff(self.target, self.bundle, include_context=False)
        self.assertEqual("merged", restored["semanticHistory"]["status"])
        self.assertEqual(self.current["taskId"], load_task_state(self.target)["taskId"])
        self.assertEqual(export_history(self.source), export_history(self.target))
        for ref in (self.task_ref, self.event_ref):
            self.assertEqual(resolve_unit(self.source, ref, include_content=True), resolve_unit(self.target, ref, include_content=True))
        restored = resume_handoff(self.target, self.bundle, include_context=False)
        self.assertEqual(0, restored["semanticHistory"]["eventsAdded"])

    def test_divergence_prevents_filesystem_restore_even_with_force(self):
        self.make_bundle()
        start_task(self.target, goal="Unrelated task")
        update_task(self.target, add_findings=["Different history"])
        with patch("agent_devtools.handoff.restore_preservation") as restore:
            with self.assertRaisesRegex(HandoffError, "divergent semantic history"):
                resume_handoff(self.target, self.bundle, force=True, include_context=False)
            restore.assert_not_called()

    def test_legacy_and_semantic_member_consistency(self):
        self.make_bundle()
        def to_legacy(entries):
            entries.pop(MEMBER)
            meta = json.loads(entries["handoff.json"])
            meta.pop("semanticHistory")
            meta["formatVersion"] = 1
            entries["handoff.json"] = json.dumps(meta).encode()
        legacy = self.rewrite(to_legacy)
        self.assertEqual("not-included-legacy", inspect_handoff(legacy)["semanticHistory"]["status"])
        def drop_only_member(entries):
            entries.pop(MEMBER)
        corrupt = self.rewrite(drop_only_member)
        with self.assertRaisesRegex(HandoffError, "member/metadata mismatch"):
            inspect_handoff(corrupt)

    def test_context_cli_batch_and_explicit_begin_recovery(self):
        from agent_devtools.context.cli import configure_parser, main
        from agent_devtools.work.cli import configure_begin_parser, main_begin
        # CS6 exact revisions may be recovered even without a new task.
        parser = argparse.ArgumentParser()
        configure_parser(parser)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(0, main(self.source, parser.parse_args(["rehydrate", self.task_ref, self.event_ref])))
        self.assertEqual(2, len(json.loads(out.getvalue())["units"]))
        parser = argparse.ArgumentParser()
        configure_begin_parser(parser)
        out = io.StringIO()
        with redirect_stdout(out):
            code = main_begin(self.source, parser.parse_args(["--recover-context", "--json"]))
        self.assertEqual(0, code, out.getvalue())
        payload = json.loads(out.getvalue())
        self.assertIsNone(payload["contextProjection"])
        preview = payload["recoveredContext"]["preview"]
        self.assertEqual(self.old["taskId"], preview["pendingTaskBoundaries"][0]["taskId"])
        self.assertFalse(payload["recoveredContext"]["changesHostContext"])


if __name__ == "__main__":
    unittest.main()
