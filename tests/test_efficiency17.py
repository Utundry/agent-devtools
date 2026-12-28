import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools import bootstrap, cues
from agent_devtools.check.cache import StageCache
from agent_devtools.check.freshness import explain_comparison
from agent_devtools.context.config import load_context_config
from agent_devtools.context.index import ensure_index


class EfficiencyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, {"AGENT_DEVTOOLS_HOME": str(self.root.parent / "home")}))

    def put(self, rel, content):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def model(self, scripts=None):
        self.put("backend/composer.json", '{"require":{"php":">=8.3"}}')
        self.put("backend/tests/OrderTest.php", "<?php")
        self.put("frontend/package.json", json.dumps(dict(dependencies={"vue": "3", "vite": "6"},
                                                        scripts=scripts or {"build": "vite build"})))
        self.put("frontend/app.html", "")
        self.put("frontend/vite.config.ts", "export default {build:{rollupOptions:{input:'app.html'}}}")

    def test_inventory_and_plan(self):
        self.model({"build": "echo SECRET-NONCE"})
        self.assertTrue({"php", "vue", "vite"} <= set(bootstrap.detect_stack(self.root)["technologies"]))
        self.put("frontend/vite.config.ts", "throw Error('never execute');")
        plan = bootstrap.build_plan(self.root)
        self.assertEqual("php-vue-vite", plan["selectedPreset"])
        rows = {r["cwd"]: r for r in plan["inventory"]["components"]}
        self.assertIn("backend/tests/OrderTest.php", rows["backend"]["files"])
        self.assertIn("frontend/vite.config.ts", rows["frontend"]["files"])
        self.assertIn("frontend/app.html", rows["frontend"]["files"])
        self.assertEqual(["build"], rows["frontend"]["scripts"])
        self.assertNotIn("SECRET-NONCE", json.dumps(plan))
        self.assertIn("--reviewed-config", plan["agentReview"])
        self.assertIn("no built-in AI", plan["agentReview"])
        self.assertIn("frontend-build", plan["uncoveredSuites"])
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.apply_plan(self.root, force=True)
        self.assertFalse((self.root / "agent-tools.json").exists())
        self.model({"build": "vite build", "test": "node tests/run.mjs"})
        self.put("other/package.json", "{}")
        rows = bootstrap.build_plan(self.root)["inventory"]["components"]
        self.assertEqual(["frontend"], [r["cwd"] for r in rows if "test" in r["scripts"]])

    def review(self):
        self.model({"build": "vite build", "test": "node tests/run.mjs", "typecheck": "vue-tsc"})
        files = bootstrap.build_plan(self.root)["template"]
        config = files["agent-tools.json"]["check"]
        for suite, cmd in config["commands"].items():
            if suite.startswith("backend-"):
                cmd["cwd"] = "backend"
                cmd["requires"] = ["backend/composer.json"]
                cmd["inputs"] = ["backend/**"]
                if suite.endswith("tests"):
                    cmd["argv"] = ["php", "tests/OrderTest.php"]
            else:
                cmd["argv"] = ["npm", "run", "test" if suite.endswith("tests") else suite.split("-")[1]]
        build = config["commands"]["frontend-build"]
        build["inputs"].append("frontend/app.html")
        build["outputs"] = {"required": ["frontend/dist/app.html"], "capture": ["frontend/dist/**"]}
        stage = self.root.parent / "review"
        stage.mkdir()
        for name, value in files.items():
            (stage / name).write_text(json.dumps(value))
        return stage

    def test_unselected_components_request_scope_review(self):
        for name in ("app", "demo"):
            self.put(name + "/composer.json", "{}")
        plan = bootstrap.build_plan(self.root)
        self.assertFalse(plan["readyToApply"])
        self.assertIn("scope", plan["agentReview"])
        self.assertIsNone(plan["template"])

    def test_apply_and_preserve(self):
        stage = self.review()
        plan = bootstrap.apply_plan(self.root, reviewed_config=stage)
        self.assertTrue(plan["verification"]["configParsed"])
        self.assertTrue(all(not row["executed"] for row in plan["reviewedChecks"]))
        self.assertEqual("unchanged", bootstrap.apply_plan(self.root, reviewed_config=stage)["performed"]["config"])
        path = self.root / "agent-tools.json"
        config = json.loads(path.read_text())
        self.assertEqual(["frontend/dist/app.html"], config["check"]["commands"]["frontend-build"]["outputs"]["required"])
        config["check"]["commands"]["backend-tests"]["argv"] = ["php", "custom.php"]
        path.write_text(json.dumps(config))
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.apply_plan(self.root, reviewed_config=stage)
        self.assertEqual(config, json.loads(path.read_text()))

    def test_locked_command_and_missing_dependency(self):
        from agent_devtools.core.configuration import pin
        stage = self.review()
        bootstrap.apply_plan(self.root, reviewed_config=stage)
        pin(self.root, file="agent-tools.json", pointer="/check/commands/backend-tests/argv",
            authority="project", reason="Keep the native command")
        path = stage / "agent-tools.json"
        config = json.loads(path.read_text())
        cmd = config["check"]["commands"]["backend-tests"]
        cmd["requires"].append("backend/missing.php")
        path.write_text(json.dumps(config))
        plan = bootstrap.build_plan(self.root, reviewed_config=stage)
        self.assertIn("missing-dependency", {row["status"] for row in plan["reviewedChecks"]})
        cmd["argv"] = ["php", "another.php"]
        path.write_text(json.dumps(config))
        with self.assertRaisesRegex(bootstrap.BootstrapError, "locked"):
            bootstrap.apply_plan(self.root, reviewed_config=stage, force=True)

    def test_incomplete_review_refused_before_writes(self):
        stage = self.review()
        path = stage / "agent-tools.json"
        config = json.loads(path.read_text())
        del config["check"]["commands"]["frontend-build"]["outputs"]
        path.write_text(json.dumps(config))
        with self.assertRaisesRegex(bootstrap.BootstrapError, "outputs"):
            bootstrap.apply_plan(self.root, reviewed_config=stage)
        self.assertFalse((self.root / "devtools").exists())

    def scan(self, goal):
        return cues.scan(self.root, {"task": {"goal": goal}}, "development", {})

    def test_architecture(self):
        (self.root / "backend/database/migrations").mkdir(parents=True)
        self.assertFalse(self.scan("изменить подпись кнопки").get("architecture"))
        self.put("custom/factory.php", "<?php function openOrders() { return new PDO('test'); }")
        self.put("custom/use.php", "<?php openOrders();")
        self.put("custom/queue.php", "<?php function queueStorage() { return databaseConnection(); }")
        self.put("agent-context.map.json", json.dumps({"version": 1, "semanticRegions": [
            {"id": "storage.orders", "file": "custom/factory.php", "selector": {"type": "whole-file"}}]}))
        for indexed in (False, True):
            if indexed:
                ensure_index(load_context_config(self.root))
            for goal, topic in (("организовать очередь обмена", "storage"),
                                ("реализовать хранение настроек", "configuration"),
                                ("добавить таблицу", "migration"), ("подготовить выпуск", "release")):
                result = self.scan(goal)
                self.assertIn("call site", result["architectureReview"])
                hints = {item["topic"]: item for item in result["architecture"]}
                self.assertIn(topic, hints)
                self.assertNotIn("confirmed", json.dumps(hints))
                if topic == "storage":
                    refs = hints[topic]["references"]
                    self.assertIn("semantic:storage.orders", refs)
                    if indexed:
                        self.assertTrue(any("queue.php:" in ref for ref in refs), refs)
                        self.assertFalse(any("factory.php:" in ref for ref in refs))
                if not indexed:
                    self.assertFalse(load_context_config(self.root).database.exists())

    def test_key_compatibility_and_privacy(self):
        secret = "PRIVATE-NONCE"
        args = dict(suite="s", argv=("test", secret), tool=None, input_hashes={"a": "x"},
                    execution={"cwd": ".", "env": {"TOKEN": secret}})
        groups = {}
        self.assertEqual(StageCache.key(**args), StageCache.key(**args, groups=groups))
        self.assertNotIn(secret, json.dumps(groups))
        decision = {"reason": "key-changed"}
        old = {"suites": {"s": "old"}}
        explain_comparison({"status": "pass", "checks": {"s": {}}, "verificationBinding": old},
                           {"suites": {"s": "new"}}, "s", groups, decision)
        self.assertEqual("unknown", decision["comparison"])
        self.assertEqual([], decision["changed"])
