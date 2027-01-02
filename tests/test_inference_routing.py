import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from agent_devtools import inference, maiden
from agent_devtools.core import embedding_cache as cache, inference_client as client, inference_routing as routing


class RoutingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "sample"
        self.root.mkdir()
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.providers = {n: dict(url=f"https://192.168.1.{i}/v1", zone="lan", apiKeyEnv="PRIVATE_KEY",
                                  embeddingSpace="same", models=dict(embed="e", generate=n))
                          for i, n in enumerate(("a", "b"), 1)}
        self.providers["b"]["reasoning_effort"] = "none"
        self.grants = [dict(provider=n, operation=op, root=str(self.root), automatic=True, data=data)
                       for n in self.providers for op, data in
                       [("embed", "knowledge"), ("embed", "task-query"), ("generate", "knowledge")]]
        self.routes = dict(version=1, routes={op:dict(strategy="failover", providers=["a","b"])
                                              for op in ("embed","generate")})
        self.policy = dict(version=1, inference=dict(allowZones=["lan"], allowData=["knowledge","task-query"],
                                                     retrieval=dict(provider="a", minScore=.6)))
        self.options = dict(version=1, projects={str(self.root):"a"})
        self.save()

    def save(self):
        for file, data in [("inference-routing",self.routes), ("maiden",self.options),
                           ("inference", dict(version=1, providers=self.providers, grants=self.grants))]:
            (self.home / (file+".json")).write_text(json.dumps(data))
        (self.root / "agent-tools.json").write_text(json.dumps(self.policy))

    def call(self, func):
        return routing.execute(self.root, "embed", "a", self.providers["a"], func)

    def test_third_provider_counts_one_success_per_request(self):
        from unittest.mock import Mock
        self.providers["c"] = dict(self.providers["a"], url="https://192.168.1.3/v1")
        self.grants.append(dict(self.grants[0], provider="c"))
        self.routes["routes"]["embed"]["providers"].append("c")
        self.save()
        call = Mock(side_effect=[client.Unavailable("down"), client.Unavailable("down"), "ok"])
        self.assertEqual(self.call(call), "ok")
        rows = routing.describe(self.root)["routes"][:3]
        self.assertEqual([row["failovers"] for row in rows], [0, 0, 1])

    def test_attempt_history_is_bounded_and_redacted(self):
        from agent_devtools.core.inference_history import history
        from unittest.mock import Mock
        call = Mock(side_effect=[client.Unavailable("sensitive"), "secret-output"])
        self.assertEqual(self.call(call), "secret-output")
        rows = history(self.root, 10)
        self.assertEqual([r["provider"] for r in rows], ["b","a"])
        self.assertEqual(rows[0]["switchReason"], "unavailable")
        self.assertEqual(rows[1]["reason"], "unavailable")
        self.assertEqual(rows[0]["model"], "e")
        self.assertIn("elapsedMs", rows[1])
        for value in ("sensitive","secret-output","192.168","PRIVATE_KEY"):
            self.assertNotIn(value, str(rows))
        with patch("agent_devtools.core.inference_history._LIMIT", 2):
            with self.assertRaises(ValueError):
                self.call(Mock(side_effect=ValueError("SSH channel failed")))
        self.assertEqual(len(history(self.root, 10)), 2)
        self.assertEqual(history(self.root, 1)[0]["reason"], "ssh-channel")

    def test_cooldown_recovery_and_redaction(self):
        from unittest.mock import Mock
        fail = client.Unavailable("probe returned HTTP 503")
        func = Mock(side_effect=[fail,1,fail,2,3,4])
        self.assertEqual([self.call(func) for _ in range(3)], [1,2,3])
        self.assertEqual([c.args[0]["models"]["generate"] for c in func.call_args_list], list("ababb"))
        report = routing.describe(self.root)
        self.assertEqual(report["routes"][0]["status"], "cooldown")
        self.assertEqual(report["routes"][1]["failovers"], 3)
        self.assertEqual(report["routes"][-2]["status"], "eligible")
        self.assertNotIn("PRIVATE_KEY", str(report))
        self.assertNotIn("192.168", str(report))
        with patch("time.time",return_value=time.time()+65):
            self.assertEqual(self.call(func),4)
        self.assertEqual(func.call_args.args[0], self.providers["a"])
        self.assertEqual(routing.describe(self.root)["routes"][0]["failures"],0)

    def test_revocation_and_data_class(self):
        def revoke(provider):
            self.grants = [g for g in self.grants if g["provider"] == "a" or g["data"] != "task-query"]
            self.save()
            raise client.Unavailable("down")
        with patch.object(cache, "_vectors", side_effect=lambda provider,*a,**kw: revoke(provider)) as send:
            with self.assertRaises(cache.QueryFailure):
                cache._query(self.providers["a"], "test", root=self.root, name="a")
            send.assert_called_once()
        self.assertEqual(routing.describe(self.root)["routes"][3]["status"], "blocked")

    def test_no_incompatible_fallback(self):
        for key in ("embeddingSpace","models"):
            self.providers["b"][key] = "other" if key=="embeddingSpace" else dict(embed="different",generate="b")
            self.save()
            self.assertEqual(routing.describe(self.root)["routes"][1]["status"],"incompatible")
            self.providers["b"]["embeddingSpace"]="same"
        with patch.object(cache, "_vectors", side_effect=client.Unavailable("down")) as send:
            with self.assertRaises(client.Unavailable):
                self.call(send)
            send.assert_called_once()

    def test_nontransient_errors_and_disabled_routes(self):
        from unittest.mock import Mock
        for error in ("TLS certificate verification failed", "probe returned HTTP 401", "invalid verdict"):
            send = Mock(side_effect=ValueError(error))
            with self.assertRaises(ValueError):
                self.call(send)
            send.assert_called_once()
        self.assertFalse((self.home/"inference-health").exists())
        self.routes["routes"]["embed"]["providers"] = ["a","a"]
        self.save()
        with self.assertRaises(ValueError):
            routing.settings(self.root)
        (self.home/"inference-routing.json").unlink()
        self.assertEqual(self.call(lambda p:p), self.providers["a"])

    def test_registry_and_generation(self):
        self.options = dict(version=1, projects={}, trustedGeneration=dict(
            directories=[str(self.home)], provider="a", url=self.providers["a"]["url"], model="a", useRegistry=True))
        self.grants = [g for g in self.grants if g["provider"]=="b"]
        self.save()
        self.assertEqual(maiden.selection(self.root),"a")
        route = maiden.provider(self.root)
        self.assertTrue(route["reserves"])
        other = maiden.route_for(self.root, "b")
        response = dict(model="b",choices=[dict(message=dict(content=json.dumps(dict(verdict="distinct",reason="different"))))])
        with patch.object(client,"_post",return_value=json.dumps(response).encode()) as send:
            self.assertEqual(maiden.review(other,["a","b"])[0],"distinct")
            self.assertEqual(send.call_args.args[3]["reasoning_effort"],"none")
        self.providers["a"]["url"]="https://192.168.1.3/v1"
        self.save()
        with self.assertRaisesRegex(ValueError,"pin mismatch"):
            maiden.provider(self.root)

    def test_transport_status(self):
        with patch.dict(os.environ, PRIVATE_KEY="synthetic"), patch("http.client.HTTPSConnection") as factory:
            conn = factory.return_value
            conn.sock.getpeername.return_value=("192.168.1.1",443)
            response = conn.getresponse.return_value.__enter__.return_value
            for code in (401,403,400,429,503):
                response.status=code
                with self.assertRaises(ValueError) as raised:
                    client.probe(self.providers["a"],"generate")
                self.assertEqual(isinstance(raised.exception,client.Unavailable), code in (429,503))

    def test_two_servers_end_to_end(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading
        import subprocess
        import sys

        requests = []
        class Server(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.server.name, self.path, body))
                if self.server.name == "a":
                    self.send_error(503)
                    return
                if self.path == "/v1/embeddings":
                    answer = dict(model="e", data=[dict(index=i, embedding=[1, 0])
                                                   for i in range(len(body["input"]))])
                else:
                    excerpts = json.loads(body["messages"][1]["content"])
                    content = json.dumps(dict(verdict="conflict",reason="different limits",
                        problem="Different limits for one scope", action="Check full rules before changing limits",
                        fragmentA=excerpts[0][0]["id"], fragmentB=excerpts[1][0]["id"]))
                    answer = dict(model="b",choices=[dict(message=dict(content=content))])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(answer).encode())

        for name, provider in self.providers.items():
            server = HTTPServer(("127.0.0.1",0), Server)
            server.name = name
            threading.Thread(target=server.serve_forever,args=(.01,),daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            provider.update(zone="local",url=f"http://127.0.0.1:{server.server_port}/v1")
            del provider["apiKeyEnv"]
        self.routes["health"] = dict(failureThreshold=1,cooldownSeconds=60)
        self.policy["inference"]["allowZones"] = ["local"]
        self.policy["knowledgeSources"] = {"markdown":{"include":["rules.md"]}}
        (self.root/"rules.md").write_text("".join(
            f'# Rule {i}\n<!-- knowledge: {json.dumps(dict(id=f"D-{i}", subject=f"rule{i}", kind="decision", status="active"))} -->\n\n'
            f'Synthetic trial apples must always remain frozen for {i+1} days.\n\n' for i in range(2)))
        self.save()
        primary = self.providers["a"]
        result = cache.refresh(self.root, primary, "none", name="a", automatic=True)
        self.assertEqual(result["embedded"],2)
        self.assertEqual(cache._query(primary,"test",root=self.root,name="a"),[1,0])
        self.assertEqual([r[0] for r in requests],["a","b","b"])
        with patch.object(maiden.subprocess,"Popen"):
            maiden.pulse(self.root)
        with maiden.database() as db:
            db.execute("UPDATE control SET cooldown=0")
            for _ in range(2):
                maiden.step(db,self.root,time.time(),0)
        self.assertEqual([r[0] for r in requests],["a","b","b","a","b"])
        self.assertEqual(requests[-1][2]["reasoning_effort"],"none")
        self.assertEqual(requests[-1][2]["model"],"b")
        self.assertNotIn("reasoning_effort",requests[-2][2])
        self.assertEqual(maiden.unread(self.root),1)
        from agent_devtools.core.maiden_findings import current
        advice = current(self.root)[0]["advice"]
        self.assertEqual(advice["format"], "actionable-v1")
        self.assertEqual(len(advice["evidence"]), 2)
        self.assertFalse(advice["verification"]["codeVerified"])
        result = subprocess.run([sys.executable,str(Path(inference.__file__).resolve().parents[1]/"agent.py"),
                                 "inference","routes","--json"], cwd=self.root, capture_output=True,
                                text=True, timeout=10, check=True)
        rows = json.loads(result.stdout)["routes"]
        self.assertEqual(rows[-2]["status"],"cooldown")
        self.assertEqual(rows[-1]["failovers"],1)
        self.assertEqual(len(requests),5)

    def test_split_embedding_routes(self):
        from unittest.mock import Mock
        self.routes["routes"]["embed-query"] = dict(strategy="failover", providers=["b","a"])
        self.routes["routes"]["embed-refresh"] = dict(strategy="failover", providers=["a","b"])
        self.save()
        def query(fn):
            return routing.execute(self.root,"embed","a",self.providers["a"],fn,data="task-query")
        self.assertEqual(query(lambda p:p), self.providers["b"])
        self.assertEqual(self.call(lambda p:p), self.providers["a"])
        self.assertEqual(routing.execute(self.root, "embed", "b", self.providers["b"],
                                         lambda p:p, automatic=False), self.providers["b"])
        trace = []
        fallback = Mock(side_effect=[routing.Starting("warmup"),"fallback"])
        self.assertEqual(routing.execute(self.root,"embed","a",self.providers["a"],fallback,
                                         data="task-query",trace=trace), "fallback")
        self.assertEqual([(r["provider"],r["status"]) for r in trace],[("b","starting"),("a","ok")])
        rows = routing.describe(self.root)["routes"]
        self.assertEqual(rows[2]["route"], "embed-query")
        self.assertTrue(rows[2]["selected"])
        self.assertEqual(rows[2]["failures"],0)
        self.assertEqual(rows[3]["failovers"],1)
        self.assertIn("lastRouteSuccess", rows[3])
        self.assertNotIn("returnedToPrimaryAt", rows[2])
        self.assertEqual(self.call(lambda p:p), self.providers["a"])
        self.assertNotIn("returnedToPrimaryAt", routing.describe(self.root)["routes"][2])
        self.assertEqual(query(lambda p:p), self.providers["b"])
        rows = routing.describe(self.root)["routes"]
        self.assertIn("returnedToPrimaryAt", rows[2])
        self.assertIn("lastRouteSuccess", rows[2])
        self.assertNotIn("lastRouteSuccess", rows[3])
        self.assertNotIn("returnedToPrimaryAt", rows[0])
        self.providers["b"]["embeddingSpace"]="other"
        self.save()
        self.assertEqual(query(lambda p:p), self.providers["a"])
        self.assertEqual(routing.describe(self.root)["routes"][2]["status"],"incompatible")
        self.providers["b"]["embeddingSpace"]="same"
        self.grants[-2]["automatic"]=False
        self.save()
        self.assertEqual(query(lambda p:p), self.providers["a"])

    def test_extensions_do_not_modify_base_or_duplicate_permissions(self):
        ext = self.home/"extensions"
        ext.mkdir()
        original = (self.home/"inference.json").read_bytes()
        untouched = ext/"future.v9.json"
        untouched.write_text("unknown schema")
        local = dict(zone="local",url="http://localhost/v1",embeddingSpace="same",models={"embed":"e"},
                     localRuntime={"modelFile":"tiny.gguf","build":"llama-b1"})
        path = ext/"local-runtime.v1.json"
        path.write_text(json.dumps(dict(version=1,providers={"c":local},
                                        grants=[dict(self.grants[1],provider="c")])))
        (ext/"inference-routing.v2.json").write_text(json.dumps(dict(schemaVersion=2,routes={
            "embed-query":dict(strategy="failover",providers=["c","a"])})))
        self.assertEqual(routing.describe(self.root)["routes"][2]["status"],"blocked")
        self.policy["inference"]["allowZones"].append("local")
        self.save()
        self.assertEqual(routing.describe(self.root)["routes"][2]["status"],"eligible")
        self.assertEqual(routing.settings(self.root)[0]["embed"],["a","b"])
        with self.assertRaisesRegex(ValueError,"no-user-grant"):
            inference._authorized(self.root,"c","embed","knowledge",automatic=True)
        path.write_text(json.dumps(dict(version=1,providers={"a":local},grants=[])))
        with self.assertRaisesRegex(ValueError,"new managed"):
            inference._authorized(self.root,"a","embed","knowledge")
        self.assertEqual(untouched.read_text(),"unknown schema")
        self.assertEqual((self.home/"inference.json").read_bytes(),original)

    def test_managed_local_with_exact_grant_and_legacy_lan_anchor(self):
        ext = self.home/"extensions"
        ext.mkdir()
        self.policy.pop("inference")
        anchor = self.providers["a"]
        del anchor["embeddingSpace"]
        self.save()
        rule = dict(provider="a", zone="lan", url=anchor["url"], automatic=True,
                    directories=[str(self.home)], prefix="none", minScore=.6, allowData=["knowledge","task-query"])
        (self.home/"trusted-providers.json").write_text(json.dumps(dict(version=1,rules=[rule])))
        local = dict(zone="local",url="http://localhost/v1",embeddingSpace="same",models={"embed":"e"},
                     localRuntime={"modelFile":"tiny.gguf","build":"llama-b1"})
        grant = dict(self.grants[1],provider="c")
        path = ext/"local-runtime.v1.json"
        path.write_text(json.dumps(dict(version=1,providers={"c":local}, grants=[grant])))
        (ext/"inference-routing.v2.json").write_text(json.dumps(dict(schemaVersion=2,routes={
            "embed-query":dict(strategy="failover",providers=["c","a"])})))
        def query():
            return routing.execute(self.root,"embed","a",anchor,lambda p:p["zone"],data="task-query")
        self.assertEqual(query(),"lan")
        for url, expected in [("https://other/v1","lan"), (anchor["url"],"local")]:
            pin = dict(url=url,model="e",embeddingSpace="same")
            (ext/"embedding-spaces.v1.json").write_text(json.dumps(dict(version=1,providers={"a":pin})))
            self.assertEqual(query(),expected)
        self.assertNotIn("embeddingSpace", inference._authorized(self.root,"a","embed","task-query",automatic=True))
        with self.assertRaises(ValueError):
            inference._authorized(self.root,"c","embed","knowledge",automatic=True)
        grant["automatic"] = False
        path.write_text(json.dumps(dict(version=1,providers={"c":local}, grants=[grant])))
        self.assertEqual(query(),"lan")
