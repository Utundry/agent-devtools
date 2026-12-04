"""Full-runtime CLI integration (no mocks of parser, retrieval or policy)."""
from __future__ import annotations

import argparse
import io
import json
import os
import shlex
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from scripts.qualify_context_runtime import init_workspace, knowledge_record
from agent_devtools.context.cli import configure_parser, main
from agent_devtools.work.context_residency import retain_knowledge
from agent_devtools.work.state import start_task, align_task, load_task_state


class ProspectiveContextCliTests(unittest.TestCase):
    def test_sanitize_prospective_targets_and_revocation(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""}):
            root = Path(td) / "workspace"
            init_workspace(root)
            start_task(root, goal="Typography layout", scope=["docs"])
            align_task(root, no_material_gaps=True)
            ref = knowledge_record(root, "packaging", "release", "Preserve packaging signature.")
            retain_knowledge(root, [ref], reason="Reviewed packaging scope")
            parser = argparse.ArgumentParser()
            configure_parser(parser)

            def run(args):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main(root, parser.parse_args(args))
                self.assertEqual(0, code, out.getvalue() + err.getvalue())
                return json.loads(out.getvalue())

            original = load_task_state(root)
            base = run(["sanitize", "--layered"])["preview"]
            self.assertEqual(1, base["reserveSummary"]["count"])
            planned = run(["sanitize", "--layered", "--path", "release/pack.py"])["preview"]
            self.assertEqual(0, planned["reserveSummary"]["count"])
            manifest = run(shlex.split(planned["reserveSummary"]["manifestCommand"])[2:])
            self.assertEqual([], manifest["manifest"]["entries"])
            self.assertEqual(original, load_task_state(root))
            self.assertFalse((root / "release/pack.py").exists())
            self.assertTrue(run(["revoke-applicability", ref, "--reason", "Applies beyond packaging"])["added"])
            after = run(["sanitize", "--layered"])["preview"]
            self.assertEqual(0, after["reserveSummary"]["count"])
            row = next(r for r in after["pinnedKnowledge"] if r["id"] == "packaging")
            self.assertEqual("revoked", row["scopeAttestation"])
            self.assertEqual(original, load_task_state(root))
            unit = run(["unit", ref, "--content"])
            self.assertEqual("retained", unit["recovery"])
            self.assertEqual("revoked", unit["scopeAttestation"])


if __name__ == "__main__":
    unittest.main()
