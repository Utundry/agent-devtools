import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools.work import knowledge_inventory as ki


class BeginInventoryTests(unittest.TestCase):
    def test_one_view_per_begin_and_fresh_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "agent-tools.json").write_text(json.dumps({
                "knowledgeSources": {"markdown": {"include": ["rule.md"]}}}))
            doc = root / "rule.md"
            header = '# Rule\n<!-- knowledge: {"id":"D-TEST","kind":"decision","subject":"demo","status":"active"} -->\n\n'
            doc.write_text(header + "first")
            with patch.object(ki, "read_inventory", wraps=ki.read_inventory) as read:
                with ki.begin_inventory_view():
                    first = ki.require_project_inventory(root)
                    self.assertIs(first, ki.project_inventory(root))
                    self.assertEqual(read.call_count, 1)
                    doc.write_text(header + "second")
                    self.assertEqual(ki.project_inventory(root, audit_registration=True).records[0]["statement"], "second")
                with ki.begin_inventory_view():
                    self.assertEqual(ki.project_inventory(root).records[0]["statement"], "second")
                self.assertEqual(read.call_count, 3)

    def test_exception_discards_view(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ki, "_project_inventory") as read:
            with self.assertRaises(RuntimeError), ki.begin_inventory_view():
                ki.project_inventory(Path(tmp))
                raise RuntimeError("interrupted")
            ki.project_inventory(Path(tmp))
            self.assertEqual(read.call_count, 2)
