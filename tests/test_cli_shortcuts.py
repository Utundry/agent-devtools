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

    def metrics(self):
        path = self.root / ".agent-work" / "cli-overhead.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_shared_rules_are_complete_in_isolation_and_factored_only_in_text_batches(self):
        for first, second, phrase in (
            ("instruction:completion", "instruction:knowledge", "cognition checkpoint --promote-required"),
            ("instruction:failure", "instruction:verification", "verify record --external-tool"),
        ):
            batch = json.loads(self.cli("expand", first, second, "--json"))["items"]
            for row in batch:
                self.assertIn(phrase, row["record"]["statement"])
            text = self.cli("expand", second, first)
            self.assertEqual(1, text.count(phrase))
            self.assertIn(f"see {second} above", text)
            seen = self.cli("expand", first, second, "--seen", batch[0]["reference"])
            self.assertIn(phrase, seen)
            self.assertNotIn("Shared rules", seen)
            self.assertIn(phrase, self.cli("expand", first))

    def test_instruction_batch_and_explicit_revisions(self):
        docs = "instruction:docs"
        one = json.loads(self.cli("expand", docs, "--json"))
        ref = one["reference"]
        batch = json.loads(self.cli("expand", docs, ref, "instruction:completion", "--json"))
        self.assertEqual([one, batch["items"][1]], batch["items"])
        self.assertEqual("instruction:completion", batch["items"][1]["record"]["id"])
        current = json.loads(self.cli("expand", docs, "--seen", ref, "--compact"))
        self.assertEqual({"items": [], "skipped": [ref]}, current)
        stale = docs + "@" + "0" * 64
        renewed = json.loads(self.cli("expand", docs, "--seen", stale, "--compact"))
        self.assertEqual(one["record"]["statement"], renewed["items"][0]["statement"])
        self.assertEqual(ref, renewed["items"][0]["reference"])
        self.assertIn("revision unavailable", self.cli("expand", docs, stale, code=2))
        self.assertIn("require local", self.cli("expand", docs, "knowledge:private-id", code=2))
        self.assertIn("--seen requires", self.cli("expand", docs, "--seen", docs, code=2))
        rows = self.metrics()
        self.assertEqual(3, rows[1]["requestedCount"])
        self.assertEqual(2, len(rows[1]["instructionRevisions"]))
        self.assertEqual([], rows[2]["instructionRevisions"])
        self.assertEqual("compact", rows[2]["outputMode"])
        self.assertNotIn("private-id", json.dumps(rows))
        self.assertNotIn("instructionRevisions", rows[4])

    def test_continue_last_keeps_boundary_and_resumes(self):
        self.cli("begin", "--continue-last", code=2)
        old = json.loads(self.cli("begin", "Private planning goal", "--scope", "api",
                                  "--constraint", "Keep API", "--done", "Validate output", "--compact"))["task"]
        self.cli("begin", "--continue-last", "--replace", code=2)
        self.cli("begin", "--continue-last", code=2)
        self.assertEqual(old["taskId"], json.loads(self.cli("begin", "--compact"))["task"]["taskId"])
        self.cli("complete", "unchanged", "not-applicable", "Review only", "--no-change")
        new = json.loads(self.cli("begin", "Implement", "--continue-last", "--scope", "api",
                                  "--scope", "tests", "--alignment-pending", "--json"))["entry"]["task"]
        self.assertNotEqual(old["taskId"], new["taskId"])
        self.assertEqual("Implement", new["goal"])
        self.assertEqual(["api", "tests"], new["scope"])
        self.assertEqual(["Keep API"], new["constraints"])
        self.assertEqual(["Validate output"], new["definitionOfDone"])
        self.assertEqual("pending", new["taskAlignment"]["status"])
        self.assertFalse(new["verification"])
        self.assertNotIn("completionVerification", new)
        self.assertNotIn("completionReview", new)
        reference = new["continuedFrom"]
        self.assertTrue(reference.startswith("task:" + old["taskId"] + "@"))
        resumed = self.cli("begin")
        self.assertIn(reference, resumed)
        self.assertIn("Previous review (recheck): Review only", resumed)
        self.assertIn("Private planning goal", self.cli("context", "rehydrate", reference))
        rows = self.metrics()
        self.assertEqual(old["taskId"], rows[-4]["taskId"])
        self.assertEqual(new["taskId"], rows[-3]["taskId"])
        self.assertNotIn("Private planning goal", json.dumps(rows))

    def test_continue_last_default_goal(self):
        self.cli("begin", "Inspect fixtures")
        self.cli("complete", "unchanged", "not-applicable", "Inspection", "--no-change")
        payload = json.loads(self.cli("begin", "--continue-last", "--compact"))
        self.assertEqual("Inspection", payload["recovery"]["previousTask"]["reviewNote"])
        self.assertEqual("historical", payload["recovery"]["previousTask"]["status"])
        task = payload["task"]
        self.assertEqual("Inspect fixtures", task["goal"])
        self.assertIn("continuedFrom", task)

    def test_unregistered_sources_are_advisory_and_empty_streak_resets(self):
        marker = '# Rule\n<!-- knowledge: {"id":"D-SHEET","kind":"decision","subject":"production/sheets","status":"active"} -->\n\nRetain isolated rectangles.'
        (self.root / "README.md").write_text(marker)
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "example.md").write_text("```md\n" + marker + "\n```")
        (docs / "secret.md").write_text(marker)
        config = {"version": 1, "context": {"exclude": ["docs/secret.md"]}}
        path = self.root / "agent-tools.json"
        path.write_text(json.dumps(config))
        first = json.loads(self.cli("begin", "Review D-SHEET", "--json"))["contextProjection"]
        self.assertEqual(["README.md"], first["knowledgeCoverage"]["unregisteredMarkdown"])
        self.assertEqual("unregistered-markdown", first["retrievalDiagnostics"]["agentDiagnosis"])
        self.assertFalse(first["knowledge"])
        self.assertEqual(1, first["efficiency"]["emptyProjectionStreak"])
        baseline = json.loads(self.cli("config", "compare", "--current", "--query", "Review D-SHEET",
                                       "--watch", "D-SHEET", "--json"))
        self.assertEqual([], baseline["queries"][0]["current"]["primary"])
        self.assertFalse(baseline["publishesProjection"])
        second = self.cli("begin")
        self.assertEqual(1, second.count("AGENT_DIAGNOSIS:"))
        self.assertIn("config compare --current", second)
        self.assertIn("EMPTY_RETRIEVAL: 2", second)
        self.assertIn("knowledgeSources.markdown.include", second)
        config["knowledgeSources"] = {"markdown": {"include": ["README.md"]}}
        path.write_text(json.dumps(config))
        third = json.loads(self.cli("begin", "--json"))["contextProjection"]
        self.assertEqual(["D-SHEET"], [item["id"] for item in third["knowledge"]])
        self.assertEqual(0, third["efficiency"]["emptyProjectionStreak"])
        self.assertNotIn("unregisteredMarkdown", third["knowledgeCoverage"])
        self.assertNotIn("agentDiagnosis", third["retrievalDiagnostics"])
        self.assertIn("primary: D-SHEET", self.cli("config", "compare", "--current", "--query", "Review D-SHEET"))

    def test_empty_inventory_prompts_only_after_repeated_misses(self):
        self.assertNotIn("AGENT_DIAGNOSIS:", self.cli("begin", "Review workspace"))
        second = json.loads(self.cli("begin", "--json"))["contextProjection"]
        self.assertEqual("no-records", second["retrievalDiagnostics"]["agentDiagnosis"])
        self.assertIn("skip tuning", " ".join(second["knowledgeDiagnostics"]))

    def test_recovered_only_binds_latest_matching_pair(self):
        from agent_devtools.work.verification import run_verification_command, verification_history
        self.cli("begin", "Review retry")
        args = ["cognition", "tool-failure", "--tool", "fixture", "--error", "missing input",
                "--importance", "mandatory", "--recovered"]
        command = [sys.executable, "-c", "open('ready.txt').close()"]
        def run(label="fixture"):
            return run_verification_command(self.root, command=command, label=label)["id"]
        run()
        self.assertIn("consecutive", self.cli(*args, code=2))
        ready = self.root / "ready.txt"
        ready.write_text("ok")
        run("different")
        self.assertIn("consecutive", self.cli(*args, code=2))
        ready.unlink()
        failed = run()
        ready.write_text("ok")
        passed = run()
        self.assertIn("cannot be combined", self.cli(*args, "--verification-id", failed, code=2))
        result = json.loads(self.cli(*args, "--json"))
        self.assertEqual((failed, passed), (result["verificationId"], result["recoveredBy"]))
        self.assertEqual("recovered", result["recommendedAction"])
        self.assertIn("already linked", self.cli(*args, code=2))
        self.assertEqual(4, verification_history(self.root)["count"])

    def test_already_recovered_verification_requires_order_and_task(self):
        from agent_devtools.work.verification import run_verification_command
        def verify(code):
            return run_verification_command(self.root, command=[sys.executable, "-c", f"exit({code})"])["id"]

        self.cli("begin", "Review previous operation")
        prior = verify(0)
        failed = verify(1)
        args = ["cognition", "tool-failure", "--tool", "fixture", "--error", "missing dependency",
                "--importance", "mandatory", "--verification-id", failed, "--recovered-by"]
        self.assertIn("later successful", self.cli(*args, prior, code=2))
        self.assertIn("successful verify run", self.cli(*args, "latest", code=2))
        passed = verify(0)
        linked = json.loads(self.cli(*args, "latest", "--json"))
        self.assertEqual(passed, linked["recoveredBy"])
        self.assertEqual("recovered", linked["recommendedAction"])
        self.assertFalse(linked["blocking"])
        self.assertFalse(linked["retryAllowed"])
        self.assertIn("already linked", self.cli(*args, passed, code=2))
        new = json.loads(self.cli(*args[:-3], "--json"))
        self.assertEqual(1, new["attempts"])
        self.cli("begin", "Independent work", "--replace")
        self.assertIn("current task", self.cli(*args, "latest", code=2))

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
