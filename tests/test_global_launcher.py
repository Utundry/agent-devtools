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
