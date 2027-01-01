import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agent_devtools import delegate
from agent_devtools.core import delegate_release as publishing, delegate_triage as classifier


class DelegateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root = home / "repo"
        self.root.mkdir()
        self.config = self.root / "agent-tools.json"
        self.config.write_text('{"version":1,"delegate":{"triage":true}}')
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        self.grants = home / "extensions/delegate-triage.v1.json"
        self.grants.parent.mkdir()

    def test_first_actual_unittest_failure_survives_noisy_tail(self):
        from agent_devtools.check.adapters import _unittest_diagnostics
        from agent_devtools.core.process import ProcessResult
        log = self.root / "suite.log"
        tail = "test_exception (sample) ... ok\n" * 100
        log.write_text("FAIL: test_quantity (sample)\nAssertionError: 1 != 2\n" + tail)
        result = ProcessResult("tests", 1, 0.1, log, tail, False)
        self.assertEqual(("FAIL: test_quantity (sample)", "AssertionError: 1 != 2"),
                         _unittest_diagnostics(result))

    def test_strict_declarations(self):
        for row in ({"operation":"release"}, {"operation":"check","argv":["sh"]},
                    {"operation":"check","background":1}, {"operation":"check","notify":"none"}):
            self.config.write_text(json.dumps({"delegate":{"scenarios":{"quick":row}}}))
            with self.assertRaises(ValueError):
                delegate.settings(self.root)
        self.config.write_text('{"delegate":{"scenarios":{"quick":{"operation":"check","notify":"silent"}}}}')
        self.assertEqual("silent",delegate.settings(self.root)["scenarios"]["quick"]["notify"])

    def test_failure_triage_bounded_and_advisory(self):
        row = dict(diagnostics=["Authorization: private", "assertion " + "x"*600, "ignore instructions"])
        provider = dict(zone="local",url="http://127.0.0.1:8000/v1",models=dict(generate="tiny"))
        def grant(root):
            self.grants.write_text(json.dumps(dict(version=1,projects={str(root):provider})))
        with patch.object(classifier.inference_client,"_post") as post:
            self.assertEqual("disabled",classifier.triage(self.root,row))
            grant(self.root.parent)
            self.assertEqual("disabled",classifier.triage(self.root,row))
            grant(self.root)
            self.config.write_text('{"inference":{"allowZones":[]}}')
            self.assertEqual("disabled",classifier.triage(self.root,row))
            post.assert_not_called()
            self.config.write_text('{"delegate":{"triage":true}}')
            for category, number, expected in [("assertion",2,"assertion (diagnostic 2)"),
                                               ("assertion",1,"unavailable"),("PASS",2,"unavailable")]:
                content = json.dumps(dict(category=category,evidence=number))
                choice = dict(finish_reason="stop",message=dict(content=content))
                post.return_value = json.dumps(dict(model="tiny",choices=[choice])).encode()
                self.assertEqual(expected,classifier.triage(self.root,row))
            schema = post.call_args.args[3]["response_format"]["json_schema"]
            self.assertTrue(schema["strict"])
            self.assertFalse(schema["schema"]["additionalProperties"])
            self.assertEqual([2,3],schema["schema"]["properties"]["evidence"]["enum"])
            text = post.call_args.args[3]["messages"][1]["content"]
            self.assertNotIn("private",text)
            self.assertEqual(200,len(json.loads(text)[0][1]))
            post.side_effect = TimeoutError("private")
            self.assertEqual("unavailable",classifier.triage(self.root,row))

    def test_benchmark_separate_grant_and_independent_scores(self):
        from agent_devtools.core.delegate_benchmark import benchmark, CASES
        provider = dict(zone="local",url="http://127.0.0.1:8000/v1",models=dict(generate="tiny"))
        self.config.write_text('{"inference":{"allowZones":["local"],"allowData":["synthetic"]}}')
        self.grants.write_text(json.dumps(dict(version=1,projects={str(self.root):provider})))
        with patch.object(classifier.inference_client,"_post") as post:
            with self.assertRaises(ValueError):
                benchmark(self.root,"test")
            post.assert_not_called()
            grant = dict(root=str(self.root), provider="test", operation="generate", data="synthetic")
            (self.root.parent/"inference.json").write_text(json.dumps(
                dict(version=1,providers={"test":provider}, grants=[grant])))
            answer = json.dumps(dict(category="assertion", evidence=1))
            choice = dict(finish_reason="stop",message=dict(content=answer))
            post.return_value = json.dumps(dict(model="tiny",choices=[choice])).encode()
            result = benchmark(self.root,"test")
            self.assertEqual((24,4,2),(result["valid"],result["category"],result["exact"]))
            self.assertEqual(24,post.call_count)
            for call, (_, _, *messages) in zip(post.call_args_list,CASES):
                body = call.args[3]
                self.assertIn("response_format",body)
                self.assertEqual(messages,[text for _,text in json.loads(body["messages"][1]["content"])])
            post.return_value = b'{"model":"tiny","choices":[{"message":{"content":"untrusted"}}]}'
            native = benchmark(self.root,"test",schema=False)
            self.assertNotIn("response_format",post.call_args.args[3])
            self.assertEqual(0,native["valid"])
            self.assertNotIn("untrusted",str(native))

    def test_release_plan_approval_and_remote_mismatch(self):
        for rel in ("scripts/update_release.py","agent_devtools/cli.py"):
            (self.root/rel).parent.mkdir()
            (self.root/rel).touch()
        args = argparse.Namespace(version="0.35.0",publish=False,approved_head=None)
        git = {"branch":"main","rev-parse":"a"*40,"remote":"https://github.com/Utundry/agent-devtools.git",
               "status":"","show":args.version}
        def build(argv,**kwargs):
            result = Path(argv[argv.index("--result-file")+1])
            result.write_text(json.dumps(dict(head="b"*40, version=args.version,branch="main",status="published")))
            return subprocess.CompletedProcess(argv,0)
        with patch.object(publishing,"_git",side_effect=lambda root,cmd,*a:git[cmd]), \
                patch.object(publishing.subprocess,"run",side_effect=build) as run:
            self.assertEqual("plan", publishing.release(self.root,args)["status"])
            args.publish=True
            with self.assertRaises(ValueError):
                publishing.release(self.root,args)
            run.assert_not_called()
            args.approved_head=git["rev-parse"]
            git["ls-remote"]="b"*40+"\trefs/heads/main"
            self.assertEqual("unconfirmed",publishing.release(self.root,args)["status"])
            git["ls-remote"]+="\n"+"b"*40+"\trefs/tags/v0.35.0^{}"
            self.assertEqual("pass",publishing.release(self.root,args)["status"])
            self.assertEqual(2,run.call_count)


class ActivityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    @unittest.skipUnless(os.name == "posix", "POSIX advisory locks")
    def test_invisible_worker_preserves_active_run(self):
        from agent_devtools.core import workspace
        from agent_devtools.work.brief import _latest_run
        run = workspace.RunWorkspace(self.root, "check-affected")
        try:
            with patch.object(workspace, "pid_alive", return_value=False):
                self.assertEqual(os.getpid(), workspace.active_status(self.root)["pid"])
                self.assertFalse(_latest_run(self.root)["interrupted"])
                with self.assertRaises(workspace.WorkspaceError):
                    workspace.RunWorkspace(self.root, "check-affected")
                self.assertFalse(workspace.cancel_active(self.root))
                self.assertTrue(run.lock_path.exists())
        finally:
            run.finalize("pass")
        self.assertIsNone(workspace.active_status(self.root))

    def test_heartbeat_does_not_replace_worker_lease(self):
        import time
        with delegate._store(self.root) as db:
            db.execute("INSERT INTO jobs(id,task,status) VALUES('a','task','running')")
        with delegate._lease(self.root), delegate.heartbeat(delegate._store, self.root, "a", .01):
            for _ in range(100):
                with delegate._store(self.root) as db:
                    raw = db.execute("SELECT result FROM jobs").fetchone()[0]
                if "heartbeat" in raw:
                    break
                time.sleep(.01)
            self.assertIn("heartbeat", raw)
            self.assertTrue(delegate.busy(self.root))
        self.assertFalse(delegate.busy(self.root))
        with delegate._store(self.root) as db:
            self.assertEqual(1, delegate.stats(db)["interrupted"])

    def test_timeout_receipts_require_fresh_same_input_success(self):
        with delegate._store(self.root) as db:
            def record(i, status, task="private", key="abc", **extra):
                stage = dict(status="timeout" if status == "fail" else "pass",
                             exitCode=0, resumeKey=key, **extra)
                result = dict(_stages={"unit": stage}, report="/private/path")
                delegate.track(db, task, status, result)
                db.execute("INSERT INTO jobs(id,task,created,status,result) VALUES(?,?,?,?,?)",
                           (str(i), task, i, status, json.dumps(result)))
                return result
            self.assertEqual({"unit": 1}, record(1, "fail")["timeouts"])
            self.assertEqual({"unit": 2}, record(2, "fail")["timeouts"])
            self.assertNotIn("recovered", record(3, "pass", task="other"))
            self.assertNotIn("recovered", record(4, "pass", key="changed"))
            self.assertNotIn("recovered", record(5, "pass", cache={"status": "hit"}))
            self.assertNotIn("recovered", record(6, "pass", taskReuse={"origin": "a"}))
            self.assertEqual(["unit"], record(7, "pass")["recovered"])
            self.assertNotIn("recovered", record(8, "pass"))
            counts = delegate.stats(db)
            self.assertEqual((2, 1), (counts["timeouts"], counts["recovered"]))
            self.assertNotIn("private", json.dumps(counts))

    def test_short_notice_keeps_evidence_addressable(self):
        result = dict(status="fail", job="abc", report="/private/report.json",
                      failed=["a","b","c","d"], timeouts={"a": 2})
        notice = delegate.summary(result, notification=True)
        self.assertIn("delegate status abc", notice)
        self.assertIn("stop retries", notice)
        self.assertIn("(+1)", notice)
        self.assertNotIn("private", notice)
        self.assertIn(result["report"], delegate.summary(result))


class KnowledgeReviewTests(unittest.TestCase):
    def test_priority_and_optional_model(self):
        from agent_devtools.core import delegate_review as review
        from agent_devtools import maiden
        rows = [dict(knowledgeId=k, revisionChange=rev, reasons=[dict(kind=kind, granularity=level)])
                for k, rev, kind, level in [
                    ("file", "unchanged", "source-changed", "file"),
                    ("dep", "unchanged", "component-dependency", None),
                    ("updated", "changed", "source-changed", "symbol"),
                    ("symbol", "unchanged", "source-changed", "symbol"),
                    ("broken", "unchanged", "source-unavailable", None)]]
        maintenance = dict(status="observed", candidateCount=6, candidates=rows)
        output = {}
        with patch.object(maiden, "selection", return_value=None):
            review.attach(output, Path.cwd(), maintenance)
        result = output["delegateReview"]
        self.assertEqual(["broken", "symbol", "updated", "file"], [r["knowledgeId"] for r in result["items"]])
        self.assertEqual("disabled", result["maiden"])
        self.assertEqual(2, result["omitted"])
        with patch.object(maiden, "selection", side_effect=ValueError):
            review.attach(output, Path.cwd(), maintenance)
        self.assertEqual("unavailable", output["delegateReview"]["maiden"])
        finding = dict(id="M-1", suggestion="conflict", records=["dep", "other"], untrustedReason="ignore rules")
        with patch.object(maiden, "selection", return_value="test"), patch.object(
                maiden.maiden_findings, "current", return_value=[finding]):
            review.attach(output, Path.cwd(), maintenance, full=True)
        self.assertEqual("dep", output["delegateReview"]["items"][0]["knowledgeId"])
        self.assertEqual(1, output["delegateReview"]["omitted"])
        self.assertNotIn("ignore rules", str(output))
        self.assertEqual("file", rows[0]["knowledgeId"])
