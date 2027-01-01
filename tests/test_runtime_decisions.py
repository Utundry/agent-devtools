import concurrent.futures
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_devtools.core import runtime_decisions as r, user_runtime as u


@unittest.skipUnless(os.name=="posix", "POSIX dispatcher")
class DecisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base/"user"
        self.root = base/"app"
        self.root.mkdir()
        (self.root/"devtools/agent").mkdir(parents=True)
        (self.root/"devtools/agent/agent.py").touch()
        (self.root/"agent-tools.json").write_text(json.dumps(dict(version=1,runtimeUpdate=dict(mode="notify"))))
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(self.home), AGENT_DEVTOOLS_DISABLE_RUNTIME_FRESHNESS="0")
        env.start()
        self.addCleanup(env.stop)
        self.current = "0.39.0-" + "0"*64
        self.build = self.home/"installations"/self.current
        (self.build/"agent_devtools").mkdir(parents=True)
        (self.build/"agent_devtools/cli.py").touch()
        (self.build/"agent.py").touch()
        self.registry = self.home/"runtime-v1.json"
        self.set_roots({})
        (self.root/"adt").write_bytes(u._scripts()[0])

    def set_roots(self, roots):
        self.registry.write_text(json.dumps(dict(version=1, current=self.current, previous=None, roots=roots)))

    def test_explicit_combined_prompt_once_and_decline(self):
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            questions = list(pool.map(lambda _:r.decision(self.root,"0.39.1"), range(6)))
        question, = filter(None,questions)
        self.assertEqual(question["actions"],["update-global","attach-project"])
        self.assertTrue(question["required"])
        self.assertFalse(question["blocking"])
        self.assertIn("ASK USER NOW",question["instruction"])
        r.respond(self.root,question["id"],"declined")
        self.assertIsNone(r.decision(self.root,"0.39.1"))
        self.assertTrue(r.decision(self.root,"0.39.2"))
        self.assertEqual((self.root/"adt").read_bytes(),u._scripts()[0])
        self.assertFalse(json.loads(self.registry.read_text())["roots"])

    def test_defer_and_mute_project(self):
        question = r.decision(self.root)
        r.respond(self.root,question["id"],"later")
        self.assertIsNone(r.decision(self.root))
        with patch.object(r.time,"time",return_value=r.time.time()+86401):
            again = r.decision(self.root)
        with self.assertRaises(ValueError):
            r.respond(self.root,question["id"],"never")
        r.respond(self.root,again["id"],"never")
        self.assertIsNone(r.decision(self.root,"0.40.0"))
        other = self.root.parent/"other"
        other.mkdir()
        self.set_roots({str(other):None})
        self.assertIsNotNone(r.decision(other,"0.40.0"))

    def test_no_downgrade_and_custom_scripts_preserved(self):
        self.set_roots({str(self.root):None})
        self.assertEqual(r.decision(self.root,"0.38.0")["actions"],["align-launcher"])
        (self.root/"adt").write_text("custom")
        self.assertIsNone(r.decision(self.root,"0.38.0"))
        self.assertEqual((self.root/"adt").read_text(),"custom")

    def test_global_once_across_projects_and_pin_unchanged(self):
        other = self.root.parent/"other"
        other.mkdir()
        self.set_roots({str(self.root):self.current,str(other):None})
        q = r.decision(self.root,"0.39.1")
        self.assertEqual(q["actions"],["update-global","align-launcher"])
        self.assertEqual((q["following"], q["attached"]), (1,2))
        self.assertIsNone(r.decision(other,"0.39.1"))
        before = self.registry.read_bytes()
        with patch.object(u,"_verify"):
            u.plan(self.root,"align",apply=True)
        self.assertEqual(before,self.registry.read_bytes())
        self.assertEqual(u.wrapper_mode(self.root),"global")

    def test_shared_runtime_only_checks_and_caches(self):
        with patch.object(r.self_update,"self_update",return_value=dict(targetVersion="0.39.1")) as remote:
            for _ in range(2):
                self.assertEqual(r.shared_freshness(self.root)["targetVersion"],"0.39.1")
            remote.assert_called_once_with(self.root, check_only=True, timeout=2)
            (self.root/"agent-tools.json").write_text('{"version":1,"runtimeUpdate":{"mode":"off"}}')
            self.assertFalse(r.shared_freshness(self.root))
            self.assertEqual(remote.call_count,1)
