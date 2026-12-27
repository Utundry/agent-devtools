import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools import projects

REF = "project:gipric.v2:knowledge:D-GATE"


class PortableProjects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(base / "registry"))
        env.start()
        self.addCleanup(env.stop)
        self.pro = base / "pro"
        self.v2 = base / "factory" / "v2"
        for root, name in [(self.pro, "gipric.pro"), (self.v2, "gipric.v2")]:
            root.mkdir(parents=True)
            data = {"version": 1, "projectId": name, "knowledgeSources": {"markdown": {"include": ["gate.md"]}}}
            marker = {"id": "D-GATE", "kind": "constraint", "subject": "order.gate", "status": "active"}
            if root == self.pro:
                data["relatedProjects"] = [{"id": "gipric.v2", "relation": "production-integration"}]
                marker["references"] = [REF]
            (root / "agent-tools.json").write_text(json.dumps(data))
            (root / "gate.md").write_text(f'# Order gate\n<!-- knowledge: {json.dumps(marker)} -->\n\nCheck code in {name}.\n')

    def cli(self, root, *args):
        result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "agent.py"), *args],
                                text=True, capture_output=True, cwd=root)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout[:300])
        return json.loads(result.stdout)

    def test_begin_and_expand(self):
        self.cli(self.v2, "begin", "--goal", "order gate", "--json")
        result = self.cli(self.pro, "begin", "--goal", "order gate", "--json")
        self.assertEqual(result["projects"]["related"]["gipric.v2"]["status"], "available")
        self.assertIn(REF, json.dumps(result))
        out = self.cli(self.pro, "context", "expand", REF, "--json")
        self.assertIn("gipric.v2", out["record"]["statement"])
        self.assertEqual(projects.expand(self.pro, out["reference"], None)["record"], out["record"])
        with self.assertRaisesRegex(ValueError, "revision"):
            projects.expand(self.pro, REF + "@" + "0"*64, None)

    def test_move_multiple_and_production(self):
        key = projects.register(self.v2, "gipric.v2", "production")
        projects.on_begin(self.v2, "gipric.v2", {})
        with self.assertRaisesRegex(ValueError, "explicit-only"):
            projects.expand(self.pro, REF, None)
        second = self.v2.parent / "another"
        shutil.copytree(self.v2, second)
        projects.register(second, "gipric.v2")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            projects.expand(self.pro, REF, None)
        self.assertEqual(projects.expand(self.pro, REF, key)["origin"]["role"], "production")
        self.v2.rename(self.v2.parent / "moved")
        self.assertEqual(projects.expand(self.pro, REF, None)["origin"]["path"], str(second))

    def test_snapshot_and_unavailable(self):
        with self.assertRaisesRegex(ValueError, "unavailable"):
            projects.expand(self.pro, REF, None)
        projects.save_snapshot(self.v2, "gipric.v2", {"commit": "abc"})
        out = projects.expand(self.pro, REF, None)
        self.assertTrue(out["origin"]["warning"])
        self.assertEqual(out["origin"]["commit"], "abc")
        with self.assertRaisesRegex(ValueError, "undeclared"):
            projects.expand(self.v2, REF, None)
        with self.assertRaises(ValueError):
            projects.fetch("gipric.v2", "file:///local", None)

    def test_bad_registry_preserved(self):
        projects.home().mkdir()
        path = projects.home() / "projects.json"
        path.write_text("invalid")
        self.assertIn("warning", projects.on_begin(self.pro, "gipric.pro", {}))
        self.assertEqual(path.read_text(), "invalid")

    def test_explicit_git_import(self):
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c",
                     "user.email=test@example.org", "commit", "-qm", "example"]):
            subprocess.run(["git", *args], cwd=self.v2, check=True)
        run = subprocess.check_output

        def local_clone(cmd, **kwargs):
            if "clone" in cmd:
                self.assertEqual(cmd[-2], "https://example.org/project.git")
                cmd = ["git", "clone", "--bare", str(self.v2), cmd[-1]]
            return run(cmd, **kwargs)

        with patch.object(subprocess, "check_output", local_clone):
            projects.fetch("gipric.v2", "https://example.org/project.git", None)
        self.assertEqual(projects.expand(self.pro, REF, None)["origin"]["via"], "git")
