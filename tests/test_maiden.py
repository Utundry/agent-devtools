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
        self.assertEqual(m.unread(self.root), 0)
        self.rules.write_text(self.rules.read_text().replace("frozen", "chilled"))
        self.assertNotIn("conflict", self.cli("maiden","suggestions"))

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
                content = json.dumps({"verdict":"duplicate","reason":"same scope"})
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
        with patch.object(m, "review", side_effect=[("duplicate","same"),("distinct","different"),ValueError("invalid")]*16):
            result = run(self.route)
        self.assertEqual(result["cases"], 48)
        for verdict in m.VERDICTS:
            self.assertEqual(sum(r["expected"]==verdict for r in result["rows"]), 12 if verdict in m.VERDICTS[:3] else 4)
        self.assertEqual(sum(r["actual"]=="invalid" for r in result["rows"]),16)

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
