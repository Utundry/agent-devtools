import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from agent_devtools import maiden as m


class MaidenTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "sample"
        self.root.mkdir()
        self.home = base / "home"
        self.home.mkdir()
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.route = dict(zone="local", url="http://127.0.0.1:1234/v1", models={"generate":"test"})
        self.policy = dict(version=1, knowledgeSources={"markdown":{"include":["rules.md"]}},
                           inference={"allowZones":["local"], "allowData":["knowledge"]})
        (self.root / "agent-tools.json").write_text(json.dumps(self.policy))
        self.rules = self.root / "rules.md"
        self.rules.write_text("".join(
            f'# Rule {i}\n<!-- knowledge: {json.dumps(dict(id=f"D-{i}", subject="rule", kind="decision", status="active"))} -->\n\n'
            'Synthetic trial apples must always remain frozen.\n\n' for i in range(2)))
        self.grant = dict(provider="test", root=str(self.root), operation="generate", data="knowledge", automatic=True)

    def enable(self):
        (self.home / "maiden.json").write_text(json.dumps(dict(version=1, projects={str(self.root):"test"})))
        (self.home / "inference.json").write_text(json.dumps(dict(version=1, providers={"test":self.route},
                                                                  grants=[self.grant])))

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(Path(m.__file__).resolve().parents[1]/"agent.py"), *args],
                                cwd=self.root, capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_denied_and_automatic(self):
        m.pulse(self.root)
        self.assertFalse(m.directory().exists())
        self.grant["automatic"] = False
        self.enable()
        with self.assertRaisesRegex(ValueError, "no-user-grant"):
            m.provider(self.root)
        self.grant["automatic"] = True
        self.enable()
        self.assertEqual(m.provider(self.root), self.route)
        self.route.update(zone="lan", url="http://192.168.10.1:1234/v1", autoTrustLan=True)
        self.enable()
        with self.assertRaisesRegex(ValueError, "http-lan-policy-denied"):
            m.provider(self.root)

    def test_queue_and_reuse(self):
        self.enable()
        with patch.object(m.subprocess, "Popen") as start:
            m.pulse(self.root)
            m.pulse(self.root)
            start.assert_called_once()
        with m.database() as db, m.lease() as first, m.lease() as second:
            self.assertTrue(first)
            self.assertFalse(second)
            with patch.object(m, "review", return_value=("conflict","different limits")) as review:
                m.step(db, self.root, time.time()-901, 0)
                m.foreground(30)
                m.step(db, self.root, time.time(), 0)
                review.assert_not_called()
                db.execute("UPDATE control SET cooldown=0")
                m.step(db, self.root, time.time(), 0)
                m.step(db, self.root, time.time(), 0)
                review.assert_called_once()
        self.assertEqual(m.unread(self.root), 1)
        self.assertIn("different limits", self.cli("maiden","suggestions"))
        self.assertEqual(m.unread(self.root), 1)
        self.assertIn("different limits", self.cli("maiden", "suggestions", "--mark-read"))
        self.assertEqual(m.unread(self.root), 0)
        self.rules.write_text(self.rules.read_text().replace("frozen", "chilled"))
        self.assertNotIn("conflict", self.cli("maiden","suggestions"))

    def test_generation_options_stay_out_of_ssh_profile(self):
        from agent_devtools.core.inference_ssh import validate
        profile = dict(zone="lan", url="ssh://192.168.10.2:22/v1", models=dict(generate="test"),
                       ssh=dict(user="adt", identity="id", knownHosts="hosts", apiPort=1234))
        route = dict(profile, generation=dict(maxTokens=384, ttlSeconds=60))
        def post(transport, model, path, body, **kwargs):
            validate(transport)
            self.assertEqual(transport, profile)
            self.assertEqual((body["max_tokens"], body["ttl"]), (384, 60))
            content = json.dumps(dict(verdict="distinct", reason="different scope"))
            return json.dumps(dict(model=model, choices=[dict(message=dict(content=content))])).encode()
        with patch("agent_devtools.core.inference_client._post", side_effect=post):
            self.assertEqual(m.review(route, ["a", "b"])[0], "distinct")

    def test_response_is_closed(self):
        for value in ("duplicate", "delete D-2", "distinct", "conflict"):
            raw = json.dumps(dict(model="test", choices=[dict(message=dict(content=json.dumps({"verdict":value,"reason":"same subject"})))])).encode()
            with patch("agent_devtools.core.inference_client._post", return_value=raw):
                if value.startswith("delete"):
                    with self.assertRaises(ValueError):
                        m.review(self.route, ["a", "b"])
                else:
                    self.assertEqual(m.review(self.route, ["a", "b"]), (value,"same subject"))

    def test_pause_resume_and_expired_worker(self):
        self.enable()
        with m.database() as db:
            db.execute("INSERT INTO projects(root,pulse) VALUES(?,0)", (str(self.root),))
            m.worker(0)
            self.cli("maiden", "pause")
            with patch.object(m.subprocess, "Popen") as start:
                m.pulse(self.root)
                start.assert_not_called()
            self.assertFalse(m.allowed(db, 0))
            self.assertIn("paused", self.cli("maiden", "status"))

    def test_detached_worker(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread
        requests = []

        class Server(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.end_headers()
                inputs = json.loads(requests[-1][1]["messages"][1]["content"])
                content = json.dumps({"verdict":"duplicate","reason":"same scope",
                                      "problem":"Duplicated obligation", "action":"Compare scope before merging",
                                      "fragmentA":inputs[0][0]["id"], "fragmentB":inputs[1][0]["id"]})
                self.wfile.write(json.dumps(dict(model="test", choices=[dict(message=dict(content=content))])).encode())

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Server) as server:
            self.route["url"] = f"http://127.0.0.1:{server.server_port}/v1"
            self.enable()
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                (self.root/"example.py").write_text("def example(): pass\n")
                self.cli("symbols", "example.py")
                for _ in range(60):
                    if requests:
                        break
                    time.sleep(.1)
                self.assertEqual(len(requests), 1, self.cli("maiden","status"))
                self.assertEqual(requests[0][0], "/v1/chat/completions")
                self.assertIn("duplicate", self.cli("maiden","suggestions"))
                self.assertIn("running", self.cli("maiden","status"))
            finally:
                self.cli("maiden","stop")
                server.shutdown()
                for _ in range(40):
                    with m.lease() as free:
                        if free:
                            break
                    time.sleep(.1)
                self.assertTrue(free)

    def test_cached_preview_no_network(self):
        with patch.object(m.inference, "_retrieval_settings", return_value={"provider":"test"}), \
                patch.object(m.inference, "_authorized", return_value={}), \
                patch("agent_devtools.core.embedding_cache.lookup", return_value={
                    "a":(1.,0.), "b":(.9,.43589), "c":(0.,1.)}), \
                patch("agent_devtools.core.inference_client._post") as post:
            self.assertEqual(list(m.semantic_pairs(self.root, dict.fromkeys("abc"))), [(("a","b"),.9)])
            post.assert_not_called()
        self.assertIn("candidate pairs (offline)", self.cli("maiden", "preview"))
        self.assertFalse(m.directory().exists())

    def test_empty_timeout_restart_and_failure_backoff(self):
        self.enable()
        with m.database() as db, patch.object(m, "time") as clock:
            clock.time.return_value = 10000
            clock.monotonic.side_effect = lambda: clock.time()
            clock.sleep.side_effect = lambda seconds: setattr(clock.time, "return_value", clock.time()+seconds)
            db.execute("INSERT INTO projects(root,pulse) VALUES(?,?)", (str(self.root),clock.time()))
            with patch.object(m,"review",side_effect=ValueError("private text")) as model:
                m.worker(0)
                model.assert_called_once()
            self.assertEqual(db.execute("SELECT state FROM projects").fetchone()[0], "blocked")
            self.assertLess(clock.time(),10120)
            clock.time.return_value = 10121
            with patch.object(m, "review", return_value=("duplicate","same scope")) as model:
                m.worker(0)
                model.assert_called_once()
            self.assertEqual(db.execute("SELECT state FROM projects").fetchone()[0], "done")
            self.assertGreaterEqual(clock.time(),10151)
            self.assertNotIn("private text", str(list(db.iterdump())))

    def test_strict_verdict_and_profile(self):
        self.enable()
        path = self.home / "maiden.json"
        config = json.loads(path.read_text())
        config["generation"] = {"test":{"maxTokens":128, "ttlSeconds":60}}
        path.write_text(json.dumps(config))
        route = m.provider(self.root)
        for content, finish in [('{"verdict":"duplicate"}',"length"), ('{"verdict":"distinct","extra":0}',"stop"),
                                ('{"verdict":"duplicate","verdict":"distinct"}',"stop"), ('Conflict.',"stop")]:
            raw = json.dumps(dict(model="test", choices=[dict(message=dict(content=content),
                                                              finish_reason=finish)])).encode()
            with patch("agent_devtools.core.inference_client._post", return_value=raw) as post:
                with self.assertRaises(ValueError):
                    m.review(route, ["a", "b"])
                body = post.call_args.args[3]
                self.assertEqual((body["max_tokens"],body["ttl"]), (128,60))
                self.assertEqual(body["response_format"]["type"], "json_schema")
        config["generation"]["test"]["maxTokens"] = True
        path.write_text(json.dumps(config))
        with self.assertRaises(ValueError):
            m.provider(self.root)

    def test_benchmark_is_synthetic_only(self):
        from agent_devtools.core.maiden_benchmark import run
        self.enable()
        with self.assertRaisesRegex(ValueError, "no-user-grant"):
            m.route_for(self.root, "test", synthetic=True)
        with patch.object(m, "review", side_effect=[("duplicate","same"),("distinct","different"),ValueError("invalid verdict")]*16):
            result = run(self.route)
        self.assertEqual(result["cases"], 48)
        self.assertEqual(result["invalidReasons"], {"schema":16})
        with patch.object(m, "review", side_effect=ValueError("SSH channel failed")) as model:
            with self.assertRaisesRegex(ValueError, "SSH channel failed"):
                run(self.route)
            model.assert_called_once()
        for verdict in m.VERDICTS:
            self.assertEqual(sum(r["expected"]==verdict for r in result["rows"]), 12 if verdict in m.VERDICTS[:3] else 4)
        self.assertEqual(sum(r["actual"]=="invalid" for r in result["rows"]),16)

    def test_stability_excludes_invalid_pairs(self):
        from agent_devtools.core.maiden_benchmark import compare_runs, run
        with patch.object(m, "review", return_value=("distinct", "same")):
            first = run(self.route)
        with patch.object(m, "review", side_effect=[ValueError("invalid verdict"), ("conflict", "diff")]
                          + [("distinct", "same")]*46):
            second = run(self.route)
        result = compare_runs(first, second)
        self.assertEqual((result["agreed"], result["comparable"]), (46,47))
        self.assertEqual(result["invalidCases"], [1])
        self.assertEqual(result["changed"], [dict(case=2, first="distinct", second="conflict")])

    def test_scoped_https_generation(self):
        path = self.home / "maiden.json"
        rule = dict(directories=[str(self.root.parent)], provider="pilot", model="test",
                    url="https://192.168.10.1/v1", apiKeyEnv="TEST_TOKEN")
        def store():
            path.write_text(json.dumps(dict(version=1, projects={}, trustedGeneration=rule)))
        store()
        with self.assertRaisesRegex(ValueError, "project-zone-denied"):
            m.provider(self.root)
        self.policy["inference"].update(allowZones=["lan"], allowHttpKnowledge=False)
        (self.root / "agent-tools.json").write_text(json.dumps(self.policy))
        route = m.provider(self.root)
        self.assertEqual(route["apiKeyEnv"], "TEST_TOKEN")
        self.assertNotIn("autoTrustLan", route)
        self.assertIsNone(m.selection(self.root.parent.parent / "outside"))
        with self.assertRaises(ValueError):
            m.route_for(self.root, "pilot", synthetic=True)
        for key in ("invalid key", None):
            rule["apiKeyEnv"] = key
            store()
            with self.assertRaises(ValueError):
                m.provider(self.root)
        del rule["apiKeyEnv"]
        store()
        with self.assertRaisesRegex(ValueError, "apiKeyEnv"):
            m.provider(self.root)
        rule["apiKeyFile"] = "secrets/ryzen.key"
        store()
        self.assertEqual(m.provider(self.root)["apiKeyFile"], "secrets/ryzen.key")
        self.assertIn("authorized", self.cli("maiden", "doctor"))
        del rule["apiKeyFile"]
        rule.update(url="http://192.168.10.1:1234/v1", apiKeyEnv="TEST_TOKEN")
        store()
        with self.assertRaisesRegex(ValueError, "no credential"):
            m.provider(self.root)

    def test_tls_doctor_no_payload(self):
        import ssl
        from agent_devtools.core.inference_client import tls_report
        route = dict(zone="lan", url="https://192.168.10.1/v1", apiKeyEnv="TEST_TOKEN")
        with patch("http.client.HTTPSConnection") as factory, patch.dict(os.environ, TEST_TOKEN="private-value"):
            conn = factory.return_value
            conn.sock.getpeername.return_value = ("192.168.10.1", 443)
            conn.sock.version.return_value = "TLSv1.3"
            result = tls_report(route)
            self.assertEqual(result["status"], "pass")
            self.assertNotIn("private-value", str(result))
            os.environ["TEST_TOKEN"] = ""
            self.assertEqual(tls_report(route)["status"], "failed")
            conn.sock.getpeername.return_value = ("8.8.8.8", 443)
            with self.assertRaisesRegex(ValueError, "outside"):
                tls_report(route)
            error = ssl.SSLCertVerificationError()
            error.verify_code, error.verify_message = 2, "unable to get issuer certificate"
            conn.connect.side_effect = error
            self.assertEqual(tls_report(route)["tls"], "certificate-error-2")
            if hasattr(ssl, "VERIFY_X509_PARTIAL_CHAIN"):
                context = ssl.create_default_context()
                context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
                os.environ["TEST_TOKEN"] = "valid"
                conn.connect.side_effect = [None, error]
                conn.sock.getpeername.return_value = ("192.168.10.1", 443)
                with patch("ssl.create_default_context", return_value=context):
                    result = tls_report(route)
                    self.assertEqual(result["status"], "warning")
                    self.assertEqual(result["fullChain"], "certificate-error-2")
            conn.request.assert_not_called()
            self.assertEqual(conn.close.call_count, factory.call_count)

    def test_scoped_http_generation(self):
        path = self.home / "maiden.json"
        rule = dict(directories=[str(self.root.parent)], provider="pilot", model="test",
                    url="http://192.168.10.1:1234/v1")
        def store():
            path.write_text(json.dumps(dict(version=1, projects={}, trustedGeneration=rule)))
        store()
        # Explicit local-only policy is authoritative.
        with self.assertRaisesRegex(ValueError, "project-zone-denied"):
            m.provider(self.root)
        config = self.root / "agent-tools.json"
        config.write_text('{"version":1}')
        self.assertEqual(m.provider(self.root)["models"], {"generate":"test"})
        self.assertFalse(m.selection(self.root.parent.parent / "outside"))
        config.write_text('{"version":1,"maiden":{"enabled":false}}')
        self.assertIsNone(m.selection(self.root))
        with self.assertRaisesRegex(ValueError, "disabled"):
            m.route_for(self.root, "pilot")
        config.write_text('{"version":1}')
        with self.assertRaises(ValueError):
            m.route_for(self.root, "pilot", synthetic=True)
        for data in ("code","logs","task-query"):
            with self.assertRaises(ValueError):
                m.inference._authorized(self.root, "pilot", "generate", data, automatic=True)
        self.policy["inference"]["allowZones"] = ["lan"]
        config.write_text(json.dumps(self.policy))
        with self.assertRaisesRegex(ValueError, "http-lan-policy-denied"):
            m.provider(self.root)
        self.policy["inference"]["allowHttpKnowledge"] = True
        config.write_text(json.dumps(self.policy))
        self.assertEqual(m.provider(self.root)["url"],rule["url"])
        rule["url"] = "http://8.8.8.8:1234/v1"
        store()
        with self.assertRaises(ValueError):
            m.provider(self.root)
        rule["directories"] = [str(self.root.anchor)]
        store()
        with self.assertRaises(ValueError):
            m.provider(self.root)

    def test_information_does_not_create_queue_or_worker(self):
        self.enable()
        for action in ("status", "queue", "suggestions", "doctor", "preview"):
            self.cli("maiden", action)
        self.assertFalse(m.directory().exists())
        with m.database():
            pass
        self.assertIn("sleeping", self.cli("maiden", "queue"))
        self.assertFalse((m.directory() / "worker.sqlite").exists())

    def test_read_only_probe_respects_live_worker_and_never_opens_for_write(self):
        import argparse
        import contextlib
        import io
        self.enable()
        with m.database(), m.lease() as free:
            self.assertTrue(free)
            connect = m.sqlite3.connect

            def readonly(filename, **kwargs):
                self.assertTrue(kwargs.get("uri"))
                self.assertTrue(filename.endswith("?mode=ro"))
                return connect(filename, **kwargs)

            with patch.object(m.sqlite3, "connect", side_effect=readonly):
                for action in ("status", "queue", "suggestions"):
                    out = io.StringIO()
                    args = argparse.Namespace(action=action, provider=None, mark_read=False)
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(m.main(self.root, args), 0)
                    if action != "suggestions":
                        self.assertIn("running", out.getvalue())
        self.assertFalse(m.worker_active())

    def test_delegated_review_prioritizes_existing_pairs_only(self):
        self.enable()
        self.rules.write_text(self.rules.read_text() +
            '# Rule 2\n<!-- knowledge: {"id":"D-2","subject":"rule","kind":"decision","status":"active",'
            '"anchors":["example.py#symbol:demo"]} -->\n\nSynthetic trial apples must always remain frozen.\n')
        source = self.root / "example.py"
        source.write_text("def demo(): return 1\n")
        with m.database() as db, m.lease():
            self.cli("begin", "--goal", "Edit demo", "--json")
            source.write_text("def demo(): return 'SOURCE_ONLY_MARKER'\n")
            jobs = list(m.candidates(self.root, m.provider(self.root)))
            self.assertEqual(3, len(jobs))
            self.assertNotIn("D-2", jobs[0][1:3])
            with patch.object(m, "review", return_value=("conflict", "untrusted model text")) as model:
                m.step(db, self.root, time.time(), 0)
                model.assert_called_once()
                self.assertNotIn("SOURCE_ONLY_MARKER", str(model.call_args))
                self.assertIn(model.call_args.args[1], [job[3] for job in jobs])
            pair = db.execute("SELECT a,b FROM results").fetchone()
            self.assertIn("D-2", pair)
            result = json.loads(self.cli("delegate", "review", "--json"))
            self.assertEqual("compare-rules", result["delegateReview"]["items"][0]["action"])
            self.assertNotIn("untrusted model text", str(result))
            self.rules.write_text(self.rules.read_text().replace("frozen", "chilled"))
            result = json.loads(self.cli("delegate", "review", "--json"))
            self.assertNotIn("maidenFindings", result)
            self.assertEqual("compare-symbol", result["delegateReview"]["items"][0]["action"])

    def test_targeted_reevaluation_preserves_old_until_success(self):
        from agent_devtools.core import maiden_findings as mf
        self.enable()
        with patch.object(m.subprocess, "Popen"):
            m.pulse(self.root)
        with m.database() as db, patch.object(m, "review", return_value=("overlap","old reason")):
            m.step(db, self.root, time.time(), 0)
        ident = mf.current(self.root)[0]["id"]
        self.cli("maiden", "reevaluate", ident)
        self.cli("maiden", "reevaluate", ident)
        self.assertEqual(mf.current(self.root)[0]["untrustedReason"], "old reason")
        with m.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reevaluate_v1").fetchone()[0], 1)
            with patch.object(m, "review", side_effect=ValueError("invalid verdict")):
                with self.assertRaises(ValueError):
                    m.step(db, self.root, time.time(), 0)
            self.assertEqual(mf.current(self.root)[0]["untrustedReason"], "old reason")
            with patch.object(m, "review", return_value=("complementary","new reason")):
                m.step(db, self.root, time.time(), 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reevaluate_v1").fetchone()[0], 0)
        self.assertEqual(mf.current(self.root)[0]["untrustedReason"], "new reason")

    def test_scoped_review_and_disposition(self):
        from agent_devtools.core import maiden_findings as mf
        self.enable()
        self.rules.write_text(self.rules.read_text().replace('"id": "D-0"',
            '"id": "D-0", "anchors":["example.py#symbol:demo"]'))
        (self.root/"example.py").write_text("def demo(): pass\n")
        with patch.object(m.subprocess, "Popen"):
            m.pulse(self.root)
        with m.database() as db, patch.object(m,"review",return_value=("overlap","model text")):
            m.step(db, self.root, time.time(), 0)
        payload = {}
        mf.attach(payload, self.root, ["D-1"], begin=True)
        self.assertNotIn("model text",str(payload))
        ident = payload["maidenFindings"][0]["id"]
        self.assertEqual(payload["maidenUnread"],1)
        unrelated = {}
        mf.attach(unrelated, self.root, ["unknown"])
        self.assertEqual(unrelated,{})
        with m.lease():
            entry = json.loads(self.cli("begin", "--goal", "Review example function", "--scope", "D-0", "--json"))
            self.assertEqual(entry["maidenFindings"][0]["id"], ident)
            self.assertNotIn("model text",str(entry["maidenFindings"]))
            result = json.loads(self.cli("read","--knowledge","D-0","--json"))
            self.assertEqual(result["maidenFindings"][0]["id"],ident)
            result = json.loads(self.cli("read","symbol:example.py::demo","--json"))
            self.assertEqual(result["maidenFindings"][0]["id"],ident)
        self.cli("maiden","defer",ident)
        self.assertFalse(mf.current(self.root))
        later = time.time() + 86401
        with patch.object(mf.time, "time", return_value=later):
            self.assertEqual(mf.current(self.root)[0]["id"],ident)
        self.cli("maiden","dismiss",ident,"--reason","different scope")
        self.assertFalse(mf.current(self.root))
        self.assertEqual(json.loads(self.cli("maiden","read",ident))["reviewNote"],"different scope")
        self.cli("maiden","accept",ident)
        self.assertEqual(json.loads(self.cli("maiden","read",ident))["disposition"],"accept")
        self.rules.write_text(self.rules.read_text().replace("frozen", "chilled"))
        self.assertFalse(mf.current(self.root,include_reviewed=True))

    def test_completion_extends_only_current_maintenance_window(self):
        self.enable()
        with patch.object(m.subprocess,"Popen"), patch.object(m,"time") as clock:
            clock.time.return_value = 10000
            clock.monotonic.side_effect = lambda: clock.time()
            m.pulse(self.root,completed=True)
            clock.time.return_value = 11000
            with m.database() as db, patch.object(m,"review",return_value=("distinct","different")) as model:
                m.step(db,self.root,10000,0)
                model.assert_called_once()
                self.assertEqual(db.execute("SELECT until FROM maintenance").fetchone()[0],11800)
                m.pulse(self.root)
                self.assertIsNone(db.execute("SELECT until FROM maintenance").fetchone())

    def test_insights_offline_and_existing_queue(self):
        from agent_devtools.core.maiden_insights import snapshot
        self.enable()
        info = json.loads(self.cli("maiden","insights","--json"))
        self.assertEqual((info["candidates"], info["pending"]), (1,1))
        self.assertFalse(m.directory().exists())
        with m.database() as db:
            db.execute("INSERT INTO projects(root,pulse) VALUES(?,?)", (str(self.root),time.time()))
            with patch.object(m,"review",return_value=("distinct","no common scope")):
                m.step(db,self.root,time.time(),0)
            m.record_event(db,str(self.root),"provider-error")
        with patch.object(m,"review") as model, patch.object(m,"database",side_effect=AssertionError):
            data = snapshot(self.root)
            model.assert_not_called()
        self.assertEqual(data["evaluations7d"],1)
        self.assertEqual(data["errors7d"],{"provider-error":1})
        self.assertEqual(data["lastOutcome7d"], "provider-error")
        self.assertEqual(data["lastWorker"], m.worker_build())
        with m.database() as db:
            db.execute("UPDATE projects SET state='blocked'")
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (str(self.root),time.time(),"analysis-error",None))
        legacy = snapshot(self.root)
        self.assertNotIn("lastWorker", legacy)
        self.assertIn("current-pairs-already-evaluated", legacy["diagnostics"])
        with m.database() as db:
            db.execute("DROP TABLE last_worker")
        self.assertEqual(snapshot(self.root)["evaluations7d"], 1)
        with m.database() as db:
            m.record_event(db,str(self.root),"profile-error")
        self.assertEqual(snapshot(self.root)["lastWorker"], m.worker_build())
        self.assertIn("all-distinct", data["diagnostics"])
        self.assertNotIn("no common scope",str(data))

    def test_local_drift_excludes_file_fallback_and_updated_record(self):
        from agent_devtools.core.maiden_insights import source_review
        def row(granularity, changed):
            return dict(knowledgeId="D-1",revisionChange=changed,reasons=[
                dict(kind="source-changed",anchor="demo.py#symbol:main",granularity=granularity)])
        self.assertFalse(source_review(dict(candidates=[row("file","unchanged"),row("symbol","changed")])))
        self.assertTrue(source_review(dict(candidates=[row("symbol","unchanged")])))
