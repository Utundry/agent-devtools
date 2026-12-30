import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_devtools import bbs, projects


class BoardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(base / "private"))
        env.start()
        self.addCleanup(env.stop)
        self.parser = argparse.ArgumentParser()
        bbs.configure(self.parser)
        self.roots = {}
        for name in ("gipric.id", "gipric.pro", "carcas", "platform"):
            root = base / name
            root.mkdir()
            (root / "agent-tools.json").write_text(json.dumps({"version": 1, "projectId": name}))
            self.roots[name] = root

    def cli(self, name, *args):
        result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "agent.py"), *args],
                                text=True, capture_output=True, cwd=self.roots[name])
        self.assertEqual(0, result.returncode, result.stderr + result.stdout[:200])
        return json.loads(result.stdout) if "--json" in args else result.stdout

    def command(self, name, *args):
        return bbs.execute(name, self.parser.parse_args(args))

    def post(self, *args):
        return self.command("gipric.id", "post", "--to", "gipric.pro", "--title", "OIDC",
                            "--body", "Review PHP client", *args)["id"]

    def test_isolated_begin_and_revision_cycle(self):
        post = self.cli("gipric.id", "bbs", "post", "--to", "gipric.pro", "--to", "carcas",
                        "--priority", "important", "--kind", "architecture", "--title", "Shared client",
                        "--ref", "D-ID", "--body", "Review the package before migration", "--json")
        ident = post["id"]
        self.assertNotIn("bbs", self.cli("carcas", "begin", "--goal", "integration", "--no-context", "--json"))
        self.assertIn("Shared client", self.cli("carcas", "begin"))
        first = self.cli("gipric.pro", "begin", "--goal", "login", "--json")
        self.assertEqual([ident], [r["id"] for r in first["bbs"]["notices"]])
        self.assertNotIn("Review the package", json.dumps(first))
        self.assertNotIn("bbs", self.cli("gipric.pro", "begin", "--json"))
        self.assertEqual("shown", self.command("gipric.pro", "inbox")["messages"][0]["state"])
        with self.assertRaises(ValueError):
            self.command("gipric.pro", "ack", ident)
        row = self.cli("gipric.pro", "bbs", "read", ident, "--json")
        self.assertEqual(["project:gipric.id:knowledge:D-ID"], row["refs"])
        self.assertFalse(self.command("gipric.pro", "inbox")["messages"])
        self.assertEqual("read", self.command("gipric.pro", "inbox", "--all")["messages"][0]["state"])
        self.command("gipric.pro", "ack", ident, "--state", "implemented")
        self.command("gipric.pro", "read", ident)
        self.assertEqual({"gipric.pro": "implemented", "carcas": "shown"},
                         self.command("gipric.id", "read", ident)["receipts"])
        response = self.command("gipric.pro", "reply", ident, "--title", "Tested", "--body", "Passed")
        reply = self.command("gipric.id", "read", response["id"])
        self.assertEqual((ident, 1), (reply["parent"], reply["parent_revision"]))
        with self.assertRaises(ValueError):
            self.command("carcas", "read", response["id"])
        self.command("gipric.id", "update", ident, "--revision", "1", "--body", "New contract")
        with self.assertRaises(ValueError):
            self.command("gipric.pro", "ack", ident)
        self.assertEqual(2, bbs.notify("gipric.pro")["notices"][0]["revision"])
        self.command("gipric.pro", "read", ident)
        with self.assertRaisesRegex(ValueError, "revision changed"):
            self.command("gipric.pro", "ack", ident, "--revision", "1")
        with self.assertRaises(ValueError):
            self.command("gipric.id", "withdraw", ident, "--revision", "1")
        self.command("gipric.id", "withdraw", ident, "--revision", "2")
        self.assertFalse(bbs.notify("carcas"))
        self.assertFalse(self.command("gipric.id", "sent")["messages"])

    def test_topics_visibility_expiration_and_search(self):
        self.command("carcas", "subscribe", "auth")
        self.command("gipric.id", "subscribe", "auth")
        self.command("gipric.pro", "subscribe", "auth")
        ident = self.post("--topic", "auth", "--body", "Новый контракт", "--days", "1")
        self.assertFalse(bbs.notify("gipric.id"))
        self.assertEqual(1, len(bbs.notify("gipric.pro")["notices"]))
        self.assertEqual(ident, self.command("carcas", "search", "КОНТРАКТ")["messages"][0]["id"])
        self.assertFalse(self.command("platform", "search", "OIDC")["messages"])
        self.command("carcas", "unsubscribe", "auth")
        with self.assertRaises(ValueError):
            self.command("carcas", "read", ident)
        with self.assertRaises(ValueError):
            self.command("gipric.pro", "withdraw", ident, "--revision", "1")
        with patch.object(bbs.time, "time", return_value=bbs.time.time()+86401):
            self.assertFalse(self.command("gipric.pro", "inbox")["messages"])
            with self.assertRaises(ValueError):
                self.command("gipric.id", "read", ident)

    def test_bounded_concurrent_delivery(self):
        for _ in range(5):
            self.post()
        urgent = self.post("--priority", "urgent")
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            batches = list(pool.map(bbs.notify, ["gipric.pro"] * 2))
        ids = [[r["id"] for r in b["notices"]] for b in batches]
        self.assertEqual(6, len(set(ids[0] + ids[1])))
        self.assertIn(urgent, [batch[0] for batch in ids])
        self.assertFalse(bbs.notify("gipric.pro"))
        self.assertEqual(6, len(self.command("gipric.pro", "inbox")["messages"]))

    def test_invalid_inputs_and_unavailable_board(self):
        self.assertFalse(bbs.notify("carcas"))
        self.assertFalse(projects.home().exists())
        for args in (("--title", "bad\nnotice"), ("--body", "x"*4001), ("--days", "0"),
                     ("--to", "../other"), ("--ref", "../../file")):
            with self.assertRaises(ValueError):
                self.post(*args)
        self.post()
        with sqlite3.connect(projects.home() / "bbs" / "board.sqlite3") as db:
            db.execute("PRAGMA user_version=9")
        db.close()
        result = self.cli("gipric.pro", "begin", "--goal", "login", "--json")
        self.assertIn("warning", result["bbs"])
