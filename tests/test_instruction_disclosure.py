import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agent_devtools.instructions import catalog, cue, entry_cues, expand
from agent_devtools.onboarding import managed_block


class DisclosureTests(unittest.TestCase):
    def test_catalog(self):
        self.assertLessEqual(len(managed_block()), 4000)
        rows = catalog()["instructions"]
        self.assertEqual({r["level"] for r in rows}, {"mandatory", "conditional", "advisory"})
        for row in rows:
            ref = row["reference"]
            short = cue(ref.split(":")[1])
            self.assertEqual(short["compactStatus"], "bound")
            self.assertEqual(expand(short["revisionRef"]), expand(ref))
            self.assertNotIn("statement", short)
        for ref in ("instruction:unknown", "instruction:docs@" + "0"*64):
            with self.assertRaises(ValueError):
                expand(ref)

    def test_language_and_agent_owned_retrieval(self):
        block = managed_block()
        self.assertIn("English for tool requests and cognition", block)
        self.assertIn("user's language for replies and user-facing docs", block)
        self.assertIn("stored knowledge in their source language", block)
        rule = expand("instruction:config")["record"]["statement"]
        self.assertIn("You own semantic search tuning", rule)
        self.assertIn("unrelated control", rule)
        for goal in ("Tune semantic search", "Донастройка семантического поиска"):
            entry = {"alignmentReady": True, "task": {"goal": goal}}
            self.assertEqual([r["expandRef"] for r in entry_cues(entry, "development", {})],
                             ["instruction:config"])

    def test_selection(self):
        entry = {"alignmentReady": True, "task": {"goal": "Fix typo"}}
        self.assertEqual(entry_cues(entry, "development", {}), [])
        entry["brief"] = {"changedFiles": ["guide.md", "agent-tools.json"]}
        self.assertEqual([x["expandRef"] for x in entry_cues(entry, "development", {})],
                         ["instruction:docs", "instruction:config"])

    def test_cli(self):
        with tempfile.TemporaryDirectory() as root:
            def invoke(*args):
                result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1]/"agent.py"),
                                         *args, "--json"], cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout[:300])
                return json.loads(result.stdout)
            config = Path(root)/"agent-tools.json"
            config.write_text('{"version":1}')
            data = invoke("begin", "--goal", "Обновить документацию", "--alignment-pending", "--no-context")
            refs = {x["expandRef"]: x["revisionRef"] for x in data["instructionCues"]}
            self.assertIn("instruction:alignment", refs)
            config.write_text("{")
            rule = invoke("context", "expand", refs["instruction:docs"])
            self.assertIn("Markdown", rule["record"]["statement"])
