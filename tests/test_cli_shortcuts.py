"""One routine syntax over native CLI parsing and dispatch."""
import json
import os
import shlex
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agent_devtools.shell import normalize_command, routine_argv
from agent_devtools.work.journal import events_for_task
from agent_devtools.work.cli import _maintenance_text

SCRIPT = str(Path(__file__).resolve().parents[1] / "agent.py")


class RoutineShortcuts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        self.root.mkdir()
        (self.root / "agent-tools.json").write_text('{"version":1}')

    def cli(self, *args, data="", code=0):
        proc = subprocess.run([sys.executable, SCRIPT, *args], input=data, text=True, encoding="utf-8",
                              capture_output=True, timeout=30, cwd=self.root,
                              env=dict(os.environ, PYTHONUTF8="1", AGENT_DEVTOOLS_HOME=str(self.root.parent / "home")))
        self.assertEqual(code, proc.returncode, proc.stderr + proc.stdout[:300])
        return proc.stdout + proc.stderr if code else proc.stdout

    def test_shared_prefix_translation(self):
        for short, full in [('begin "quoted goal" --scope api', 'begin --goal "quoted goal" --scope api'),
                            ('expand D-1', 'context expand D-1'), ('cue --scenarios', 'cue scan --scenarios'),
                            ('check', 'check run'), ('status', 'work status'), ('report', 'work report'),
                            ('batch', 'cognition batch --stdin'), ('batch --from-file x', 'cognition batch --from-file x'),
                            ('complete updated pending "Manual review"', 'work complete --knowledge-review updated '
                             '--acceptance-review pending --review-note "Manual review"')]:
            expected = shlex.split(full)
            self.assertEqual(expected, routine_argv(shlex.split(short)))
            self.assertEqual(expected, normalize_command(short))
            self.assertEqual(expected, routine_argv(expected))
        for args in (["cue", "feedback", "instruction:docs", "used"], ["check", "plan"],
                     ["check", "--help"], ["work", "complete", "--verify", "--", "check", "--help"]):
            self.assertEqual(args, routine_argv(args))

    def test_review_is_explicit_and_batch_input_roundtrips(self):
        goal = 'Review "quotes" and C:\\files'
        result = json.loads(self.cli("begin", goal, "--json"))
        self.assertEqual(goal, result["entry"]["task"]["goal"])
        key = result["entry"]["task"]["taskId"]
        self.assertIn("review note", self.cli("complete", "unchanged", "accepted", code=2))
        self.assertIn("either positional", self.cli("complete", "unchanged", "pending", "Inspect",
                                                   "--acceptance-review=accepted", code=2))
        self.assertIn("No events recorded", self.cli("batch", data="[", code=2))
        self.assertIn("knowledge list", self.cli("expand", "unknown", code=2))
        text = 'Наблюдение "А"\nB'
        batch = self.cli("batch", "--compact", data=json.dumps([dict(kind="observation", text=text)]))
        self.assertEqual(1, json.loads(batch)["count"])
        self.assertEqual([text], [e["text"] for e in events_for_task(self.root, key) if e["kind"] == "observation"])
        self.assertEqual("active", json.loads(self.cli("status", "--json"))["task"]["status"])
        completed = json.loads(self.cli("complete", "unchanged", "not-applicable", "Read only", "--no-change", "--json"))
        self.assertEqual("no-change", completed["verificationAction"])
        self.assertEqual("completed", json.loads(self.cli("report", "--json"))["status"])

    def test_gitless_install_does_not_change_its_own_boundary(self):
        runtime = self.root / "devtools" / "agent"
        runtime.mkdir(parents=True)
        shutil.copy(SCRIPT, runtime)
        shutil.copytree(Path(SCRIPT).parent / "agent_devtools", runtime / "agent_devtools",
                        ignore=shutil.ignore_patterns("__pycache__"))
        def run(*args):
            return subprocess.run([sys.executable, str(runtime / "agent.py"), *args], cwd=self.root,
                                  capture_output=True, text=True, timeout=30, check=True).stdout
        run("begin", "Inspect fresh installation")
        run("cue")
        result = json.loads(run("complete", "unchanged", "not-applicable", "Inspection", "--no-change", "--json"))
        self.assertEqual("no-change", result["verificationAction"])
        self.assertFalse(list(runtime.rglob("*.pyc")))

    def test_affected_knowledge_groups_only_identical_reasons(self):
        records = [dict(knowledgeId=key, reasons=[dict(kind="source-changed", anchor=path)])
                   for key, path in (("A", "file.py"), ("B", "file.py"), ("C", "next.py"))]
        text = _maintenance_text({"candidates": records})
        self.assertEqual(1, text.count("file.py"))
        self.assertIn("A, B (source-changed: file.py)", text)
        self.assertIn("C (source-changed: next.py)", text)
