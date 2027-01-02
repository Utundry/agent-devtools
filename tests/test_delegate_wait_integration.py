import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class WaitIntegrationTests(unittest.TestCase):
    def test_failed_background_check_is_not_automatically_retried(self):
        source=Path(__file__).resolve().parents[1]
        spec=importlib.util.spec_from_file_location("cycle_fixture",source/"scripts/compare_communication_cycles.py")
        fixture=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with tempfile.TemporaryDirectory() as temp:
            home=Path(temp)
            root=home/"project"
            fixture.project(root,slow=True)
            env=dict(os.environ,AGENT_DEVTOOLS_HOME=str(home/"user"),PYTHONDONTWRITEBYTECODE="1")
            def cli(*args):
                return subprocess.run([sys.executable,str(source/"agent.py"),*args],cwd=root,env=env,
                                      capture_output=True,text=True,timeout=20)
            self.assertEqual(cli("begin","--goal","Fix quantity").returncode,0)
            self.assertEqual(cli("delegate","check","--background").returncode,0)
            result=cli("complete","unchanged","pending","Check current quantity implementation")
            self.assertEqual(result.returncode,2,result.stdout+result.stderr)
            self.assertIn("AssertionError:",result.stdout+result.stderr)
            reports=list((root/".agent-work/runs").glob("*/report.json"))
            self.assertEqual(len(reports),1)
            self.assertEqual(json.loads(reports[0].read_text())["status"],"fail")
            report=cli("work","report","--json")
            self.assertEqual(json.loads(report.stdout)["status"],"active")
