import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "posix", "POSIX user launcher")
class GlobalLauncher(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.env = dict(os.environ, HOME=str(home), AGENT_DEVTOOLS_HOME=str(home / "user"))
        self.adt = home / ".local/bin/adt"
        self.root = home / "my project"
        self.child = self.root / "sub dir"
        self.child.mkdir(parents=True)
        (self.root / "agent-tools.json").write_text('{"version":1}')
        runtime = self.root / "devtools/agent"
        runtime.mkdir(parents=True)
        source = Path(__file__).resolve().parents[1]
        shutil.copytree(source / "agent_devtools", runtime / "agent_devtools",
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.script = runtime / "agent.py"
        shutil.copyfile(source / "agent.py", self.script)

    def cli(self, *args, status=0, cwd=None):
        p = subprocess.run(args, cwd=cwd or self.child, env=self.env, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, status, p.stderr)
        return p.stdout, p.stderr

    def install(self, status=0):
        self.cli(sys.executable, self.script, "launchers", "--global", "--apply", status=status)

    def test_explicit_checkout_and_nested_boundaries(self):
        self.cli(sys.executable, self.script, "launchers", "--global")
        self.assertFalse(self.adt.exists())
        self.install()
        self.install()
        for argv, status in [(("--version",), 0), (("symbols", "missing file.js"), 2)]:
            direct = self.cli(sys.executable, self.script, *argv, cwd=self.root, status=status)
            self.assertEqual(direct, self.cli(self.adt, *argv, status=status))
        (self.child / ".git").mkdir()
        self.assertIn(b"untrusted", self.cli(self.adt, "--version", status=2)[1])
        self.script.rename(self.script.with_suffix(".old"))
        self.assertIn(b"missing", self.cli(self.adt, "--version", status=2, cwd=self.root)[1])

    def test_preserve_other_launcher(self):
        self.adt.parent.mkdir(parents=True)
        self.adt.write_text("foreign")
        self.install(status=2)
        self.assertEqual(self.adt.read_text(), "foreign")

    def test_user_install_pin_rollback_detach(self):
        import json
        def runtime(*args):
            out, _ = self.cli(sys.executable, self.script, "runtime", *args, "--json")
            return json.loads(out)
        wrapper = self.root / "adt"
        local = b'#!/bin/sh\nCDPATH= cd -P -- "$(dirname "$0")" || exit 1\nexec python3 "devtools/agent/agent.py" "$@"\n'
        wrapper.write_bytes(local)
        plan = runtime("install")
        self.assertFalse(self.adt.exists())
        self.assertFalse(plan["applied"])
        initial = runtime("install","--apply")
        self.assertEqual(plan["current"], initial["current"])
        self.assertEqual(initial["attached"],0)
        self.cli(self.adt, "--version",status=2)
        (self.root/"agent_devtools.py").write_text("raise RuntimeError('project import')")
        self.cli(self.adt,"runtime","attach")
        self.assertEqual(wrapper.read_bytes(), local)
        self.cli(self.adt,"--version",status=2)
        self.assertIn(b"whether to remove", self.cli(self.adt,"runtime","attach","--pin","--apply")[0])
        self.assertFalse(runtime("attach","--pin","--apply")["offerLocalRemoval"])
        self.assertTrue(self.script.is_file())
        before = self.cli(self.adt, "--version")[0]
        self.assertEqual(json.loads(self.cli(self.adt,"runtime","status","--json")[0])["mode"],"pinned")
        init = self.script.parent/"agent_devtools/__init__.py"
        init.write_text('__version__ = "91.23.1"\n')
        second = runtime("install","--apply")
        self.assertEqual(second["previous"],initial["current"])
        self.assertEqual(self.cli(self.adt, "--version")[0],before)
        runtime("attach","--apply")
        self.assertEqual(self.cli(self.adt, "--version")[0].strip(), b"91.23.1")
        runtime("rollback","--apply")
        self.assertEqual(self.cli(self.adt, "--version")[0],before)
        self.assertEqual(self.cli(sys.executable,self.script,"--version")[0].strip(),b"91.23.1")
        self.script.rename(self.script.with_suffix(".old"))
        self.assertEqual(self.cli(self.adt, "--version")[0],before)
        self.assertEqual(self.cli(wrapper, "--version")[0], before)
        self.script.with_suffix(".old").rename(self.script)
        runtime("detach","--apply")
        self.assertEqual(wrapper.read_bytes(), local)
        self.cli(self.adt, "--version",status=2)
        self.assertTrue(self.script.is_file())

    def test_begin_global_update_and_alignment_from_cached_release(self):
        import json, time
        self.cli(sys.executable,self.script,"runtime","install","--apply")
        user = Path(self.env["AGENT_DEVTOOLS_HOME"])
        registry = user/"runtime-v1.json"
        state = json.loads(registry.read_text())
        state["roots"][str(self.root)] = None
        registry.write_text(json.dumps(state))
        (self.root/"agent-tools.json").write_text('{"version":1,"runtimeUpdate":{"mode":"notify"}}')
        (user/"runtime-release-v1.json").write_text(json.dumps(dict(checked=time.time(),targetVersion="99.0.0")))
        local = self.root/"adt"
        local.write_bytes(b'#!/bin/sh\nCDPATH= cd -P -- "$(dirname "$0")" || exit 1\nexec python3 "devtools/agent/agent.py" "$@"\n')
        output = json.loads(self.cli(self.adt,"begin","--goal","Test upgrade","--json")[0])
        decision = output["userDecision"]
        self.assertEqual(decision["actions"],["update-global","align-launcher"])
        self.assertIn(b"No runtime changes",self.cli(self.adt,"runtime","answer","--id",decision["id"],
                                                    "--response","declined")[0])
        self.assertNotIn(b"ASK USER NOW",self.cli(self.adt,"begin")[0])
        self.assertIn(b"devtools/agent/agent.py",local.read_bytes())
        self.assertEqual(json.loads(registry.read_text()),state)

    def test_existing_global_project_gets_one_cleanup_offer_at_begin(self):
        import json
        self.cli(sys.executable,self.script,"runtime","install","--apply")
        user = Path(self.env["AGENT_DEVTOOLS_HOME"])
        registry = user/"runtime-v1.json"
        state = json.loads(registry.read_text())
        state["roots"][str(self.root)] = None  # pre-offer installation
        registry.write_text(json.dumps(state))
        out = self.cli(self.adt,"begin","--goal","Review project")[0]
        self.assertIn(b"whether to remove",out)
        self.assertNotIn(b"whether to remove",self.cli(self.adt,"begin")[0])
        self.assertTrue(self.script.exists())

    def test_offer_once_only_after_configuration(self):
        import json
        from unittest.mock import patch
        from agent_devtools.core.user_runtime import offer
        user = Path(self.env["AGENT_DEVTOOLS_HOME"])
        user.mkdir()
        with patch.dict(os.environ,self.env):
            self.assertIsNone(offer(self.root,{}))
            path = user/"inference.json"
            path.write_text('{"version":1,"providers":{},"grants":[]}')
            self.assertIsNone(offer(self.root,{}))
            path.write_text(json.dumps({"providers":{"one":{"private":"not-for-output"}}}))
            self.assertIn("runtime install",offer(self.root,{}))
            self.assertIsNone(offer(self.root,{}))
            self.assertIsNone(offer(self.root.parent/"other",{}))
            self.assertFalse(self.adt.exists())
            self.assertFalse((user/"runtime-v1.json").exists())
