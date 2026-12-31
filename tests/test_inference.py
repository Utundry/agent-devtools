import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_devtools import inference


class InferencePlan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "project"
        self.root.mkdir()
        self.home = self.root.parent / "user"
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(self.home), TEST_TOKEN="private-value")
        env.start()
        self.addCleanup(env.stop)
        self.path = self.home / "inference.json"
        self.config = self.root / "agent-tools.json"
        self.settings = {"version": 1, "providers": {
            "desktop": {"zone": "local", "url": "http://127.0.0.1:1234/v1", "models": {"embed": "small"}},
            "laptop": {"zone": "lan", "url": "https://laptop.example/v1", "apiKeyEnv": "TEST_TOKEN",
                       "models": {"generate": "small:3b"}},
            "cloud": {"zone": "cloud", "url": "https://api.example/v1", "apiKeyEnv": "TEST_TOKEN",
                      "models": {"generate": "large"}}},
            "grants": [{"root": str(self.root), "provider": "laptop", "operation": "generate", "data": "code"}]}

    def write(self):
        self.home.mkdir(exist_ok=True)
        self.path.write_text(json.dumps(self.settings))
        self.config.write_text(json.dumps({"version": 1, "projectId": "demo", "inference": {
            "allowZones": ["local", "lan", "cloud"], "allowData": ["code", "logs"]}}))

    def test_optional_and_offline(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError), patch("socket.socket", side_effect=AssertionError):
            self.assertEqual([], inference.plan(self.root, "embed", "knowledge")["providers"])
            self.assertFalse(self.home.exists())
            self.write()
            report = inference.plan(self.root, "generate", "code")
        self.assertFalse(report["executionEnabled"])
        self.assertEqual(["blocked", "candidate", "blocked"], [p["status"] for p in report["providers"]])
        self.assertIn("unsupported-operation", report["providers"][0]["reasons"])
        self.assertIn("no-user-grant", report["providers"][2]["reasons"])

    def test_no_inherited_access(self):
        self.write()
        other = self.root.parent / "clone"
        other.mkdir()
        (other / "agent-tools.json").write_bytes(self.config.read_bytes())
        for root, op, data in [(other, "generate", "code"), (self.root, "generate", "logs"),
                               (self.root, "embed", "code")]:
            self.assertTrue(all(p["status"] == "blocked" for p in inference.plan(root, op, data)["providers"]))
        self.config.write_text('{"version":1}')
        row = inference.plan(self.root, "generate", "code")["providers"][1]
        self.assertEqual(["project-zone-denied", "project-data-denied"], row["reasons"])

    def test_invalid_settings(self):
        for change in ({"url": "http://laptop.example"}, {"url": "https://user:token@host"},
                       {"url": "https://host?key=private-value"}, {"apiKey": "private-value"},
                       {"zone": "local"}, {"models": {"run": "bad"}}):
            with self.subTest(change=change):
                self.write()
                obj = json.loads(self.path.read_text())
                obj["providers"]["laptop"].update(change)
                self.path.write_text(json.dumps(obj))
                with self.assertRaises(ValueError):
                    inference.plan(self.root, "generate", "code")
        self.path.write_text('{"version":1,"version":1,"providers":{},"grants":[]}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            inference.plan(self.root, "generate", "code")

    def test_cli_no_secret_output_or_project_override(self):
        self.write()
        for invalid in (False, True):
            if invalid:
                self.config.write_text('{"inference":{"apiKey":"private-value"}}')
            cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / "agent.py"),
                   "inference", "plan", "--operation", "generate", "--data", "code", "--json"]
            proc = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True, timeout=30)
            self.assertEqual(2 if invalid else 0, proc.returncode, proc.stderr)
            for value in ("private-value", "TEST_TOKEN", "laptop.example", str(self.root)):
                self.assertNotIn(value, proc.stdout + proc.stderr)
            if not invalid:
                self.assertTrue(json.loads(proc.stdout)["offline"])

    def test_probe_restricts_grants_and_cloud(self):
        self.settings["grants"].append(dict(root=str(self.root), provider="cloud",
                                            operation="generate", data="synthetic"))
        self.write()
        with patch("agent_devtools.core.inference_client.probe") as request:
            with self.assertRaisesRegex(ValueError, "blocked"):
                inference.probe(self.root, "laptop", "generate")
            self.config.write_text('{"inference":{"allowZones":["cloud"],"allowData":["synthetic"]}}')
            with self.assertRaisesRegex(ValueError, "cloud probes disabled"):
                inference.probe(self.root, "cloud", "generate")
            request.assert_not_called()

    def test_peer_and_response_validation(self):
        from agent_devtools.core.inference_client import _peer_ok, _validate
        self.assertTrue(_peer_ok("local", "::1"))
        self.assertTrue(_peer_ok("lan", "192.168.10.5"))
        self.assertFalse(_peer_ok("lan", "8.8.8.8"))
        self.assertFalse(_peer_ok("local", "192.168.10.5"))
        for raw in (b'{}', b'{"model":"wrong","data":[{"embedding":[1]}]}',
                    b'{"model":"small","data":[{"embedding":[NaN]}]}', b'invalid'):
            with self.assertRaisesRegex(ValueError, "invalid probe"):
                _validate(raw, "small", "embed")

    def test_local_probe_synthetic_only(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread
        from agent_devtools.core.inference_client import LIMIT
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, body, self.headers.get("Authorization")))
                self.send_response(self.server.code)
                self.send_header("Location", "/redirect")
                self.end_headers()
                self.wfile.write(self.server.reply)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        provider = self.settings["providers"]["desktop"]
        provider.update(url=f"http://127.0.0.1:{server.server_port}/v1", apiKeyEnv="TEST_TOKEN")
        provider["models"]["generate"] = "small"
        for op in ("generate", "embed"):
            self.settings["grants"].append(dict(root=str(self.root), provider="desktop",
                                                operation=op, data="synthetic"))
        self.write()
        self.config.write_text('{"inference":{"allowZones":["local"],"allowData":["synthetic"]}}')
        server.code = 200
        server.reply = b'{"model":"small","data":[{"embedding":[0.1,0.2]}]}'
        result = inference.probe(self.root, "desktop", "embed")
        self.assertEqual(result["dimensions"], 2)
        self.assertEqual(seen[-1], ("/v1/embeddings", {"model":"small", "input":"Synthetic connectivity test."},
                                    "Bearer private-value"))
        server.reply = b'{"model":"small","choices":[{"message":{"content":"private-value"}}]}'
        result = inference.probe(self.root, "desktop", "generate")
        self.assertNotIn("private-value", str(result))
        self.assertEqual(seen[-1][0], "/v1/chat/completions")
        self.assertEqual(seen[-1][1]["messages"][0]["content"], "Reply with OK.")
        for code in (302, 401, 429):
            server.code = code
            with self.assertRaisesRegex(ValueError, f"HTTP {code}"):
                inference.probe(self.root, "desktop", "embed")
        self.assertEqual(len(seen), 5)
        server.code = 200
        server.reply = b'x' * (LIMIT + 1)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            inference.probe(self.root, "desktop", "embed")

    @unittest.skipUnless(os.name == "posix", "private POSIX key file")
    def test_private_provider_key(self):
        from agent_devtools.core.inference_client import _credential, probe
        provider = self.settings["providers"]["laptop"]
        del provider["apiKeyEnv"]
        provider["apiKeyFile"] = "secrets/test.key"
        self.write()
        report = inference.plan(self.root, "generate", "code")
        self.assertNotIn("test.key", json.dumps(report))
        self.assertEqual(report["providers"][1]["status"], "candidate")
        directory = self.home / "secrets"
        directory.mkdir(mode=0o700)
        key = directory / "test.key"
        with self.assertRaises(ValueError):
            _credential(provider)
        key.write_bytes(b"private-test-token\r\n")
        key.chmod(0o600)
        with patch("http.client.HTTPSConnection") as transport:
            conn = transport.return_value
            conn.sock.getpeername.return_value = ("192.168.10.5", 443)
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"model":"small:3b","choices":[{"message":{"content":"OK"}}]}'
            probe(provider, "generate")
            self.assertEqual(conn.request.call_args.args[3]["Authorization"], "Bearer private-test-token")
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            _credential(provider)
        key.chmod(0o600)
        directory.chmod(0o755)
        with self.assertRaises(ValueError):
            _credential(provider)
        directory.chmod(0o700)
        for raw in (b"", b"two\nlines", b"x"*4097, bytes([255])):
            key.write_bytes(raw)
            with self.assertRaises(ValueError):
                _credential(provider)
        key.rename(directory / "target")
        key.symlink_to(directory / "target")
        with self.assertRaises(ValueError):
            _credential(provider)

    def test_key_file_scope(self):
        provider = dict(zone="lan", url="https://192.168.10.1/v1", models={"generate":"model"},
                        apiKeyFile="secrets/test.key")
        inference._provider(provider)
        for change in (dict(apiKeyEnv="TOKEN"), dict(url="http://192.168.10.1:1234/v1", autoTrustLan=True),
                       dict(apiKeyFile="../test.key"), dict(apiKeyFile="secrets/../test.key"),
                       dict(apiKeyFile="/tmp/test.key"), dict(apiKeyFile=None)):
            with self.assertRaises(ValueError):
                inference._provider(dict(provider, **change))

    def test_https_lan_and_timeout(self):
        from agent_devtools.core.inference_client import probe
        provider = self.settings["providers"]["laptop"]
        with patch("http.client.HTTPSConnection") as transport:
            conn = transport.return_value
            conn.sock.getpeername.return_value = ("192.168.10.5", 443)
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"model":"small:3b","choices":[{"message":{"content":"OK"}}]}'
            self.assertEqual(probe(provider, "generate"), {"responseCharacters": 2})
            transport.assert_called_once_with("laptop.example", port=None, timeout=15)
            conn.request.reset_mock()
            conn.sock.getpeername.return_value = ("8.8.8.8", 443)
            with self.assertRaisesRegex(ValueError, "outside provider zone"):
                probe(provider, "generate")
            conn.request.assert_not_called()
            conn.connect.side_effect = TimeoutError("private-value")
            with self.assertRaisesRegex(ValueError, "^probe connection, TLS or HTTP failure$"):
                probe(provider, "generate")
            conn.request.assert_not_called()
            self.assertEqual(conn.close.call_count, 3)
            import ssl
            error = ssl.SSLCertVerificationError("private-value")
            error.verify_code = 20
            conn.connect.side_effect = error
            with self.assertRaisesRegex(ValueError, r"^TLS certificate verification failed \(20\); run inference doctor$"):
                probe(provider, "generate")
            conn.request.assert_not_called()

    def test_project_local_grants_refused(self):
        with patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(self.root / ".user")):
            with self.assertRaisesRegex(ValueError, "outside checkout"):
                inference.plan(self.root, "generate", "synthetic")

    def http_fixture(self):
        host = "192.168.10.5"
        settings = self.settings
        settings["providers"]["laptop"] = {
            "zone": "lan", "url": f"http://{host}:1234/v1", "httpSyntheticIP": host,
            "models": {"generate": "small:3b", "embed": "small"}, "thinking": "qwen-no-think"}
        for operation in ("generate", "embed"):
            settings["grants"].append(dict(root=str(self.root), provider="laptop",
                                            operation=operation, data="synthetic"))
        self.write()
        self.config.write_text(json.dumps({"inference": {"allowZones": ["lan"],
            "allowData": ["synthetic", "code"], "allowHttpSynthetic": True}}))
        return settings["providers"]["laptop"]

    def test_pinned_lan_needs_both_opt_ins_and_no_token(self):
        provider = self.http_fixture()
        self.assertIn("http-synthetic-only-opt-in", inference.plan(self.root, "generate", "code")["providers"][1]["reasons"])
        self.config.write_text('{"inference":{"allowZones":["lan"],"allowData":["synthetic"]}}')
        with self.assertRaisesRegex(ValueError, "http-synthetic"):
            inference.probe(self.root, "laptop", "generate")
        for patch_fields in ({"httpSyntheticIP": "192.168.10.6"}, {"apiKeyEnv": "TEST_TOKEN"},
                             {"httpSyntheticIP": "8.8.8.8", "url": "http://8.8.8.8:1234/v1"},
                             {"thinking": "custom"}, {"zone": "cloud"}):
            with self.subTest(fields=patch_fields), self.assertRaises(ValueError):
                inference._provider({**provider, **patch_fields})

    def test_pinned_http_probe_and_changed_peer(self):
        self.http_fixture()
        with patch("http.client.HTTPConnection") as transport:
            conn = transport.return_value
            conn.sock.getpeername.return_value = ("192.168.10.6", 1234)
            with self.assertRaisesRegex(ValueError, "outside provider zone"):
                inference.probe(self.root, "laptop", "generate")
            conn.request.assert_not_called()
            conn.sock.getpeername.return_value = ("192.168.10.5", 1234)
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"model":"small:3b","choices":[{"message":{"content":"OK"}}]}'
            inference.probe(self.root, "laptop", "generate")
            _, _, body, headers = conn.request.call_args.args
            self.assertNotIn("Authorization", headers)
            self.assertEqual(json.loads(body)["messages"][0]["content"], "Reply with OK. /no_think")

    def test_synthetic_benchmark(self):
        from agent_devtools.core.inference_benchmark import benchmark, _vectors
        provider = self.http_fixture()
        with patch("agent_devtools.core.inference_benchmark._post") as post:
            def embed(_, model, endpoint, body):
                self.assertEqual("/embeddings", endpoint)
                rows = [{"index": i, "embedding": [1, i]} for i in reversed(range(len(body["input"])))]
                return json.dumps({"model": model, "data": rows}).encode()
            post.side_effect = embed
            report = benchmark(provider, "nomic")
            self.assertEqual(4, post.call_count)
            inputs = [text for c in post.call_args_list for text in c.args[3]["input"]]
            self.assertTrue(all(x.startswith("search_document: ") for x in inputs[:6]))
            self.assertTrue(all(x.startswith("search_query: ") for x in inputs[6:]))
            self.assertEqual(14, len(report["results"]))
            self.assertEqual("D-1", report["results"][0]["vector"])
            self.assertEqual([None, None], [r["expected"] for r in report["results"][-2:]])
            post.reset_mock()
            benchmark(provider, "qwen3")
            inputs = [text for c in post.call_args_list for text in c.args[3]["input"]]
            self.assertTrue(all(not x.startswith("Instruct:") for x in inputs[:6]))
            self.assertTrue(all(x.startswith("Instruct: ") and "\nQuery:" in x for x in inputs[6:]))
            post.side_effect = None
            post.return_value = b'{"model":"small","data":[{"index":0,"embedding":[0]}]}'
            with self.assertRaisesRegex(ValueError, "invalid batch"):
                _vectors(provider, ["test"])

    def knowledge_fixture(self):
        self.http_fixture()
        self.settings["grants"].append(dict(root=str(self.root), provider="laptop",
                                            operation="embed", data="knowledge"))
        self.path.write_text(json.dumps(self.settings))
        policy = {"allowZones": ["lan"], "allowData": ["knowledge", "code"], "allowHttpKnowledge": True}
        config = {"version": 1, "inference": policy, "knowledgeSources": {"markdown": {"include": ["rules.md"]}}}
        self.config.write_text(json.dumps(config))
        (self.root / "rules.md").write_text(
            '# Rule\n<!-- knowledge: {"id":"D-TEST","kind":"decision","subject":"demo","status":"active"} -->\n\n'
            'Use a lamp.\n```python\nprivate_code()\n```\n'
            '# Old\n<!-- knowledge: {"id":"D-OLD","kind":"decision","subject":"old","status":"active",'
            '"lifecycleStatus":"rejected"} -->\n\nOld rejected facts.\n')
        return config

    def test_auto_trust_only_for_explicit_knowledge_embedding(self):
        config = self.knowledge_fixture()
        with self.assertRaisesRegex(ValueError, "http-synthetic-only-opt-in"):
            inference._authorized(self.root, "laptop", "embed", "knowledge")
        provider = self.settings["providers"]["laptop"]
        del provider["httpSyntheticIP"]
        provider["autoTrustLan"] = True
        self.path.write_text(json.dumps(self.settings))
        self.assertEqual(provider, inference._authorized(self.root, "laptop", "embed", "knowledge"))
        with self.assertRaisesRegex(ValueError, "http-lan-policy-denied"):
            inference._authorized(self.root, "laptop", "generate", "code")
        config["inference"].pop("allowHttpKnowledge")
        self.config.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "http-lan-policy-denied"):
            inference._authorized(self.root, "laptop", "embed", "knowledge")
        for options in ({"autoTrustLan": "yes"}, {"url": "http://8.8.8.8:1234/v1"},
                        {"url": "http://host.example:1234/v1"}, {"apiKeyEnv": "TEST_TOKEN"}):
            with self.assertRaises(ValueError):
                inference._provider({**provider, **options})

    def test_knowledge_preview_matches_sent_excerpts_and_filters_inactive(self):
        from agent_devtools.core.inference_benchmark import compare_knowledge
        self.knowledge_fixture()
        provider = self.settings["providers"]["laptop"]
        provider["autoTrustLan"] = True
        self.path.write_text(json.dumps(self.settings))
        args = (self.root, inference._authorized(self.root, "laptop", "embed", "knowledge"), ["lamp"], "none")
        with patch("agent_devtools.core.inference_benchmark._vectors") as vectors:
            preview = compare_knowledge(*args, preview=True)
            vectors.assert_not_called()
            self.assertEqual(["demo\nUse a lamp.", "lamp"], preview["inputs"])
            vectors.return_value = [[1.0], [1.0]]
            report = compare_knowledge(*args)
            vectors.assert_called_once_with(provider, preview["inputs"])
            self.assertEqual(["D-TEST"], report["results"][0]["hybrid"])
            self.assertNotIn("inputs", report)
            with self.assertRaises(ValueError):
                compare_knowledge(self.root, provider, [""], "none")
