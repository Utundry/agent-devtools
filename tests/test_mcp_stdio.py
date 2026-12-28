"""Public stdio protocol, transport parity and recovery without a model or network."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agent_devtools.mcp_stdio import MAX_LINE, PROTOCOL, Server
from agent_devtools.operations import catalog

CLI = str(Path(__file__).resolve().parents[1] / "agent.py")


def request(method, ident=None, **params):
    req = dict(jsonrpc="2.0", method=method, params=params)
    if ident is not None:
        req["id"] = ident
    return req


HELLO = [request("initialize", 1, protocolVersion=PROTOCOL, capabilities={}, clientInfo={"name": "tests", "version": "1"}),
         request("notifications/initialized")]


def call(name, ident, **args):
    return request("tools/call", ident, name=name, arguments=args)


def body(response):
    return json.loads(response["result"]["content"][0]["text"])


class McpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        self.root.mkdir()
        self.env = dict(os.environ, AGENT_DEVTOOLS_HOME=str(self.root.parent / "registry"),
                        GIT_CEILING_DIRECTORIES=str(self.root.parent), PYTHONUTF8="1")
        (self.root / "agent-tools.json").write_text('{"version":1}')

    def run_cli(self, *args, data=""):
        return subprocess.run([sys.executable, CLI, *args], input=data, text=True, encoding="utf-8",
                              cwd=self.root, env=self.env, capture_output=True, timeout=30, check=True).stdout

    def serve(self, *messages):
        raw = "".join(json.dumps(msg) + "\n" for msg in messages)
        rows = [json.loads(line) for line in self.run_cli("mcp", "serve", data=raw).splitlines()]
        self.assertEqual([msg["id"] for msg in messages if "id" in msg], [r["id"] for r in rows])
        return rows

    def test_handshake_and_closed_catalog(self):
        rows = self.serve(request("server/discover", 0), call("task_begin", 1, goal="wrong"),
                          *HELLO, request("ping", 2), request("tools/list", 3),
                          call("check_run", 4, argv=["echo"]), call("task_complete", 5),
                          call("task_begin", 6, goal="ok", scope="invalid"),
                          call("context_expand", 7, reference="project:other"),
                          call("unknown", 8), request("notifications/cancelled", requestId=7))
        self.assertEqual(-32601, rows[0]["error"]["code"])
        self.assertEqual(-32002, rows[1]["error"]["code"])
        self.assertEqual(PROTOCOL, rows[2]["result"]["protocolVersion"])
        self.assertEqual({}, rows[3]["result"])
        self.assertEqual(set(catalog()), {t["name"] for t in rows[4]["result"]["tools"]})
        for row in rows[5:]:
            self.assertEqual(-32602, row["error"]["code"])
        self.assertFalse((self.root / ".agent-work/task.json").exists())

    def test_framing_recovery(self):
        stream = io.BytesIO(b"{bad\n" + b"x" * (MAX_LINE + 5) + b"\n" + json.dumps(request("ping", 0)).encode() + b"\n")
        target = io.BytesIO()
        Server(self.root).run(stream, target)
        rows = list(map(json.loads, target.getvalue().splitlines()))
        self.assertEqual([-32700, -32600], [r["error"]["code"] for r in rows[:2]])
        self.assertEqual({}, rows[2]["result"])

    def test_restart_cli_parity_and_no_change(self):
        goal = "--no-context"
        rows = self.serve(*HELLO, call("task_begin", 2, goal=goal),
                          call("context_expand", 3, reference="knowledge:missing"),
                          call("context_expand", 4, reference="instruction:knowledge"),
                          call("cue_scan", 5, goal="rename button"))
        entered = body(rows[1])
        self.assertEqual(goal, entered["task"]["goal"])
        self.assertTrue(rows[2]["result"]["isError"])
        self.assertIn("missing", body(rows[2])["diagnostic"])
        self.assertEqual("instruction:knowledge", body(rows[3])["reference"].split("@")[0])
        self.assertIn("agentJudgment", body(rows[4]))
        cli = json.loads(self.run_cli("work", "status", "--compact"))
        self.assertEqual(entered["task"]["taskId"], cli["task"]["taskId"])
        rows = self.serve(*HELLO, call("task_status", 6),
                          call("cognition_record", 7, events=[dict(kind="observation", text='Наблюдение "А"\nB')]),
                          call("task_complete", 8, noChange=True, knowledgeReview="unchanged",
                               acceptanceReview="not-applicable", reviewNote="Reviewed fixture"),
                          call("task_report", 9))
        self.assertEqual(cli["task"], body(rows[1])["task"])
        self.assertEqual(1, body(rows[2])["count"])
        self.assertEqual("no-change", body(rows[3])["verificationAction"])
        report = json.loads(self.run_cli("work", "report", "--compact"))
        self.assertEqual(report, body(rows[4]))
        self.assertEqual("completed", report["status"])

    def test_native_checks_reused_and_no_protocol_input(self):
        code = ("import sys,pathlib; assert not sys.stdin.read(); "
                "pathlib.Path('.agent-work/count').open('a').write('x')")
        config = dict(version=1, ignore=[".agent-work/**", ".agent-cache/**"],
                      check=dict(policy="policy.json", suiteOrder=["demo"],
                                 commands=dict(demo=dict(argv=["{python}", "-c", code], inputs=["source.txt"]))))
        policy = dict(format="agent-devtools-check-policy", formatVersion=1,
                      features=dict(demo=dict(affects=[])), sources=[dict(patterns=["source.txt"], impact=["demo"])],
                      suites=dict(demo=dict(impact=["demo"])), profiles=dict(affected=dict(selection="affected", suites=["demo"])))
        for key, value in (("agent-tools", config), ("policy", policy)):
            (self.root / (key + ".json")).write_text(json.dumps(value))
        (self.root / "source.txt").write_text("initial")
        self.run_cli("begin", "--goal", "Edit source", "--compact")
        (self.root / "source.txt").write_text("changed")
        rows = self.serve(*HELLO, call("check_run", 2), request("ping", 3))
        self.assertEqual("pass", body(rows[1])["checks"]["demo"]["status"])
        full = json.loads(self.run_cli("work", "complete", "--knowledge-review", "unchanged",
                                       "--acceptance-review", "accepted", "--review-note", "Checked fixture", "--json"))
        self.assertEqual("reused", full["verificationAction"])
        self.assertEqual("x", (self.root / ".agent-work/count").read_text())
        self.assertIn("knowledgeMaintenance", full)
        self.assertNotIn("knowledgeMaintenance", full.get("guidance", {}))
