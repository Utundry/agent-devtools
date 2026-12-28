import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from agent_devtools import cues, projects
from agent_devtools.core.lexical import parse_profile
from agent_devtools.instructions import intents
from agent_devtools.work.knowledge_inventory import read_inventory


class ContextualCues(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "source"
        self.root.mkdir()
        # Anchor CLI discovery here even when the temporary parent is a Git checkout.
        (self.root / "agent-tools.json").write_text('{"version":1}')
        self.target = base / "v2"
        self.target.mkdir()
        (self.target / "composer.json").write_text("{}")
        home = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(base / "registry"))
        home.start()
        self.addCleanup(home.stop)

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1]/"agent.py"),
                                 *args, "--json"], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout[:350])
        return json.loads(result.stdout)

    def test_judgment_reminder_at_task_boundaries_and_manual_scan(self):
        started = self.cli("begin", "--goal", "Fix typo")
        reminder = started["cueReview"]["agentJudgment"]
        self.assertIn("no built-in AI", reminder)
        self.assertEqual(self.cli("begin")["cueReview"]["agentJudgment"], reminder)
        self.assertEqual(self.cli("cue", "scan", "--goal", "queue")["agentJudgment"], reminder)
        self.assertNotIn("agentJudgment", cues.dynamic(self.root))
        for args in (["begin"], ["cue", "scan"]):
            result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1]/"agent.py"), *args],
                                    cwd=self.root, capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout.count(reminder), 1)

    def test_routing(self):
        for text, expected in [
            ("установи обновление на сервере", "deployment"),
            ("подключить производство через настройки .env", "config"),
            ("исправить миграцию БД", "database.schema.change"),
            ("обновить документацию", "docs"), ("опубликуй и обнови", "release"),
            ("проверь обмен заказами", "verification"), ("настрой интеграцию", "config"),
            ("разверни на сервере", "deployment"),
        ]:
            with self.subTest(text=text):
                self.assertIn(expected, intents(text))
        profile = parse_profile({"primary":"ru","languages":["ru","en"],
                                 "overrides":{"lexicalAliases":{"deploy":["deploy","на боевой"]}}})
        self.assertIn("deployment", intents("пора на боевой", profile=profile))
        self.assertFalse(intents("исправить опечатку"))
        self.assertEqual(intents("", [{"path":"db/migrations/next.php"}]), {"database.schema.change"})

    def test_decisions(self):
        def offers():
            return cues.opportunities(self.root, set(), {}, explicit=("v2",self.target))["opportunities"]
        self.assertEqual(offers()[0]["level"], "confirm")
        with self.assertRaises(ValueError):
            cues.decide("v2", cues.INIT, "accepted", choice="install")
        cues.decide("v2", cues.INIT, "deferred", reconsider=str(date.today()+timedelta(days=3)))
        self.target = self.target.rename(self.target.with_name("moved"))
        self.assertNotIn(cues.INIT, [r["opportunity"] for r in offers()])
        cues.decide("v2", cues.INIT, "accepted", choice="configure", confirmed=True)
        self.assertEqual(cues.decide("v2", cues.INIT, "applied")["choice"], "configure")
        self.assertEqual([p.name for p in self.target.iterdir()], ["composer.json"])
        self.assertNotIn(str(self.target), (projects.home()/"opportunities-v1.json").read_text())

    def test_registry(self):
        (self.root/"agent-tools.json").write_text(json.dumps({"projectId":"pro","version":1,
            "relatedProjects":[{"id":"v2","relation":"order"}]}))
        (self.target/"agent-tools.json").write_text('{"projectId":"v2","version":1}')
        projects.register(self.target, "v2")
        data = self.cli("begin","--goal","Fix typo","--no-context")
        self.assertEqual(data["cueReview"]["opportunities"][0]["opportunity"], cues.INIT)
        self.cli("cue","decide","v2",cues.INIT,"suppressed","--user-confirmed")
        self.assertFalse(self.cli("cue","scan")["opportunities"])
        with self.assertRaises(ValueError):
            cues.opportunities(self.root,set(),{},explicit=("other",self.target))
        projects.register(self.target, "v2", role="production")
        self.assertEqual(self.cli("cue","scan")["opportunities"][0]["level"],"manual")

    def test_update_offer_is_task_local_and_version_specific(self):
        (self.root / "agent-tools.json").write_text(json.dumps({"projectId": "pro", "version": 1,
            "relatedProjects": [{"id": "v2", "relation": "order"}]}))
        (self.target / "agent-tools.json").write_text('{"projectId":"v2","version":1}')
        runtime = self.target / "devtools/agent"
        (runtime / "agent_devtools").mkdir(parents=True)
        (runtime / "agent.py").write_text("")
        version = runtime / "agent_devtools/__init__.py"
        version.write_text('__version__ = "0.1.0"')
        projects.register(self.target, "v2")
        first = self.cli("begin", "--goal", "Audit orders", "--no-context")["cueReview"]
        self.assertEqual(first["opportunities"][0]["opportunity"], "project.update")
        self.assertEqual(cues.dynamic(self.root)["opportunities"], [])
        again = self.cli("cue", "scan")
        self.assertEqual(again["opportunities"], [])
        self.assertEqual(again["projectsObserved"][0]["olderVersion"], "0.1.0")
        self.assertEqual(self.cli("cue", "scan", "--repeat")["opportunities"], first["opportunities"])
        version.write_text('__version__ = "0.1.1"')
        self.assertIn("0.1.1", self.cli("cue", "scan")["opportunities"][0]["reason"])
        self.assertFalse(self.cli("cue", "report")["decisions"])
        new = cues.scan(self.root, {"task": {"taskId": "next-task"}}, "development", {})
        self.assertEqual(new["opportunities"][0]["opportunity"], "project.update")

    def test_only_visible_offers_are_remembered(self):
        task = {"taskId": "orders"}
        links = ["project" + str(i) for i in range(6)]
        def page():
            return cues.opportunities(self.root, set(), {}, linked=links, task=task)
        first = page()
        self.assertEqual(first["omittedOpportunities"], 2)
        second = page()
        self.assertEqual([r["target"] for r in second["opportunities"]], links[4:])
        self.assertEqual(page()["opportunities"], [])

    def test_dynamic_route_and_feedback(self):
        (self.root/"agent-tools.json").write_text(json.dumps({"version":1,
            "knowledgeSources":{"markdown":{"include":["rules.md"]}}}))
        md = self.root / "rules.md"
        meta = {"id":"D-SQL","kind":"constraint","status":"active","subject":"schema",
                "cue":{"when":["database.schema.change"],"level":"conditional"}}
        md.write_text("# Schema\n<!-- knowledge: "+json.dumps(meta)+" -->\nUse the native updater.\n")
        self.cli("begin","--goal","Fix typo")
        cmd = ("cue","scan","--path","db/migrations/step.php")
        rows = self.cli(*cmd)["instructionCues"]
        self.assertEqual([r["expandRef"] for r in rows],["instruction:database","knowledge:D-SQL"])
        ref = rows[1]["revisionRef"]
        self.assertIn("native updater",self.cli("context","expand",ref)["record"]["statement"])
        self.assertEqual(len(self.cli(*cmd)["instructionCues"]),1)
        self.cli("cue","feedback",ref,"used")
        events = self.cli("cue","report")["history"]["events"][ref]
        self.assertEqual(events, {"offered":1,"expanded":1,"used":1})
        md.write_text(md.read_text()+"New condition.\n")
        self.assertNotEqual(self.cli(*cmd)["instructionCues"][1]["revisionRef"],ref)
        md.write_text(md.read_text().replace("conditional","mandatory"))
        self.assertFalse(read_inventory(self.root,["rules.md"]).validation["ok"])

    def test_expired_deferral_and_missing_checkout(self):
        target = ("v2", self.target)
        with patch("agent_devtools.cues.datetime") as clock:
            from datetime import datetime, timezone
            clock.now.return_value = datetime(2020,1,1,tzinfo=timezone.utc)
            cues.decide("v2", cues.INIT, "deferred", reconsider="2020-02-01")
        self.assertEqual(cues.opportunities(self.root,set(),{},explicit=target)["opportunities"][0]["opportunity"], cues.INIT)
        with self.assertRaises(ValueError):
            cues.opportunities(self.root,set(),{},explicit=("v2", self.root/"missing"))

    def test_older_runtime_is_observed_without_import(self):
        runtime = self.target/"devtools/agent"
        (runtime/"agent_devtools").mkdir(parents=True)
        (runtime/"agent.py").write_text("raise RuntimeError")
        (runtime/"agent_devtools/__init__.py").write_text('__version__ = "0.1.0"\nraise RuntimeError')
        result = self.cli("cue","scan","--project","v2",str(self.target))
        self.assertEqual(result["opportunities"][0]["opportunity"], "project.update")
        self.assertEqual(result["opportunities"][0]["level"], "confirm")
        self.assertFalse((runtime/"agent_devtools/__pycache__").exists())
