import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agent_devtools.context.semantic import extract_semantic_document


SCRIPT = Path(__file__).resolve().parents[1] / "agent.py"


class SourceReading(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "agent-tools.json").write_text('{"version":1,"ignore":[".agent-cache/**","private/**"]}')
        (self.root / "store.js").write_text(
            "// @semantic-begin ledger.apply\nfunction send(x={}) {\n  return x;\n}\n"
            "// @semantic-end ledger.apply\nconst follow = () => { return 12; };\n", encoding="utf-8")

    def cli(self, *args, status=0):
        proc = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.root, capture_output=True,
                              encoding="utf-8", timeout=30)
        self.assertEqual(status, proc.returncode, proc.stderr + proc.stdout[:300])
        return proc.stdout + proc.stderr

    def test_source_discovery_and_equivalent_commands(self):
        help_text = self.cli("--help")
        commands = json.loads(self.cli("capabilities", "--json"))["cliCommands"]
        for name, value in (("symbols", "store.js"), ("read", "store.send")):
            with self.subTest(name=name):
                self.assertRegex(help_text, rf"(?m)^ +{name} +\w")
                self.assertIn(name, commands)
                self.assertIn("context " + name, commands)
                detail = self.cli(name, "--help")
                self.assertIn("usage: agent " + name, detail)
                self.assertIn("adt " + name, detail)
                self.assertEqual(self.cli(name, value, "--json"), self.cli("context", name, value, "--json"))

    def test_batch_and_refresh(self):
        names = self.cli("symbols", "store.js")
        self.assertIn("2-4 symbol:store.js::send", names)
        self.assertIn("semantic:ledger.apply", names)
        self.assertNotIn("return x", names)
        items = json.loads(self.cli("read", "follow", "store.send", "store.js::send", "ledger.apply", "--json"))["items"]
        self.assertEqual([6, 2, 1], [item["startLine"] for item in items])
        self.assertEqual("function send(x={}) {\n  return x;\n}\n", items[1]["content"])
        path = self.root / "store.js"
        path.write_text("\n" + path.read_text().replace("return x;", "return 42;"))
        changed = json.loads(self.cli("context", "read", "symbol:store.js::send", "--json"))["items"][0]
        self.assertEqual(3, changed["startLine"])
        self.assertNotEqual(items[1]["sha256"], changed["sha256"])

    def test_ambiguity_budget_and_exclusions(self):
        (self.root / "other.mjs").write_text("function send(){return 5;}\n")
        (self.root / "private").mkdir()
        (self.root / "private/private.js").write_text("function secret(){}")
        self.assertIn("ambiguous", self.cli("read", "send", status=2))
        self.assertIn("return x", self.cli("read", "store.send"))
        for args in (["secret"], ["missing"], ["--max-bytes", "10"]):
            self.assertNotIn("return x", self.cli("read", "store.send", *args, status=2))
        self.assertIn("no indexed", self.cli("symbols", "private/private.js", status=2))

    def test_brace_literals_nested_callbacks_and_default_parameters(self):
        text = """
async function send(
    options = {run: () => ({})}
) {
    // }
    const literal = '}//';
    const match = /[}]/g;
    const message = `x ${`inner ${1}`} }`;
    /* } function phantom() {} */
    function inner() { return 1; }
    return inner();
}
const unrelated = 1;
const update = async x => {
    return x / 2;
};
const tail = 3;
"""
        definitions = extract_semantic_document("fixture.js", text).definitions
        self.assertEqual([("send", 2, 12), ("inner", 10, 10), ("update", 14, 16)],
                         [(d.name, d.start_line, d.end_line) for d in definitions])

    def rule(self, anchors, status="active"):
        (self.root / "agent-tools.json").write_text(json.dumps({
            "version": 1, "knowledgeSources": {"markdown": {"include": ["rule.md"]}}}))
        meta = dict(id="D-STORE", kind="decision", subject="store", status="active", lifecycleStatus=status, anchors=anchors)
        (self.root / "rule.md").write_text("# Rule\n<!-- knowledge: " + json.dumps(meta) + " -->\n\nUse store.\n")

    def test_explicit_implementation_links(self):
        self.rule(["store.js#symbol:follow", "rule.md#rule", "store.js", "store.js#symbol:send"])
        expanded = json.loads(self.cli("expand", "knowledge:D-STORE", "--json"))
        self.assertEqual(["symbol:store.js::follow", "symbol:store.js::send"], expanded["implementationIds"])
        self.assertIn("read --knowledge D-STORE", self.cli("expand", "D-STORE"))
        items = json.loads(self.cli("read", "--knowledge", "D-STORE", "--json"))["items"]
        self.assertEqual(expanded["implementationIds"], [item["id"] for item in items])
        self.assertIn("exceeds", self.cli("read", "--knowledge", "D-STORE", "--max-bytes", "5", status=2))
        self.assertIn("exclusively", self.cli("read", "follow", "--knowledge", "D-STORE", status=2))
        (self.root / "other.js").write_text("function send() {return 100;}")
        path = self.root / "store.js"
        path.write_text(path.read_text().replace("send", "renamed"))
        error = self.cli("read", "--knowledge", "D-STORE", status=2)
        self.assertIn("linked symbol unavailable", error)
        self.assertNotIn("return", error)

    def test_no_inferred_or_inactive_links(self):
        self.rule(["store.js", "store.js#send"])
        self.assertNotIn("implementationIds", json.loads(self.cli("expand", "D-STORE", "--json")))
        hint = self.cli("read", "--knowledge", "D-STORE", status=2)
        self.assertIn("no explicit", hint)
        self.assertIn("If verified and authorized, add PATH#symbol:NAME", hint)
        self.rule(["store.js#symbol:send"], status="rejected")
        self.assertIn("requires active", self.cli("read", "--knowledge", "D-STORE", status=2))

    def test_adjacent_javascript_symbols_and_content_hashes(self):
        path = self.root / "panel.js"
        first = "const toast=t=>{return 'Привет }';};"
        sidebar = "function renderSidebar(){return 'function fake(){}';}"
        switch = "async function switchTab(x){\n  return /[}]/.test(x);\n}"
        last = "const next = (x={}) => {return x;};"
        source = first + sidebar + "/*function ghost(){}*/" + switch + last
        path.write_text(source)
        symbols = json.loads(self.cli("symbols", "panel.js", "--json"))["items"]
        self.assertEqual({"toast", "renderSidebar", "switchTab", "next"}, {x["label"] for x in symbols})
        args = ("read", "toast", "panel.renderSidebar", "panel.switchTab", "next", "--json")
        items = json.loads(self.cli(*args))["items"]
        self.assertEqual([x + "\n" for x in (first, sidebar, switch, last)], [i["content"] for i in items])
        self.assertEqual([(1, 1), (1, 1), (1, 3), (3, 3)], [(i["startLine"], i["endLine"]) for i in items])
        path.write_text(source.replace("Привет", "Hello"))
        changed = json.loads(self.cli(*args))["items"]
        self.assertNotEqual(items[0]["sha256"], changed[0]["sha256"])
        self.assertEqual(items[1:], changed[1:])

    def test_nested_same_line_functions_and_knowledge(self):
        inner = "function inner(){return 1;}"
        outer = "export function outer(){" + inner + "return inner();}"
        (self.root / "panel.js").write_text(outer + "function other(){}")
        self.rule(["panel.js#symbol:inner", "panel.js#symbol:outer"])
        items = json.loads(self.cli("read", "--knowledge", "D-STORE", "--json"))["items"]
        self.assertEqual([inner + "\n", outer + "\n"], [i["content"] for i in items])
