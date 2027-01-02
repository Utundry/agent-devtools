from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_devtools import cli
from agent_devtools.check.cli import command_run
from agent_devtools.context.config import load_context_config
from agent_devtools.work.completion import complete_work
from agent_devtools.work.state import TaskStateError, align_task, load_task_state, start_task, update_task


@unittest.skipUnless(shutil.which("git"), "Git is required")
class RoutineCompletionTests(unittest.TestCase):
    def test_config_impact_tracks_timing_without_weakening_selection(self):
        from agent_devtools.check.config_impact import explain
        plan = argparse.Namespace(fallback_full=True,source_classification={"agent-tools.json":["global"]})
        args = argparse.Namespace(base=None,config=None,changed=[])
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        config["relatedProjects"] = [{"id":"example","relation":"test"}]
        path.write_text(json.dumps(config))
        info = explain(self.root,plan,args)
        self.assertEqual(info["timing"],"changed-since-begin")
        self.assertEqual(info["sections"],["relatedProjects"])
        self.new_task()
        self.assertEqual(explain(self.root,plan,args)["timing"],"unchanged-since-begin")
        self.assertTrue(plan.fallback_full)
        args.base="HEAD~1"
        self.assertIsNone(explain(self.root,plan,args))

    def test_delegated_check_end_to_end(self):
        import sys
        import time
        script = Path(__file__).resolve().parents[1] / "agent.py"
        def invoke(*args):
            return subprocess.run([sys.executable, str(script), *args], cwd=self.root, timeout=15,
                                  capture_output=True, text=True, check=True)
        start = invoke("delegate", "check", "--background", "--json")
        job = json.loads(start.stdout)["job"]
        for _ in range(50):
            from agent_devtools import delegate
            status = delegate._result(self.root,job)
            if status["status"] == "pass":
                break
            time.sleep(.05)
        self.assertEqual("pass", status["status"])
        self.assertEqual(2, status["checks"])
        self.assertTrue(Path(status["report"]).is_file())
        self.assertNotIn("Background:",invoke("work","report","--json").stderr)
        self.assertIn("Background: PASS",invoke("work","status").stderr)
        self.assertNotIn("Background:",invoke("work","status").stderr)
        self.assertEqual("pass",json.loads(invoke("delegate","status",job,"--json").stdout)["status"])
        self.assertEqual("reused",complete_work(self.root)["verificationAction"])
        self.assertEqual(1,self.calls("src"))

    def test_delegation_freshness_and_failure(self):
        from agent_devtools import delegate
        args = argparse.Namespace(background=False, notify=None)
        result = delegate._start(self.root,args)
        self.assertEqual(result["status"],"pass")
        self.assertEqual(delegate._start(self.root,args)["reused"],2)
        (self.root/"src/item.txt").write_text("FAIL")
        self.assertEqual(delegate._result(self.root,result["job"])["status"],"stale")
        failed = delegate._start(self.root,args)
        self.assertEqual(failed["status"],"fail")
        self.assertEqual(failed["failed"],["src"])
        self.new_task()
        self.assertIsNone(delegate._result(self.root,failed["job"]))

    def test_delegation_delivery_policy(self):
        from agent_devtools import delegate
        args = argparse.Namespace(background=True, notify="escalate")
        for mode, text, expected in (("silent","FAIL",False), ("escalate","ok",False),
                                     ("escalate","FAIL",True), ("summary","ok",True)):
            (self.root/"src/item.txt").write_text(text)
            args.notify = mode
            with patch.object(delegate.subprocess, "Popen"):
                job = delegate._start(self.root,args)["job"]
            delegate.worker(self.root,job)
            notice = delegate._result(self.root,consume=True,pending_only=True)
            self.assertEqual(expected, bool(notice))
            self.assertIsNone(delegate._result(self.root,consume=True,pending_only=True))

    def test_delegation_reservation_and_crash(self):
        from agent_devtools import delegate
        args = argparse.Namespace(background=True, notify="escalate")
        with patch.object(delegate.subprocess, "Popen"):
            job = delegate._start(self.root,args)["job"]
        wait = delegate.wait_for_check
        with patch.object(delegate, "wait_for_check", side_effect=lambda root, task: wait(root, task, timeout=0)), \
                self.assertRaisesRegex(TaskStateError,"still running"):
            complete_work(self.root)
        with self.assertRaisesRegex(TaskStateError,"in progress"):
            delegate._start(self.root,args)
        with patch.object(delegate.time,"time",return_value=1e12):
            self.assertEqual(delegate._result(self.root,job)["status"],"interrupted")
        delegate.worker(self.root,job)
        self.assertEqual(0,self.calls("src"))

    def test_navigation_only_keeps_application_checks_and_other_global_changes(self):
        from agent_devtools.check.cli import _selection
        path = self.root/"agent-tools.json"
        config = json.loads(path.read_text())
        config["projectId"] = "sample"
        path.write_text(json.dumps(config))
        policy = self.root/"agent-check.policy.json"
        rules = json.loads(policy.read_text())
        rules["sources"].append(dict(patterns=["agent-tools.json"],impact=["global"]))
        rules["relatedProjectsImpact"] = "navigation-only"
        policy.write_text(json.dumps(rules))
        self.commit()
        config["relatedProjects"] = [{"id":"other","relation":"test"}]
        path.write_text(json.dumps(config))
        self.new_task()
        def plan():
            return _selection(self.root,argparse.Namespace(profile="affected",base=None,config=None,changed=[]))[1]
        self.assertTrue(plan().selected)
        (self.root/"src/item.txt").write_text("new code")
        self.assertFalse(plan().fallback_full)
        self.assertEqual(["src"], [x["id"] for x in plan().selected])
        config["relatedProjects"][0]["relation"]="changed"
        path.write_text(json.dumps(config))
        self.assertTrue(plan().fallback_full)
        config["languageProfile"]={"primary":"en"}
        path.write_text(json.dumps(config))
        self.new_task()
        self.assertTrue(plan().fallback_full)

    def test_inherited_links_explicit_policy_and_freshness(self):
        from agent_devtools.check.cli import _selection
        from agent_devtools.check.freshness import validated_check_report
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        config["projectId"] = "sample"
        path.write_text(json.dumps(config))
        policy = self.root / "agent-check.policy.json"
        rules = json.loads(policy.read_text())
        rules["sources"].append(dict(patterns=["agent-tools.json"], impact=["global"]))
        rules["relatedProjectsImpact"] = ["docs"]
        policy.write_text(json.dumps(rules))
        self.commit()
        config["relatedProjects"] = [{"id":"other","relation":"test"}]
        path.write_text(json.dumps(config))
        args = argparse.Namespace(profile="affected",base=None,config=None,changed=[])
        def plan():
            return _selection(self.root,args)[1]
        self.assertTrue(plan().fallback_full)
        self.new_task()
        self.assertEqual(["docs"], [r["id"] for r in plan().selected])
        args.changed = ["agent-tools.json"]
        self.assertTrue(plan().fallback_full)
        args.changed = []
        self.assertEqual("executed", complete_work(self.root)["verificationAction"])
        self.assertEqual(0, self.calls("src"))
        self.assertEqual(1, self.calls("docs"))
        config["ignore"].append("extra/**")
        path.write_text(json.dumps(config))
        self.new_task()
        self.assertTrue(plan().fallback_full)
        with self.assertRaises(TaskStateError):
            validated_check_report(self.root, load_task_state(self.root), allow_previous=True)

    def test_report_task_scope_and_live_check(self):
        import os
        from agent_devtools.work.cli import _work_report
        from agent_devtools.core.workspace import WORKSPACE_FORMAT
        complete_work(self.root)
        def status():
            return _work_report(self.root)["verification"]
        self.assertEqual("pass",status()["latest"]["status"])
        self.new_task()
        self.assertIsNone(status()["latest"])
        path = self.root/".agent-work/active.json"
        path.write_text(json.dumps(dict(format=WORKSPACE_FORMAT,status="running",pid=os.getpid())))
        with patch("agent_devtools.core.workspace.pid_alive",return_value=False):
            self.assertIsNone(status()["running"])
            self.assertIsNone(status()["latest"])
        self.assertTrue(status()["running"])
        self.assertIsNone(status()["latest"])
        self.assertTrue(path.exists())

    def test_external_artifact_after_native_closeout(self):
        from agent_devtools.work.verification import record_external_verification
        from agent_devtools.work.cli import _work_report
        path = self.root / "build.log"
        path.write_text("pass")
        record_external_verification(self.root, label="builder", tool="native", status="pass",
                                     artifacts=["build.log"], summary="build")
        result = complete_work(self.root)
        self.assertEqual("executed", result["verificationAction"])
        report = _work_report(self.root)
        self.assertEqual("current", report["externalEvidence"][0]["artifacts"][0]["status"])
        path.write_text("modified")
        self.assertEqual("changed", _work_report(self.root)["externalEvidence"][0]["artifacts"][0]["status"])
        self.new_task()
        self.assertEqual([], _work_report(self.root)["externalEvidence"])

    def test_config_view_only_reuses_unchanged_files(self):
        from agent_devtools.core.config_view import config_view, config_text
        path = self.root / "agent-tools.json"
        with patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
            with config_view():
                self.assertEqual(config_text(path), config_text(path))
                self.assertEqual(1, read.call_count)
                path.write_text("{}")
                self.assertEqual("{}", config_text(path))
            config_text(path)
            self.assertEqual(3, read.call_count)

    def test_dirty_boundaries_include_index_and_new_files(self):
        path = self.root / "src/item.txt"
        path.write_text("before task")
        extra = self.root / "new file"
        extra.write_text("one")
        self.new_task()
        self.assertEqual("no-change", complete_work(self.root, no_change=True)["verificationAction"])
        self.new_task()
        extra.write_text("two")
        with self.assertRaises(TaskStateError):
            complete_work(self.root, no_change=True)
        extra.write_text("one")
        self.git("add", "src/item.txt")
        with self.assertRaises(TaskStateError):
            complete_work(self.root, no_change=True)

    def test_gitless_boundary(self):
        shutil.rmtree(self.root / ".git")
        self.new_task()
        self.assertEqual("no-change", complete_work(self.root, no_change=True)["verificationAction"])
        self.new_task()
        (self.root / "src/item.txt").write_text("different")
        with self.assertRaises(TaskStateError):
            complete_work(self.root, no_change=True)

    def test_previous_pass_mixed_suites_keep_original_source(self):
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        commands = config["check"]["commands"]
        commands["src"].update(cache=False, reuseAcrossTasksSeconds=3600)
        commands["docs"].update(cache=False)
        path.write_text(json.dumps(config))
        self.commit()
        first = complete_work(self.root)
        for calls in [2, 3]:
            self.new_task()
            result = complete_work(self.root)
            self.assertEqual("affected-with-cross-task-reuse", result["verificationAction"])
            decision = result["task"]["completionVerification"]
            self.assertEqual(["docs"], decision["executedSuites"])
            self.assertEqual(first["task"]["taskId"], decision["previousSuiteSources"]["src"]["taskId"])
            self.assertEqual((1, calls), (self.calls("src"), self.calls("docs")))
            self.assertIn("review reuseAcrossTasksSeconds", result["verificationOutput"])
        self.new_task()
        (self.root / "src/item.txt").write_text("different")
        self.commit()
        complete_work(self.root)
        self.assertEqual((2, 4), (self.calls("src"), self.calls("docs")))

    def test_completion_routes_once_and_still_runs_checks(self):
        stream = io.StringIO()
        with patch("agent_devtools.cli.discover_project_root", return_value=self.root), redirect_stdout(stream), \
                patch("agent_devtools.cues.dynamic", return_value={"architectureReview": "Review fixture"}) as route:
            code = cli.main(["complete", "unchanged", "not-applicable", "Verified fixture"])
        self.assertEqual(0, code, stream.getvalue())
        route.assert_called_once_with(self.root)
        self.assertEqual(1, stream.getvalue().count("Review fixture"))
        self.assertIn("PASS:", stream.getvalue())
        self.assertNotIn("run work complete", stream.getvalue())
        self.assertNotIn("no reusable PASS", stream.getvalue())
        self.assertIn("cache=", stream.getvalue())
        self.assertNotIn("selected suite(s) · report=", stream.getvalue())
        self.assertTrue(load_task_state(self.root)["completionVerification"]["sourceReport"])
        self.assertEqual(1, len(self.reports()))

    def test_no_change_cli_and_report(self):
        stream = io.StringIO()
        with patch("agent_devtools.cli.discover_project_root", return_value=self.root), redirect_stdout(stream):
            self.assertEqual(0, cli.main(["work", "complete", "--no-change", "--knowledge-review", "unchanged",
                                          "--acceptance-review", "not-applicable", "--review-note", "Read only"]))
            self.assertEqual(0, cli.main(["work", "report"]))
        self.assertIn("executed suites: 0", stream.getvalue())
        self.assertIn("Closeout: no-change", stream.getvalue())
        self.assertEqual([], self.reports())

    def test_no_change_rejects_failure_or_forced_execution(self):
        from agent_devtools.work.verification import record_verification
        with self.assertRaises(TaskStateError):
            complete_work(self.root, no_change=True, no_cache=True)
        record_verification(self.root, label="check", status="fail", evidence=["log"], summary="failed")
        with self.assertRaises(TaskStateError):
            complete_work(self.root, no_change=True)

    def test_previous_pass_requires_explicit_policy(self):
        complete_work(self.root)
        self.new_task()
        out = complete_work(self.root)
        self.assertEqual("executed", out["verificationAction"])
        self.assertIn("disabled", out["verificationReason"])
        self.assertEqual([], out["task"]["completionVerification"]["executedSuites"])

    def test_previous_pass_tamper(self):
        self.enable_previous()
        self.reports()[0].write_text("{}")
        out = complete_work(self.root)
        self.assertIn("integrity", out["verificationReason"])
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))

    def test_previous_pass_environment(self):
        self.enable_previous()
        with patch.dict("os.environ", {"TEST_AFFECTED_ENV": "changed"}):
            out = complete_work(self.root)
        self.assertEqual("executed", out["verificationAction"])
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))

    def new_task(self):
        start_task(self.root, goal="Read documentation", replace=True)
        align_task(self.root, no_material_gaps=True)

    def test_explicit_no_change(self):
        out = complete_work(self.root, no_change=True)
        self.assertEqual("no-change", out["verificationAction"])
        self.assertIsNone(out["latestVerification"])
        self.assertFalse(out["verificationPerformed"])
        self.assertEqual([], self.reports())

    def test_no_change_refuses_dirty_committed_and_missing_baseline(self):
        path = self.root / "src/item.txt"
        path.write_text("changed")
        with self.assertRaises(TaskStateError):
            complete_work(self.root, no_change=True)
        self.commit()
        with self.assertRaises(TaskStateError):
            complete_work(self.root, no_change=True)
        path.write_text("dirty")
        self.new_task()
        path.write_text("changed")
        with self.assertRaises(TaskStateError):
            complete_work(self.root, no_change=True)

    def enable_previous(self):
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        for suite in config["check"]["commands"].values():
            suite.update(cache=False, reuseAcrossTasksSeconds=3600)
        path.write_text(json.dumps(config))
        self.commit()
        first = complete_work(self.root)
        self.new_task()
        return first

    def test_previous_pass_reuse(self):
        first = self.enable_previous()
        out = complete_work(self.root)
        self.assertEqual("reused-across-tasks", out["verificationAction"], out["verificationReason"])
        self.assertIn(first["task"]["taskId"], out["verificationReason"])
        self.assertEqual((1, 1), (self.calls("src"), self.calls("docs")))
        self.assertEqual(1, len(self.reports()))

    def test_previous_pass_changed_input(self):
        self.enable_previous()
        (self.root / "src/item.txt").write_text("new")
        out = complete_work(self.root)
        self.assertEqual("executed", out["verificationAction"])
        self.assertEqual((2, 1), (self.calls("src"), self.calls("docs")))
        self.assertIn("src", out["verificationReason"])

    def test_previous_pass_force(self):
        self.enable_previous()
        complete_work(self.root, no_cache=True)
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))

    def test_previous_pass_expired(self):
        from datetime import datetime, timedelta, timezone
        self.enable_previous()
        with patch("agent_devtools.check.freshness.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.now(timezone.utc) + timedelta(days=1)
            out = complete_work(self.root)
        self.assertIn("expired", out["verificationReason"])
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("src", "docs"):
            (self.root / name).mkdir()
            (self.root / name / "item.txt").write_text("before\n")
        code = (
            "from pathlib import Path\nimport sys\n"
            "name = sys.argv[1]\n"
            "p = Path('.agent-work') / (name + '.calls')\n"
            "p.parent.mkdir(exist_ok=True)\n"
            "p.write_text(str(int(p.read_text()) + 1 if p.exists() else 1))\n"
            "sys.exit(1 if 'FAIL' in Path(name + '/item.txt').read_text() else 0)\n"
        )
        config = {
            "version": 1, "ignore": [".git/**", ".agent-work/**", ".agent-cache/**"],
            "work": {"profile": "development"},
            "check": {
                "policy": "agent-check.policy.json", "suiteOrder": ["src", "docs"],
                "commands": {name: {"argv": ["{python}", "-c", code, name],
                    "inputs": [name + "/**"], "tool": "python", "cache": True}
                    for name in ("src", "docs")},
            },
        }
        policy = {
            "format": "agent-devtools-check-policy", "formatVersion": 1,
            "features": {name: {"affects": []} for name in ("src", "docs")},
            "sources": [{"patterns": [name + "/**"], "impact": [name]} for name in ("src", "docs")],
            "suites": {name: {"impact": [name]} for name in ("src", "docs")},
            # No named full profile: the baseline must still cover every suite.
            "profiles": {"affected": {"selection": "affected", "suites": ["src", "docs"], "always": []}},
        }
        (self.root / "agent-tools.json").write_text(json.dumps(config))
        (self.root / "agent-check.policy.json").write_text(json.dumps(policy))
        (self.root / ".gitignore").write_text(".agent-work/\n.agent-cache/\n")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.commit()
        start_task(self.root, goal="Finish routine work")
        align_task(self.root, no_material_gaps=True)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True, stderr=subprocess.STDOUT)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def calls(self, suite):
        path = self.root / ".agent-work" / (suite + ".calls")
        return int(path.read_text()) if path.exists() else 0

    def reports(self):
        return list((self.root / ".agent-work/runs").glob("*/report.json"))

    def baseline(self):
        args = argparse.Namespace(profile="affected", base=None, changed=[], config=None,
            no_cache=False, resume=False, max_chunks=None, time_slice_seconds=None,
            json_output=True, minimum_baseline=True)
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(0, command_run(self.root, args))
        return json.loads(stream.getvalue())

    def configure_nested(self, mode="normal"):
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        parent, child = (config["check"]["commands"][key] for key in ("src", "docs"))
        child["cache"] = False
        code = """
import os, subprocess, sys
from pathlib import Path
mode = sys.argv[1]
argv = [sys.executable, "-c", sys.argv[2], "docs"]
helper = os.environ.get("ADT_NESTED_RUNNER")
command = [sys.executable, helper, "docs", *argv] if helper else argv
if mode == "env":
    os.environ["NESTED_VARIANT"] = "installed"
if mode == "args":
    command.append("extra")
if mode == "cwd":
    import shutil
    shutil.copytree("docs", "src/docs")
if mode == "fail":
    command = [sys.executable, helper, "docs", sys.executable, "-c", "exit(1)"]
if mode != "missing":
    for _ in range(2 if mode == "repeat" else 1):
        subprocess.run(command, cwd="src" if mode == "cwd" else ".", check=mode != "fail")
if mode == "stale":
    folder = Path(os.environ["ADT_NESTED_REQUEST"]).parent
    receipt = next(folder.glob("child-*"))
    import json
    receipt.write_text(json.dumps({**json.loads(receipt.read_text()), "invocation": "old"}))
if mode == "change":
    Path("docs/item.txt").write_text("new input")
"""
        parent.update(cache=False, nestedSuites=["docs"], argv=["{python}", "-c", code, mode, child["argv"][2]])
        path.write_text(json.dumps(config))
        self.commit()

    def test_nested_physical_pass_and_completion(self):
        self.configure_nested()
        report = self.baseline()
        child = report["checks"]["docs"]
        self.assertIn("nestedReuse", child, child)
        self.assertEqual("src", child["nestedReuse"]["parent"])
        self.assertEqual(report["verificationBinding"]["suites"]["docs"], child["nestedReuse"]["key"])
        self.assertEqual(1, self.calls("docs"))
        self.assertEqual("reused", complete_work(self.root)["verificationAction"])
        self.assertEqual(1, self.calls("docs"))

    def test_nested_does_not_count_twice_or_survive_changed_inputs(self):
        self.configure_nested()
        result = complete_work(self.root)
        decision = result["task"]["completionVerification"]
        self.assertEqual(["src"], decision["executedSuites"])
        self.assertEqual("src", decision["nestedSuiteSources"]["docs"]["parent"])
        (self.root / "docs/item.txt").write_text("FAIL")
        with self.assertRaises(TaskStateError):
            complete_work(self.root)
        self.assertGreater(self.calls("docs"), 1)

    def test_nested_config_requires_independent_leaf(self):
        from agent_devtools.check.config import load_check_config, CheckConfigError
        self.configure_nested()
        path = self.root / "agent-tools.json"
        original = path.read_text()
        for change in ({"nestedSuites": ["src"]}, {"cache": True}, {"inputs": []},
                       {"cacheEnv": []}, {"reuseWithinTask": True}, {"resultAdapter": "unittest"}):
            with self.subTest(change=change):
                config = json.loads(original)
                config["check"]["commands"]["docs"].update(change)
                path.write_text(json.dumps(config))
                with self.assertRaises(CheckConfigError):
                    load_check_config(self.root)

    def test_nested_no_cache(self):
        self.configure_nested()
        result = complete_work(self.root, no_cache=True)
        self.assertNotIn("nestedReuse", result["latestVerification"]["checks"]["docs"])
        self.assertEqual(2, self.calls("docs"))

    def test_nested_fallbacks(self):
        for mode, reason, calls in (("env", "execution-mismatch", 2), ("args", "execution-mismatch", 2),
                                    ("missing", "missing", 1), ("repeat", "ambiguous", 3),
                                    ("stale", "invalid", 2),
                                    ("fail", "child-failed", 1), ("change", "inputs-mismatch", 2),
                                    ("cwd", "execution-mismatch", 1)):
            with self.subTest(mode=mode):
                self.configure_nested(mode)
                before = self.calls("docs")
                child = self.baseline()["checks"]["docs"]
                self.assertEqual(reason, child["nestedFallback"]["reason"])
                self.assertNotIn("nestedReuse", child)
                self.assertEqual(calls, self.calls("docs") - before)

    def test_complete_and_repeated_complete_reuse_pass_without_a_run_or_index(self):
        original = self.baseline()
        first = complete_work(self.root)
        second = complete_work(self.root)
        self.assertEqual("reused", first["verificationAction"])
        self.assertFalse(first["verificationPerformed"])
        self.assertEqual(original["runDirectory"], second["latestVerification"]["runDirectory"])
        self.assertEqual(1, len(self.reports()))
        self.assertEqual((1, 1), (self.calls("src"), self.calls("docs")))
        self.assertFalse(load_context_config(self.root).database.exists())

    def test_stale_source_runs_only_affected_suite(self):
        self.baseline()
        (self.root / "src/item.txt").write_text("changed\n")
        result = complete_work(self.root)
        self.assertEqual("executed", result["verificationAction"])
        self.assertEqual({"src"}, set(result["latestVerification"]["checks"]))
        self.assertEqual((2, 1), (self.calls("src"), self.calls("docs")))
        self.assertEqual(2, len(self.reports()))

    def test_recorded_committed_changes_are_used_for_selection(self):
        self.baseline()
        (self.root / "src/item.txt").write_text("committed change\n")
        self.commit()
        update_task(self.root, changed_files=["src/item.txt"])
        result = complete_work(self.root)
        self.assertEqual(["src/item.txt"], result["latestVerification"]["selection"]["changedFiles"])
        self.assertEqual((2, 1), (self.calls("src"), self.calls("docs")))

    def test_clean_tree_without_evidence_establishes_full_baseline(self):
        result = complete_work(self.root)
        report = result["latestVerification"]
        self.assertTrue(report["selection"]["fallbackFull"])
        self.assertEqual({"src", "docs"}, set(report["checks"]))
        self.assertEqual((1, 1), (self.calls("src"), self.calls("docs")))

    def test_committed_unrecorded_change_invalidates_baseline_reuse(self):
        self.baseline()
        (self.root / "src/item.txt").write_text("committed\n")
        self.commit()
        result = complete_work(self.root)
        self.assertTrue(result["verificationPerformed"])
        self.assertEqual((2, 1), (self.calls("src"), self.calls("docs")))
        # Both suites were selected, while the unchanged docs stage reused cache.
        self.assertEqual({"src", "docs"}, set(result["latestVerification"]["checks"]))

    def test_no_cache_physically_executes_despite_fresh_pass(self):
        self.baseline()
        result = complete_work(self.root, no_cache=True)
        self.assertEqual("executed", result["verificationAction"])
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))

    def test_report_tamper_triggers_new_verification(self):
        report = self.baseline()
        (Path(report["runDirectory"]) / "report.json").write_text("{}")
        result = complete_work(self.root)
        self.assertTrue(result["verificationPerformed"])
        self.assertIn("integrity", result["verificationReason"])
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))

    def test_failure_after_change_does_not_finish(self):
        self.baseline()
        (self.root / "src/item.txt").write_text("FAIL\n")
        with self.assertRaisesRegex(TaskStateError, "verification failed"):
            complete_work(self.root)
        self.assertEqual("active", load_task_state(self.root)["status"])

    def test_fresh_pass_does_not_bypass_alignment_or_blockers(self):
        self.baseline()
        align_task(self.root, material_gaps=["Architecture"], proposal="Clarify architecture")
        with self.assertRaisesRegex(TaskStateError, "alignment"):
            complete_work(self.root)
        align_task(self.root, user_approved=True, resolution="Use clarified architecture")
        update_task(self.root, add_blockers=["Incomplete work"])
        with self.assertRaisesRegex(TaskStateError, "blockers"):
            complete_work(self.root)
        self.assertEqual(1, len(self.reports()))

    def test_no_git_and_catch_all_policy_still_verify_every_suite(self):
        policy_path = self.root / "agent-check.policy.json"
        policy = json.loads(policy_path.read_text())
        policy["sources"] = [{"patterns": ["**"], "impact": ["src"]}]
        policy_path.write_text(json.dumps(policy))
        shutil.rmtree(self.root / ".git")
        result = complete_work(self.root)
        self.assertEqual({"src", "docs"}, set(result["latestVerification"]["checks"]))
        self.assertEqual((1, 1), (self.calls("src"), self.calls("docs")))
        self.assertFalse(complete_work(self.root)["verificationPerformed"])

    def _configure_task_reuse(self, enabled=True):
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        for suite in config["check"]["commands"].values():
            suite["cache"] = False
            suite["reuseWithinTask"] = enabled
        path.write_text(json.dumps(config))
        self.commit()

    def _two_suite_changes(self):
        update_task(self.root, changed_files=["src/item.txt", "docs/item.txt"])
        (self.root / "src/item.txt").write_text("changed\n")

    def test_task_reuse_only_runs_stale_suite_with_cache_disabled(self):
        self._configure_task_reuse()
        original = self.baseline()
        self._two_suite_changes()
        result = complete_work(self.root)
        report = result["latestVerification"]
        self.assertEqual("affected-with-task-reuse", result["verificationAction"])
        self.assertEqual((2, 1), (self.calls("src"), self.calls("docs")))
        self.assertEqual("pass", report["checks"]["docs"]["status"])
        self.assertEqual("bypass", report["checks"]["docs"]["cache"]["status"])
        self.assertEqual(str((Path(original["runDirectory"]) / "report.json").relative_to(self.root)),
                         report["checks"]["docs"]["taskReuse"]["report"])
        self.assertNotIn("taskReuse", report["checks"]["src"])
        self.assertFalse(complete_work(self.root)["verificationPerformed"])

    def test_suite_evidence_distinguishes_cached_results(self):
        from agent_devtools.work.cli import _work_report
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        config["check"]["commands"]["docs"]["evidenceTypes"] = ["integration", "http"]
        path.write_text(json.dumps(config))
        self.commit()
        self.baseline()
        self.baseline()
        rows = [r for r in _work_report(self.root)["evidenceReview"]["entries"] if r["suite"] == "docs"]
        self.assertEqual(["executed", "cache"], [r["execution"] for r in rows])
        self.assertEqual("declared", rows[0]["source"])
        self.assertEqual(["integration", "http"], rows[0]["types"])
        self.new_task()
        self.assertFalse(_work_report(self.root)["evidenceReview"]["entries"])

    def test_full_report_precedes_suite_policy(self):
        self._configure_task_reuse(False)
        self.baseline()
        self.assertEqual("reused", complete_work(self.root)["verificationAction"])
        self.assertEqual((1, 1), (self.calls("src"), self.calls("docs")))

    def test_output_diagnostic(self):
        self._configure_task_reuse()
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        spec = config["check"]["commands"]["src"]
        spec["outputs"] = {"required": ["out.txt"], "capture": ["out.txt"]}
        spec["argv"][2] = "open('out.txt', 'w').close()\n" + spec["argv"][2]
        path.write_text(json.dumps(config))
        self.commit()
        self.baseline()
        (self.root / "out.txt").unlink()
        result = complete_work(self.root)
        self.assertEqual("output-missing", result["latestVerification"]["checks"]["src"]["taskReuseDiagnostic"]["reason"])
        self.assertEqual((2, 1), (self.calls("src"), self.calls("docs")))

    def test_explicit_environment_selection(self):
        self._configure_task_reuse()
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        config["check"]["commands"]["docs"]["cacheEnv"] = ["PATH", "PYTHON*"]
        path.write_text(json.dumps(config))
        self.commit()
        self.baseline()
        with patch.dict("os.environ", {"DEVTOOLS_AUDIT_NONCE": "SECRET-NONCE"}):
            complete_work(self.root)
        self.assertEqual((2, 1), (self.calls("src"), self.calls("docs")))

    def test_changed_command_and_config_diagnostic(self):
        self._configure_task_reuse()
        self.baseline()
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        config["check"]["commands"]["docs"]["argv"].append("extra")
        path.write_text(json.dumps(config))
        result = complete_work(self.root)
        rows = result["latestVerification"]["checks"]
        self.assertEqual(["configuration", "command"], rows["docs"]["taskReuseDiagnostic"]["changed"])
        self.assertEqual(["configuration"], rows["src"]["taskReuseDiagnostic"]["changed"])

    def test_environment_diagnostic(self):
        self._configure_task_reuse()
        self.baseline()
        with patch.dict("os.environ", {"DEVTOOLS_AUDIT_NONCE": "SECRET-NONCE"}):
            result = complete_work(self.root)
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))
        for row in result["latestVerification"]["checks"].values():
            self.assertEqual(["environment"], row["taskReuseDiagnostic"]["changed"])
            self.assertNotIn("SECRET-NONCE", json.dumps(row["reuseFingerprint"]))
        self.assertNotIn("SECRET-NONCE", result["verificationOutput"])

    def test_task_reuse_requires_opt_in(self):
        self._configure_task_reuse(False)
        self.baseline()
        self._two_suite_changes()
        result = complete_work(self.root)
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))
        self.assertNotIn("taskReuse", result["latestVerification"]["checks"]["docs"])
        checks = result["latestVerification"]["checks"]
        self.assertEqual("policy-disabled-same-key", checks["docs"]["taskReuseDiagnostic"]["reason"])
        self.assertEqual("not-established", checks["docs"]["taskReuseDiagnostic"]["reuseEligibility"])
        self.assertEqual("key-changed", checks["src"]["taskReuseDiagnostic"]["reason"])
        self.assertEqual(["inputs"], checks["src"]["taskReuseDiagnostic"]["changed"])
        self.assertIn("Task reuse disabled", result["verificationOutput"])

    def test_task_reuse_never_applies_to_no_cache(self):
        self._configure_task_reuse()
        self.baseline()
        self._two_suite_changes()
        result = complete_work(self.root, no_cache=True)
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))
        self.assertNotIn("taskReuse", result["latestVerification"]["checks"]["docs"])

    def test_task_reuse_never_crosses_task_boundary(self):
        self._configure_task_reuse()
        self.baseline()
        start_task(self.root, goal="Different task", replace=True)
        align_task(self.root, no_material_gaps=True)
        self._two_suite_changes()
        result = complete_work(self.root)
        self.assertEqual((2, 2), (self.calls("src"), self.calls("docs")))
        self.assertNotIn("taskReuse", result["latestVerification"]["checks"]["docs"])

    def test_task_reuse_tampered_origin_reruns(self):
        self._configure_task_reuse()
        original = self.baseline()
        self._two_suite_changes()
        complete_work(self.root)
        (Path(original["runDirectory"]) / "report.json").write_text("{}")
        result = complete_work(self.root)
        self.assertTrue(result["verificationPerformed"])
        self.assertIn("task reuse provenance", result["verificationReason"])
        self.assertEqual((3, 2), (self.calls("src"), self.calls("docs")))

    def test_task_reuse_cannot_skip_stale_failure(self):
        self._configure_task_reuse()
        self.baseline()
        self._two_suite_changes()
        (self.root / "src/item.txt").write_text("FAIL\n")
        with self.assertRaisesRegex(TaskStateError, "verification failed"):
            complete_work(self.root)
        self.assertEqual("active", load_task_state(self.root)["status"])
        (self.root / "src/item.txt").write_text("fixed\n")
        result = complete_work(self.root)
        self.assertNotIn("taskReuse", result["latestVerification"]["checks"]["docs"])
        self.assertEqual((3, 2), (self.calls("src"), self.calls("docs")))

    def test_task_reuse_requires_bound_inputs_to_remain_unchanged(self):
        self._configure_task_reuse()
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        # Modify a declared input during the run, then restore the original after it.
        config["check"]["commands"]["docs"]["argv"][2] = "from pathlib import Path; Path('docs/item.txt').write_text('mutated')"
        path.write_text(json.dumps(config)); self.commit()
        original = self.baseline()
        self.assertFalse(original["checks"]["docs"]["taskReuseEligible"])
        (self.root / "docs/item.txt").write_text("before\n")
        self._two_suite_changes()
        # The suite mutates its own inputs again; the final freshness gate rejects it.
        with self.assertRaisesRegex(TaskStateError, "stale"):
            complete_work(self.root)

    def test_external_attestation_cannot_replace_development_check(self):
        from agent_devtools.work.verification import record_external_verification
        record_external_verification(self.root, label="browser", status="pass", tool="Playwright",
                                     evidence=["external trace"], summary="observed pass")
        result = complete_work(self.root)
        self.assertTrue(result["verificationPerformed"])
        self.assertEqual((1, 1), (self.calls("src"), self.calls("docs")))

    def test_workflow_default_is_short_and_details_preserve_responsibilities(self):
        def output(*args):
            stream = io.StringIO()
            with patch("agent_devtools.cli.discover_project_root", return_value=self.root), redirect_stdout(stream):
                self.assertEqual(0, cli.main(list(args)))
            return stream.getvalue()
        compact = output("workflow", "show")
        self.assertLess(len(compact.splitlines()), 10)
        self.assertIn("reuse current PASS", compact)
        self.assertNotIn("orient: required", compact)
        self.assertIn("orient: required", output("workflow", "show", "--details"))
        self.assertEqual(7, len(json.loads(output("workflow", "show", "--json"))["phases"]))


if __name__ == "__main__":
    unittest.main()
