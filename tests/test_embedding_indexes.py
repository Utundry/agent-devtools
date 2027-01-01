import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_devtools import inference
from agent_devtools.core import embedding_cache as cache, embedding_indexes as ix, inference_client as client
from agent_devtools.work.knowledge_inventory import project_records


class IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = self.home = Path(tmp.name).resolve()
        self.root = home / "repo"
        self.root.mkdir()
        (home / "extensions").mkdir()
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        self.rules = self.root / "rules.md"
        self.rules.write_text("".join(
            f'# Rule {i}\n<!-- knowledge: {json.dumps(dict(id=f"D-{i}",subject=f"rule{i}",kind="decision",status="active"))} -->\n\nLamp {i}.\n\n'
            for i in range(7)))
        self.providers = {n: dict(zone="local", url="http://127.0.0.1:1234/v1", models=dict(embed=n)) for n in ("a","b")}
        self.grants = [dict(provider=n, operation="embed", root=str(self.root), data=t, automatic=True)
                       for n in self.providers for t in ("knowledge","task-query")]
        self.config = dict(version=1, knowledgeSources=dict(markdown=dict(include=["rules.md"])),
            inference=dict(allowZones=["local"],allowData=["knowledge","task-query","synthetic"],
                           retrieval=dict(provider="a",prefix="none",minScore=.5)))
        self.spec = dict(profiles={n:dict(provider=n, revision="v1", prefix="none", minScore=.6)
                                   for n in self.providers}, fallback="b")
        self.save()
        self.vectors = {"a":[1.,0.], "b":[0.,1.]}
        mock = patch.object(ix, "_vectors", side_effect=self.embed)
        self.build_calls = mock.start()
        self.addCleanup(mock.stop)

    def save(self):
        (self.home/"inference.json").write_text(json.dumps(dict(version=1, providers=self.providers, grants=self.grants)))
        (self.root/"agent-tools.json").write_text(json.dumps(self.config))
        (self.home/"extensions/embedding-indexes.v1.json").write_text(json.dumps(
            dict(version=1, projects={str(self.root): self.spec})))

    def embed(self, provider, batch, **kwargs):
        return [self.vectors[provider["models"]["embed"]] for _ in batch]

    def entry(self):
        return cache.entry_matches(self.root,project_records(self.root),"query")

    def test_build_activation_rollback_and_legacy_isolation(self):
        legacy = self.root/".agent-cache/embeddings.sqlite3"
        legacy.parent.mkdir()
        legacy.write_bytes(b"untouched")
        self.assertEqual(7, ix.build(self.root, "a")["embedded"])
        self.assertEqual(0, ix.build(self.root, "a")["embedded"])
        ix.switch(self.root,"a")
        self.assertFalse(ix.selection(self.root))
        ix.switch(self.root,"a",apply=True)
        self.vectors["b"] = [0.,1.,0.]
        ix.build(self.root,"b")
        with patch.object(cache,"_vectors",side_effect=self.embed):
            self.assertEqual("a",self.entry()[1]["profile"])
            ix.switch(self.root,"b",apply=True)
            self.assertEqual("b",self.entry()[1]["profile"])
            ix.switch(self.root,None,rollback=True,apply=True)
            self.assertEqual("a",self.entry()[1]["profile"])
        self.assertEqual(legacy.read_bytes(),b"untouched")
        self.assertNotEqual(ix.resolve(self.root,"a")[2],ix.resolve(self.root,"b")[2])

    def test_same_size_spaces_requery_and_revocation(self):
        for name in self.providers:
            ix.build(self.root,name)
        ix.switch(self.root,"a",apply=True)
        with patch.object(cache,"_vectors",side_effect=[client.Unavailable("offline"), [[0,1]]]) as ask:
            scores, facts = self.entry()
            self.assertEqual(7,len(scores))
            self.assertEqual("b", facts["profile"])
            self.assertEqual(["a","b"],[c.args[0]["models"]["embed"] for c in ask.call_args_list])
        self.grants.pop(1)
        self.save()
        with patch.object(cache,"_vectors") as ask:
            self.assertFalse(self.entry()[0])
            ask.assert_not_called()

    def test_failed_migration_resumes_and_preserves_readers(self):
        ix.build(self.root,"a")
        ix.switch(self.root,"a",apply=True)
        original = self.rules.read_text()
        self.rules.write_text(original.replace("Lamp","Sun"))
        self.build_calls.side_effect = [[[1,0]]*5, ValueError("unavailable")]
        with self.assertRaises(ValueError):
            ix.build(self.root,"a")
        self.assertFalse(self.entry()[0])
        self.rules.write_text(original)
        with patch.object(cache,"_vectors",side_effect=self.embed):
            self.assertEqual(7,len(self.entry()[0]))
        self.rules.write_text(original.replace("Lamp","Sun"))
        self.build_calls.side_effect = self.embed
        self.assertEqual(2,ix.build(self.root,"a")["embedded"])

    def test_drift_and_lock(self):
        def changed(provider,batch):
            self.rules.write_text(self.rules.read_text().replace("Lamp","new"))
            return self.embed(provider,batch)
        self.build_calls.side_effect = changed
        with self.assertRaisesRegex(ValueError,"knowledge changed"):
            ix.build(self.root,"a")
        with self.assertRaises(ValueError):
            ix.switch(self.root,"a",apply=True)
        with ix._lock(ix.resolve(self.root,"a")[2]), self.assertRaises(OSError):
            ix.build(self.root,"a")

    def test_local_only_never_uses_network_reserve(self):
        self.spec["localOnly"]=True
        self.spec["profiles"]["b"]["background"]=True
        self.save()
        with patch.object(ix.inference_routing,"execute",side_effect=AssertionError), patch.object(
                cache, "_vectors",side_effect=self.embed):
            ix.build(self.root,"b",worker=True)
            ix.switch(self.root,"b",apply=True)
            self.assertEqual(7,len(self.entry()[0]))
        self.spec["profiles"]["b"]["revision"]="v2"
        self.save()
        with patch.object(ix, "launch") as start:
            ix.schedule(self.root)
            start.assert_called_once_with(self.root,"b",maintenance=True)
        self.grants.clear()
        self.save()
        with patch.object(ix, "launch") as start:
            ix.schedule(self.root)
            start.assert_not_called()

    def test_directory_ssh_requires_explicit_pins(self):
        from agent_devtools import maiden
        url = "ssh://192.168.10.2:22/v1"
        profile = dict(zone="lan", url=url, models=dict(embed="small", generate="chat"),
                       ssh=dict(user="adt", identity="id", knownHosts="hosts", apiPort=1234))
        (self.home/"extensions/inference-ssh.v1.json").write_text(json.dumps(
            dict(version=1, providers=dict(remote=profile), grants=[])))
        rule = dict(directories=[str(self.home)], provider="remote", url=url)
        trust = self.home/"trusted-providers.json"
        def write_rules():
            trust.write_text(json.dumps(dict(version=1, rules=[dict(rule, zone="lan", automatic=True,
                prefix="none", minScore=.5, allowData=["knowledge", "task-query"])])))
            (self.home/"maiden.json").write_text(json.dumps(dict(version=1, projects={},
                trustedGeneration=dict(rule, model="chat", useRegistry=True))))
        write_rules()
        with self.assertRaisesRegex(ValueError, "project-zone-denied"):
            maiden.route_for(self.root, "remote")
        del self.config["inference"]
        self.save()
        self.assertEqual(profile, maiden.route_for(self.root, "remote"))
        self.assertEqual(profile, inference._authorized(self.root, "remote", "embed", "knowledge", automatic=True))
        rule["url"] = "http://192.168.10.2:1234/v1"
        write_rules()
        with self.assertRaisesRegex(ValueError, "pin mismatch"):
            maiden.route_for(self.root, "remote")
        with self.assertRaisesRegex(ValueError, "no-user-grant"):
            inference._authorized(self.root, "remote", "embed", "knowledge", automatic=True)

    def test_ssh_permission_boundary(self):
        profile = dict(zone="lan",url="ssh://192.168.10.2:22/v1",models=dict(embed="small"),
                       ssh=dict(user="adt",identity="id",knownHosts="hosts",apiPort=1234))
        path = self.home/"extensions/inference-ssh.v1.json"
        grant = dict(provider="remote",root=str(self.root),operation="embed",data="synthetic")
        path.write_text(json.dumps(dict(version=1,providers=dict(remote=profile),grants=[grant])))
        with self.assertRaisesRegex(ValueError,"project-zone-denied"):
            inference._authorized(self.root,"remote","embed")
        self.config["inference"]["allowZones"].append("lan")
        self.save()
        self.assertEqual(profile,inference._authorized(self.root,"remote","embed"))
        with self.assertRaisesRegex(ValueError,"no-user-grant"):
            inference._authorized(self.root,"remote","embed","knowledge",automatic=True)
        for override in [dict(zone="local"),dict(autoTrustLan=True),dict(url="ssh://127.0.0.1:22/v1"),
                         dict(ssh=dict(profile["ssh"],user="-R")),dict(ssh=dict(profile["ssh"],identity="../secret"))]:
            with self.assertRaises(ValueError):
                inference._provider(dict(profile,**override),ssh=True)

    @unittest.skipUnless(sys.platform.startswith("linux"),"Linux client")
    def test_ssh_stdio_deadline_and_host_checks(self):
        from agent_devtools.core import inference_ssh
        profile = dict(zone="lan",url="ssh://192.168.10.2:22/v1",models=dict(embed="small"),
                       ssh=dict(user="adt",identity="id",knownHosts="hosts",apiPort=1234))
        folder = self.home/"secrets"
        folder.mkdir(mode=0o700)
        for name in ("id","hosts"):
            (folder/name).touch(mode=0o600)
        real = subprocess.Popen
        def launch(argv,**options):
            self.assertIn("-oStrictHostKeyChecking=yes",argv)
            self.assertEqual(argv[-2:],["127.0.0.1:1234","192.168.10.2"])
            self.assertNotIn("sensitive",str(argv))
            return real([sys.executable,"-c",code],**options)
        with patch.object(inference_ssh.subprocess,"Popen",side_effect=launch):
            code = "import os; os.read(0,8192); os.write(1,b'HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\n{}')"
            self.assertEqual(b"{}", client._request(profile,"small","/embeddings",dict(input="sensitive"),timeout=2))
            code = "import time; time.sleep(10)"
            with self.assertRaises(ValueError):
                client._request(profile,"small","/embeddings",{},timeout=.1)

    def test_ssh_transport_failover_and_security_stop(self):
        from agent_devtools.core import inference_ssh, inference_routing as routing
        from unittest.mock import Mock
        profile = dict(zone="lan", url="ssh://192.168.10.2:22/v1", models=dict(embed="small"),
                       ssh=dict(user="adt", identity="id", knownHosts="hosts", apiPort=1234))
        folder = self.home/"secrets"
        folder.mkdir(mode=0o700)
        for name in ("id", "hosts"):
            (folder/name).touch(mode=0o600)
        fallback = dict(zone="local", url="http://127.0.0.1:1234/v1", models=dict(embed="small"))
        real = subprocess.Popen
        messages = [
            ("", True),
            ("ssh: connect to host 192.168.10.2 port 22: No route to host", True),
            ("ssh: connect to host 192.168.10.2 port 22: Connection refused", True),
            ("channel 0: open failed: connect failed: Connection refused", True),
            ("Host key verification failed.", False),
            ("adt@192.168.10.2: Permission denied (publickey).", False),
            ("channel 0: open failed: administratively prohibited: open failed", False),
            ("unrecognized SSH failure", False)]
        for message, retry in messages:
            with self.subTest(message=message):
                backup = Mock(return_value=b"backup")
                def launch(argv, **kwargs):
                    return real([sys.executable, "-c",
                                 ("import sys; sys.stderr.write("+repr(message+"\n")+"); sys.exit(255)"
                                  if message else "import time; time.sleep(10)")], **kwargs)
                def call(provider):
                    if provider is fallback:
                        return backup()
                    return client._request(profile, "small", "/embeddings", {}, timeout=1)
                with patch.object(inference_ssh.subprocess, "Popen", side_effect=launch), \
                     patch.object(routing, "settings", return_value=({"embed":["a","b"]}, 2, 10)), \
                     patch.object(routing, "_resolve", side_effect=lambda r,o,n,d,a: profile if n=="a" else fallback), \
                     patch.object(routing, "_compatible", return_value=True), \
                     patch.object(routing, "_health", return_value=(None, {"until":0})), \
                     patch.object(routing, "_record"):
                    if retry:
                        self.assertEqual(b"backup", routing.execute(self.root, "embed", "a", profile, call))
                        backup.assert_called_once()
                    else:
                        with self.assertRaises(ValueError):
                            routing.execute(self.root, "embed", "a", profile, call)
                        backup.assert_not_called()

    def test_cli_build_evaluate_activate_begin(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread
        import time

        seen = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.extend(body["input"])
                rows = [dict(index=i, embedding=[0,1] if "Lamp 6" in t else [1,0])
                        for i,t in enumerate(body["input"])]
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(model=body["model"],data=rows)).encode())

        server = HTTPServer(("127.0.0.1",0), Handler)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, kwargs=dict(poll_interval=.02),daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.providers["b"]["url"]=f"http://127.0.0.1:{server.server_port}/v1"
        self.spec["profiles"]["b"]["background"]=True
        self.config["runtimeUpdate"]=dict(mode="off")
        self.save()

        def run(*args):
            script = Path(inference.__file__).resolve().parents[1]/"agent.py"
            return json.loads(subprocess.check_output([sys.executable,str(script),*args,"--json"],
                                                       cwd=self.root,timeout=12))
        def index(*args):
            return run("inference","index",*args)

        self.assertEqual("started",index("build","b","--background")["status"])
        for _ in range(25):
            if index("status")["profiles"]["b"]["ready"]:
                break
            time.sleep(.05)
        self.assertTrue(index("status")["profiles"]["b"]["ready"])
        self.assertEqual(7,len(seen))
        cases = self.home/"cases.json"
        cases.write_text(json.dumps([dict(query="Lamp 6",expected="D-6")]))
        self.assertEqual("plan",index("evaluate","b","--cases",str(cases))["status"])
        with self.assertRaises(ValueError):
            ix.evaluate(self.root,"b",cases,apply=True)
        self.assertEqual(7,len(seen))
        self.config["inference"]["allowData"].append("comparison-query")
        self.grants.append(dict(provider="b",operation="embed",root=str(self.root),data="comparison-query"))
        self.save()
        score = index("evaluate","b","--cases",str(cases),"--apply")
        self.assertEqual((1,1),(score["recallAt5"],score["mrr"]))
        self.assertNotIn("Lamp 6", str(score))
        self.assertEqual("applied", index("activate","b","--apply")["status"])
        context = run("begin","Lamp 6")["contextProjection"]
        self.assertEqual("b", context["retrievalDiagnostics"]["embeddings"]["profile"])
        self.assertEqual("legacy",index("rollback","--apply")["profile"])

    def test_malformed_ssh_does_not_disable_other_providers(self):
        (self.home/"extensions/inference-ssh.v1.json").write_text("{")
        self.assertEqual(self.providers["a"],inference._authorized(self.root,"a","embed","knowledge"))
        with self.assertRaisesRegex(ValueError,"unknown provider"):
            inference._authorized(self.root,"remote","embed","knowledge")

    def test_background_grant_revoked_after_first_batch(self):
        self.spec["profiles"]["a"]["background"]=True
        self.save()
        def revoke(provider,batch):
            self.grants.clear()
            self.save()
            return self.embed(provider,batch)
        self.build_calls.side_effect=revoke
        with self.assertRaisesRegex(ValueError,"no-user-grant"):
            ix.build(self.root,"a",worker=True)
        self.build_calls.assert_called_once()
        self.assertFalse(list(self.root.rglob("ready.sqlite3")))

    def test_maiden_window_and_pause_between_batches(self):
        from agent_devtools import maiden
        self.spec["profiles"]["a"]["background"] = True
        self.save()
        with patch.object(maiden, "selection", return_value="enabled"), patch.object(ix, "launch") as launch:
            with maiden.database() as db, maiden.lease():
                maiden.pulse(self.root, completed=True)
                launch.assert_called_once_with(self.root, "a", maintenance=True)
                def pause(provider, batch):
                    db.execute("UPDATE control SET paused=1")
                    return self.embed(provider, batch)
                self.build_calls.side_effect = pause
                with self.assertRaisesRegex(ValueError, "window closed"):
                    ix.build(self.root, "a", worker=True, maintenance=True)
                self.assertEqual(1, self.build_calls.call_count)
                maiden.pulse(self.root, completed=True)
                self.assertEqual(1, launch.call_count)

    def test_direct_trace_reports_vulkan_without_network_route(self):
        provider = dict(self.providers["a"], localRuntime={"backend": "vulkan"})
        trace = []
        with patch.object(cache, "_vectors", side_effect=self.embed), patch.object(
                ix.inference_routing, "execute", side_effect=AssertionError):
            cache._query(provider, "sample", root=self.root, name="a", direct=True, trace=trace)
        self.assertEqual([dict(provider="a", backend="vulkan", status="ok")], trace)

    def test_local_only_without_activation_cannot_start_legacy_network(self):
        self.spec["localOnly"] = True
        self.save()
        with patch.object(cache, "launch") as start, patch.object(cache, "_query") as query:
            self.assertEqual("no-ready-profile", self.entry()[1]["reason"])
            start.assert_not_called()
            query.assert_not_called()

    def test_changed_revision_cannot_reuse_selection(self):
        ix.build(self.root, "a")
        ix.switch(self.root, "a", apply=True)
        self.spec["profiles"]["a"]["revision"] = "v2"
        self.save()
        with patch.object(cache, "_query") as query:
            self.assertEqual("profile-changed", self.entry()[1]["reason"])
            query.assert_not_called()
        with self.assertRaisesRegex(ValueError,"not current"):
            ix.switch(self.root, "a", apply=True)
