"""AX1: fewer routine calls without bypassing semantic or verification gates."""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from agent_devtools.work import cli as work_cli


class FrictionUnitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path('.')
        self.payload = {"format": "agent-devtools-cognition-batch", "formatVersion": 1,
                        "count": 2, "byKind": {"decision": 2}, "knowledgeWarnings": [],
                        "recorded": [{"id": "evt-1"}, {"id": "evt-2"}]}
        self.before = {"requiredPromotions": [{"eventId": "evt-1"}, {"eventId": "evt-2"}],
                       "advisoryCandidates": [{"eventId": "advisory"}], "clean": False}
        self.after = {**self.before, "requiredPromotions": [], "clean": True}

    def batch(self, *, promote=False, json_output=True):
        args = argparse.Namespace(cognition_command="batch", promote_required=promote,
                                  json_output=json_output)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = work_cli.main_cognition(self.root, args)
        return rc, json.loads(out.getvalue()) if json_output else out.getvalue()

    def test_flag_is_explicit_and_old_batch_unchanged(self):
        parser = argparse.ArgumentParser()
        work_cli.configure_cognition_parser(parser)
        self.assertFalse(parser.parse_args(["batch", "--stdin"]).promote_required)
        self.assertTrue(parser.parse_args(["batch", "--stdin", "--promote-required"]).promote_required)
        self.assertIn("agent cognition decision", parser.format_help())
        with patch.object(work_cli, "_record_cognition_batch", return_value=deepcopy(self.payload)) as capture, \
             patch.object(work_cli, "semantic_checkpoint") as checkpoint, \
             patch.object(work_cli, "remember_knowledge") as remember:
            rc, payload = self.batch()
        self.assertEqual(0, rc)
        self.assertEqual(self.payload, payload)
        capture.assert_called_once()
        checkpoint.assert_not_called()
        remember.assert_not_called()

    def test_combined_capture_promotes_only_required_candidates(self):
        with patch.object(work_cli, "_record_cognition_batch", return_value=deepcopy(self.payload)) as capture, \
             patch.object(work_cli, "semantic_checkpoint", side_effect=[self.before, self.after]) as checkpoint, \
             patch.object(work_cli, "remember_knowledge", side_effect=[{"id": "k-1"}, {"id": "k-2"}]) as remember:
            rc, payload = self.batch(promote=True)
        self.assertEqual(0, rc)
        self.assertEqual(self.payload["recorded"], payload["recorded"])
        self.assertTrue(payload["captureCommitted"])
        self.assertEqual({"mode": "required-explicit", "beforeRequired": 2, "promoted": ["k-1", "k-2"],
                          "status": "ok", "remainingRequired": 0}, payload["promotion"])
        self.assertEqual(["evt-1", "evt-2"], [call.kwargs["event_id"] for call in remember.call_args_list])
        capture.assert_called_once()
        self.assertEqual(2, checkpoint.call_count)

    def test_zero_required_does_not_rescan(self):
        with patch.object(work_cli, "semantic_checkpoint", return_value=self.after) as checkpoint, \
             patch.object(work_cli, "remember_knowledge") as remember:
            report = work_cli._promote_checkpoint_required(self.root, [])
        checkpoint.assert_called_once_with(self.root)
        remember.assert_not_called()
        self.assertEqual(0, report["promotion"]["beforeRequired"])
        self.assertEqual([], report["promotion"]["promoted"])

    def test_failed_promotion_returns_capture_receipt_and_safe_recovery(self):
        for json_output in (True, False):
            with self.subTest(json_output=json_output), \
                 patch.object(work_cli, "_record_cognition_batch", return_value=deepcopy(self.payload)) as capture, \
                 patch.object(work_cli, "semantic_checkpoint", return_value=self.before), \
                 patch.object(work_cli, "remember_knowledge", side_effect=[{"id": "k-1"}, OSError("fixture write failed")]):
                rc, result = self.batch(promote=True, json_output=json_output)
            self.assertEqual(2, rc)
            capture.assert_called_once()
            if json_output:
                self.assertTrue(result["captureCommitted"])
                self.assertEqual(self.payload["recorded"], result["recorded"])
                self.assertEqual("blocked", result["promotion"]["status"])
                self.assertEqual(["k-1"], result["promotion"]["promoted"])
                self.assertEqual("agent cognition checkpoint", result["promotion"]["nextCommand"])
            else:
                self.assertIn("Capture committed; do not replay batch", result)
                self.assertIn("agent cognition checkpoint", result)

    def test_remaining_required_does_not_claim_success(self):
        payload = deepcopy(self.payload)
        with patch.object(work_cli, "semantic_checkpoint", side_effect=[self.before, self.before]), \
             patch.object(work_cli, "remember_knowledge", side_effect=[{"id": "k-1"}, {"id": "k-2"}]):
            rc = work_cli._batch_promotion(self.root, payload)
        self.assertEqual(1, rc)
        self.assertEqual("pending", payload["promotion"]["status"])
        self.assertEqual(2, payload["promotion"]["remainingRequired"])
        self.assertTrue(payload["captureCommitted"])

    def test_missing_review_reports_only_missing_field_without_verification(self):
        args = argparse.Namespace(work_command="complete", knowledge_review="unchanged",
                                  acceptance_review=None, review_note="Reviewed", json_output=True)
        out = io.StringIO()
        with patch.object(work_cli, "load_task_state", return_value={"status": "active"}), \
             patch.object(work_cli, "complete_work") as complete, redirect_stdout(out):
            rc = work_cli.main_work(self.root, args)
        self.assertEqual(2, rc)
        complete.assert_not_called()
        self.assertIn("no checks executed", out.getvalue())
        self.assertIn("--acceptance-review 'accepted|pending|not-applicable'", out.getvalue())
        self.assertNotIn("--knowledge-review", out.getvalue())
        self.assertNotIn("--review-note", out.getvalue())


class FrictionIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)

    def init_task(self, profile="research"):
        from agent_devtools.work.state import start_task, align_task
        (self.root / "agent-tools.json").write_text(json.dumps({
            "version": 1, "work": {"profile": profile}}), encoding="utf-8")
        start_task(self.root, goal="AX fixture", scope=["architecture"])
        align_task(self.root, no_material_gaps=True)

    def cognition(self, argv, rows=None):
        parser = argparse.ArgumentParser()
        work_cli.configure_cognition_parser(parser)
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(rows, ensure_ascii=False))), redirect_stdout(out):
            code = work_cli.main_cognition(self.root, parser.parse_args([*argv, "--json"]))
        return code, json.loads(out.getvalue())

    def test_real_batch_promotion_includes_earlier_required_and_excludes_advisory(self):
        from agent_devtools.work.knowledge import load_records
        from agent_devtools.work.semantic_closeout import semantic_checkpoint
        self.init_task()
        code, _ = self.cognition(["decision", "Preserve exact IDs", "--subject", "architecture/identity"])
        self.assertEqual(0, code)
        code, receipt = self.cognition(["batch", "--stdin", "--promote-required"], [
            {"kind": "requirement", "subject": "architecture/format", "text": "Keep the existing JSON format"},
            {"kind": "finding", "subject": "architecture/latency", "text": "Review latency later"},
            {"kind": "observation", "text": "Session-only note"},
        ])
        self.assertEqual(0, code, receipt)
        self.assertEqual(3, receipt["count"])
        self.assertEqual(2, len(receipt["promotion"]["promoted"]))
        self.assertEqual({"Preserve exact IDs", "Keep the existing JSON format"},
                         {record["statement"] for record in load_records(self.root)})
        checkpoint = semantic_checkpoint(self.root)
        self.assertTrue(checkpoint["clean"])
        self.assertEqual(1, len(checkpoint["advisoryCandidates"]))

    def test_real_partial_promotion_resumes_checkpoint_without_recapture(self):
        from agent_devtools.work.knowledge import load_records, remember
        from agent_devtools.work.semantic_closeout import semantic_checkpoint
        self.init_task()
        called = []
        def fail_second(root, *, event_id):
            called.append(event_id)
            if len(called) == 2:
                raise work_cli.KnowledgeError("fixture promotion failure")
            return remember(root, event_id=event_id)
        rows = [
            {"kind": "decision", "subject": "architecture/a", "text": "Keep format A"},
            {"kind": "decision", "subject": "architecture/b", "text": "Keep format B"},
        ]
        with patch.object(work_cli, "remember_knowledge", side_effect=fail_second):
            code, receipt = self.cognition(["batch", "--stdin", "--promote-required"], rows)
        self.assertEqual(2, code, receipt)
        self.assertTrue(receipt["captureCommitted"])
        self.assertEqual(1, len(load_records(self.root)))
        before = semantic_checkpoint(self.root)
        self.assertEqual(1, len(before["requiredPromotions"]))
        code, result = self.cognition(["checkpoint", "--promote-required"])
        self.assertEqual(0, code, result)
        self.assertEqual(2, len(load_records(self.root)))
        self.assertTrue(result["clean"])
        self.assertEqual(before["byKind"]["decision"], result["byKind"]["decision"])

    def test_native_full_fallback_report_reused_by_completion_without_git(self):
        """Use actual project-native subprocesses, not a mock of the freshness gate."""
        from agent_devtools.check.cli import configure_parser, command_run
        from agent_devtools.work.completion import complete_work
        self.init_task("development")
        config_path = self.root / "agent-tools.json"
        config = json.loads(config_path.read_text())
        features = {key: {"affects": []} for key in ("src", "docs")}
        code = ("from pathlib import Path; import sys; "
                "p=Path('.agent-work')/(sys.argv[1]+'.calls'); "
                "p.write_text(str(int(p.read_text())+1 if p.exists() else 1))")
        config["ignore"] = [".agent-work/**", ".agent-cache/**"]
        config["check"] = {"policy": "agent-check.policy.json", "suiteOrder": list(features),
                           "commands": {name: {"argv": [sys.executable, "-c", code, name],
                                                "inputs": [name + "/**"], "cache": False}
                                        for name in features}}
        config_path.write_text(json.dumps(config))
        (self.root / "agent-check.policy.json").write_text(json.dumps({
            "format": "agent-devtools-check-policy", "formatVersion": 1,
            "features": features,
            "sources": [{"patterns": ["**"], "impact": ["src"]}],
            "suites": {name: {"impact": [name]} for name in features},
            "profiles": {"affected": {"selection": "affected", "suites": list(features), "always": []}},
        }))
        for name in features:
            (self.root / name).mkdir()
            (self.root / name / "item.txt").write_text("original")
        parser = argparse.ArgumentParser()
        configure_parser(parser)
        out = io.StringIO()
        with redirect_stdout(out):
            code = command_run(self.root, parser.parse_args(["run", "--profile", "affected", "--json"]))
        self.assertEqual(0, code, out.getvalue())
        report = json.loads(out.getvalue())
        self.assertTrue(report["selection"]["fallbackFull"])
        self.assertEqual(set(features), set(report["checks"]))
        result = complete_work(self.root)
        self.assertEqual("reused", result["verificationAction"])
        self.assertFalse(result["verificationPerformed"])
        self.assertEqual(report["runDirectory"], result["latestVerification"]["runDirectory"])
        for name in features:
            self.assertEqual("1", (self.root / ".agent-work" / (name + ".calls")).read_text())
        (self.root / "src/item.txt").write_text("changed")
        result = complete_work(self.root)
        self.assertTrue(result["verificationPerformed"])
        self.assertEqual("executed", result["verificationAction"])
        for name in features:
            self.assertEqual("2", (self.root / ".agent-work" / (name + ".calls")).read_text())

    def test_unknown_cognition_type_gives_example_without_recording(self):
        from agent_devtools.cli import _main_impl
        out = io.StringIO()
        with redirect_stderr(out), self.assertRaises(SystemExit) as exc:
            _main_impl(["cognition", "untyped prose"])
        self.assertEqual(2, exc.exception.code)
        self.assertIn("agent cognition observation 'Note'", out.getvalue())

    def test_onboarding_and_capabilities_expose_convenience_not_new_required_phase(self):
        from agent_devtools.onboarding import managed_block
        from agent_devtools.workflow import capabilities, workflow_contract
        self.init_task()
        block = managed_block()
        from agent_devtools.work.context_projection import expand_context
        self.assertIn("cognition:", block)
        cognition = expand_context(Path.cwd(), "instruction:cognition")["record"]["statement"]
        self.assertIn("knowledge:", block)
        knowledge = expand_context(Path.cwd(), "instruction:knowledge")["record"]["statement"]
        self.assertIn("cognition batch --stdin --promote-required", knowledge)
        self.assertIn("check run --profile affected", block)
        self.assertIn("--knowledge-review", block)
        self.assertIn("checkpoint only when semantic closeout needs review", cognition)
        self.assertTrue(capabilities(self.root)["commands"]["cognition"]["batchPromoteRequired"])
        self.assertEqual(["begin", "work", "checkpoint", "complete"],
                         workflow_contract(self.root)["routineRoute"]["canonicalRoutine"])


if __name__ == "__main__":
    unittest.main()
