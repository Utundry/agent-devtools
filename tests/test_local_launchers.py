"""Portable project launchers stay local and never take over unrelated files."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from agent_devtools.bootstrap import (apply_plan, bootstrap_neutral_workspace, build_plan,
                                      local_launchers, upgrade_runtime)


class LocalLaunchers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Проект with spaces"
        self.root.mkdir()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True).stdout

    def test_plan_install_ignore_and_repair(self):
        self.git("init", "--quiet")
        ignore = self.root / ".gitignore"
        ignore.write_text("custom/\n")
        plan = build_plan(self.root, preset_id="python-stdlib")
        self.assertEqual({"adt": "create", "adt.cmd": "create"}, plan["launchers"])
        self.assertFalse((self.root / "adt").exists())
        self.assertEqual("custom/\n", ignore.read_text())
        apply_plan(self.root, preset_id="python-stdlib")
        self.assertEqual(["adt", "adt.cmd"], self.git("check-ignore", "adt", "adt.cmd", "sub/adt", "sub/adt.cmd").splitlines())
        self.assertIn("custom/", ignore.read_text())
        self.assertEqual("unchanged", local_launchers(self.root, apply=True)["gitignore"])
        self.assertEqual(1, ignore.read_text().splitlines().count("/adt"))
        batch = self.root / "adt.cmd"
        self.assertIn(b'python "devtools\\agent\\agent.py" %*\r\n', batch.read_bytes())
        batch.unlink()
        if os.name == "posix":
            (self.root / "adt").chmod(0o644)
        changes = upgrade_runtime(self.root)["launchers"]
        self.assertEqual("create", changes["adt.cmd"])
        self.assertTrue(batch.is_file())
        if os.name == "posix":
            self.assertEqual("restore-executable", changes["adt"])
            self.assertTrue(os.access(self.root / "adt", os.X_OK))

    def test_custom_file_not_hidden_even_after_update(self):
        custom = self.root / "adt"
        custom.write_text("belongs to the project")
        bootstrap_neutral_workspace(self.root)
        ignore = self.root / ".gitignore"
        self.assertNotIn("/adt", ignore.read_text().splitlines())
        self.assertIn("/adt.cmd", ignore.read_text().splitlines())
        batch = self.root / "adt.cmd"
        batch.write_text("customized")
        self.assertEqual({"adt": "preserved", "adt.cmd": "preserved"}, upgrade_runtime(self.root)["launchers"])
        self.assertNotIn("/adt.cmd", ignore.read_text().splitlines())
        self.assertEqual("customized", batch.read_text())
        self.assertEqual("belongs to the project", custom.read_text())

    @unittest.skipUnless(os.name == "posix", "POSIX symlink and mode")
    def test_preserve_directory_and_dangling_symlink(self):
        (self.root / "adt").mkdir()
        other = self.root.parent / "other"
        (self.root / "adt.cmd").symlink_to(other)
        result = apply_plan(self.root, preset_id="python-stdlib", force=True)
        self.assertEqual({"adt": "preserved", "adt.cmd": "preserved"}, result["performed"]["launchers"])
        self.assertFalse(other.exists())
        self.assertTrue((self.root / "adt.cmd").is_symlink())
        self.assertTrue((self.root / "adt").is_dir())

    def test_run_in_own_project_with_spaces_and_exit_status(self):
        apply_plan(self.root, preset_id="python-stdlib")
        launcher = self.root / ("adt.cmd" if os.name == "nt" else "adt")
        def run(*args):
            return subprocess.run([str(launcher), *args], cwd=self.root.parent, capture_output=True, text=True,
                                  env=dict(os.environ, PYTHONUTF8="1", AGENT_DEVTOOLS_DISABLE_RUNTIME_FRESHNESS="1",
                                           AGENT_DEVTOOLS_HOME=str(self.root.parent / "registry")),
                                  encoding="utf-8", timeout=30)
        goal = "Check multiple words"
        started = run("begin", goal, "--json")
        self.assertEqual(0, started.returncode, started.stderr)
        self.assertEqual(goal, json.loads(started.stdout)["entry"]["task"]["goal"])
        self.assertTrue((self.root / ".agent-work/task.json").exists())
        self.assertFalse((self.root.parent / ".agent-work/task.json").exists())
        self.assertEqual(2, run("expand", "missing").returncode)
