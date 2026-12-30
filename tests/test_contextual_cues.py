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
        args = list(args)
        args.insert(args.index("--") if "--" in args else len(args), "--json")
        result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1]/"agent.py"),
                                 *args], cwd=self.root, capture_output=True, text=True)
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

    def test_domain_routing_and_impact_links(self):
        config = {"version": 1, "knowledgeSources": {"markdown": {"include": ["rules.md"]}},
                  "languageProfile": {"primary": "ru", "languages": ["ru", "en"], "overrides": {
                      "lexicalAliases": {"advance": ["зачёт аванса", "advance offset"]}}},
                  "check": {"policy": "policy.json", "suiteOrder": ["ledger", "ui", "other"],
                            "commands": {name: {"argv": ["never-run"], "inputs": inputs} for name, inputs in
                                         [("ledger", ["src/ledger.js"]), ("ui", ["tests/test_finance.js"]),
                                          ("other", ["other/**"])]}}}
        policy = {"format": "agent-devtools-check-policy", "formatVersion": 1,
                  "features": {"payments": {"affects": ["ledger"]}, "ledger": {"affects": []},
                               "ui": {"affects": []}, "other": {"affects": []}},
                  "sources": [{"patterns": ["src/**"], "impact": ["payments"]}],
                  "suites": {k: {"impact": [k]} for k in ("ledger", "ui", "other")},
                  "profiles": {"affected": {"selection": "affected", "suites": ["ledger", "ui", "other"]}}}
        (self.root / "agent-tools.json").write_text(json.dumps(config))
        (self.root / "policy.json").write_text(json.dumps(policy))
        for rel in ("src/ledger.js", "tests/test_finance.js"):
            path = self.root / rel
            path.parent.mkdir()
            path.write_text("throw Error('must never run')")
        meta = {"id": "D-ADV", "kind": "decision", "status": "active", "subject": "project.finance.invoice",
                "anchors": ["src/ledger.js"], "cue": {"when": ["domain.finance"], "level": "conditional"}}
        (self.root / "rules.md").write_text("# Advance\n<!-- knowledge: " + json.dumps(meta) +
                                            " -->\n\nUse the ledger for advance offset.\n")
        begin = self.cli("begin", "--goal", "зачёт аванса")
        self.assertIn("domain.finance", begin["cueReview"]["signals"])
        self.assertIn("knowledge:D-ADV", [r["expandRef"] for r in begin["instructionCues"]])
        row = begin["cueReview"]["domains"][0]
        self.assertEqual(row["domain"], "finance")
        links = {r["suite"]: r for r in row["checks"]}
        self.assertEqual({"ledger", "ui"}, set(links))
        self.assertEqual("impact", links["ledger"]["basis"])
        self.assertEqual("src/ledger.js", links["ledger"]["path"])
        self.assertEqual("input-name", links["ui"]["basis"])
        self.assertEqual(["tests/test_finance.js"], row["scenarioPaths"])
        self.assertNotIn("scenarioReview", begin["cueReview"])
        test = self.root / "tests/test_finance.js"
        test.write_text("// ignored()\nawait js('issueInvoice()');\nassert.equal(balance(), 5);\nissueInvoice()")
        scan = self.cli("cue", "scan", "--goal", "advance offset", "--scenarios")
        review = scan["scenarioReview"]
        self.assertFalse(review["coverageInferred"])
        self.assertFalse(review["executionInferred"])
        file, = review["files"]
        self.assertEqual(["ui"], file["inputOf"])
        self.assertEqual(["js", "issueInvoice", "balance"], [c["name"] for c in file["calls"]])
        self.assertEqual([{"name": "assert.equal", "line": 3}], file["assertions"])
        test.write_bytes(b"binary\0skip()")
        link = test.with_name("test_link.js")
        if os.name != "nt":
            link.symlink_to(self.root / "src/ledger.js")
            self.addCleanup(link.unlink)
        empty = self.cli("cue", "scan", "--scenarios", "--path", "tests/test_finance.js",
                         "--path", "tests/test_link.js", "--path", "../tests/test_skip.js")
        self.assertEqual([], empty["scenarioReview"]["files"])
        self.assertEqual(row, self.cli("cue", "scan", "--goal", "advance offset")["domains"][0])
        self.assertFalse(self.cli("cue", "scan", "--goal", "rename button").get("domains"))
        self.assertNotIn("domains", self.cli("begin", "--no-context")["cueReview"])

    def test_evidence_labels_are_not_acceptance(self):
        self.cli("begin", "--goal", "Test the invoice", "--no-context")
        self.cli("verify", "record", "--label", "read-code", "--status", "pass",
                 "--evidence-type", "static", "--evidence", "app.js")
        self.cli("verify", "record", "--label", "browser check", "--status", "pass",
                 "--external-tool", "test-browser", "--summary", "DOM activation only",
                 "--evidence", "observation", "--evidence-type", "browser", "--evidence-type", "dom-event")
        self.cli("verify", "run", "--label", "browser-name-only", "--", sys.executable, "-c", "pass")
        report = self.cli("work", "report")
        review = report["evidenceReview"]
        self.assertFalse(review["coverageInferred"])
        self.assertFalse(review["acceptanceInferred"])
        self.assertIsNone(report["completionReview"])
        entries = review["entries"]
        self.assertEqual(["static"], entries[0]["types"])
        self.assertEqual(["browser", "dom-event"], entries[1]["types"])
        self.assertEqual("attested", entries[1]["source"])
        self.assertEqual("executed", entries[2]["execution"])
        self.assertEqual([], entries[2]["types"])

    def test_knowledge_access_is_not_use(self):
        (self.root / "agent-tools.json").write_text(json.dumps({
            "version": 1, "knowledgeSources": {"markdown": {"include": ["rules.md"]}}}))
        meta = dict(id="D-READ", kind="decision", status="active", subject="storage",
                    anchors=["store.py#symbol:save"])
        (self.root / "store.py").write_text("def save(): pass")
        (self.root / "rules.md").write_text("# Storage\n<!-- knowledge: " + json.dumps(meta) +
                                            " -->\n\nRetain revisions.")
        complete = ["work", "complete", "--no-change", "--knowledge-review", "unchanged",
                    "--acceptance-review", "not-applicable", "--review-note", "Inspect only"]
        self.cli("begin", "--goal", "Inspect storage")
        self.cli("expand", "D-READ")
        self.cli("context", "expand", "knowledge:D-READ")
        self.cli("read", "--knowledge", "D-READ")
        self.cli("context", "read", "--knowledge", "D-READ")
        ref = self.cli("expand", "instruction:docs")["reference"]
        self.cli("expand", "instruction:docs", "--seen", ref)
        self.cli("expand", "instruction:docs", "instruction:knowledge")
        report = self.cli(*complete)["retrievalReview"]
        self.assertEqual((1, 1, 0), (report["expanded"], report["implementationRead"], report["explicitlyUsed"]))
        self.assertFalse(report["useInferred"])
        metrics = report["cliBeforeCompletion"]
        self.assertEqual(8, metrics["calls"])
        self.assertEqual(metrics["calls"], sum(r["calls"] for r in metrics["byCommand"].values()))
        self.assertEqual(metrics["outputEstimatedTokens"], sum(r["estimatedTokens"] for r in metrics["byCommand"].values()))
        self.assertEqual(3, metrics["instructionDeliveries"])
        self.assertEqual(1, metrics["repeatInstructionDeliveries"])
        self.assertGreater(metrics["instructionOutputEstimatedTokens"], 0)
        self.assertGreater(report["cliBeforeCompletion"]["outputEstimatedTokens"], 0)
        self.assertEqual(report, self.cli("work", "report")["retrievalReview"])
        self.cli("begin", "--goal", "Review more")
        self.cli("read", "store.py::save")
        report = self.cli(*complete)["retrievalReview"]
        self.assertEqual((0, 0), (report["expanded"], report["implementationRead"]))

    def test_retrieval_review_at_completion(self):
        (self.root / "agent-tools.json").write_text(json.dumps({
            "version": 1, "languageProfile": {"primary": "en", "languages": ["en"]}, "knowledgeSources": {"markdown": {"include": ["rules.md"]}}}))
        meta = {"id": "D-HIDDEN", "kind": "decision", "status": "active", "subject": "project.money.ledger"}
        (self.root / "rules.md").write_text("# Ledger\n<!-- knowledge: " + json.dumps(meta) +
                                            " -->\n\nRetain ledger offsets.\n\n# Button\n<!-- knowledge: " +
                                            json.dumps(dict(meta, id="D-BUTTON", subject="project.ui.button")) +
                                            " -->\n\nRename button labels consistently.\n")
        complete = ["work", "complete", "--no-change", "--knowledge-review", "unchanged",
                    "--acceptance-review", "not-applicable", "--review-note", "Read existing rule",
                    "--used-knowledge", "knowledge:D-HIDDEN", "--used-knowledge", "D-HIDDEN"]
        self.cli("begin", "--goal", "Rename button")
        self.cli("cue", "scan", "--goal", "ledger offsets")
        self.cli("begin")
        report = self.cli(*complete)["retrievalReview"]
        self.assertEqual(1, report["explicitlyUsed"])
        self.assertEqual(["D-HIDDEN"], report["possibleGaps"], report)
        self.assertEqual("not-admitted", report["gapOutcomes"]["D-HIDDEN"])
        self.assertTrue(report["gapLexicalReasons"]["D-HIDDEN"])
        self.assertEqual(report, self.cli("work", "report")["retrievalReview"])
        self.cli("begin", "--goal", "Inspect ledger offsets")
        self.assertFalse(self.cli(*complete)["retrievalReview"]["possibleGaps"])
        self.cli("begin", "--goal", "Inspect labels", "--no-context")
        self.assertEqual("unavailable", self.cli(*complete)["retrievalReview"]["status"])

    def test_affected_records_are_not_use(self):
        from agent_devtools.work.retrieval_review import compare
        saved = {"entryDelivery": {"knowledge": ["A"], "possiblyRelated": ["B"], "entryCatalogue": ["C"]},
                 "maintenanceBaseline": {"links": {k: {"revision": "old"} for k in "ABCDE"}}}
        affected = {"status": "observed", "candidates": [{"knowledgeId": k} for k in "AD"]}
        used = [{"id": k, "revision": "old"} for k in "ABC"] + [{"id": "E", "revision": "new"}]
        report = compare(saved, used, affected)
        self.assertEqual(["D"], report["affectedOutsideDelivery"])
        self.assertEqual(["B", "C"], report["usedOutsidePrimary"])
        self.assertEqual(["E"], report["unassessedUse"])
        self.assertEqual([], report["possibleGaps"])
        self.assertFalse(report["useInferred"])

    def test_confirmed_feedback_orders_only_tied_domains(self):
        (self.root / "agent-tools.json").write_text(json.dumps({
            "version": 1, "knowledgeSources": {"markdown": {"include": ["rules.md"]}}}))
        rules = self.root / "rules.md"
        text = ""
        for key, body in [("alpha", "Use ledger offsets for sales and credits."),
                          ("beta", "Calculate ledger offsets before closing accounts.")]:
            meta = {"id": key, "kind": "decision", "status": "active", "subject": f"project.{key}.ledger"}
            text += f"# {key}\n<!-- knowledge: {json.dumps(meta)} -->\n\n{body}\n\n"
        rules.write_text(text)
        goal = "ledger offsets"
        scan = ["cue", "scan", "--goal", goal]
        complete = ["work", "complete", "--no-change", "--knowledge-review", "unchanged",
                    "--acceptance-review", "not-applicable", "--review-note", "Applied ledger rule"]
        for index in range(3):
            start = self.cli("begin", "--goal", goal)
            rows = start["cueReview"]["domains"]
            self.assertEqual(2, len(rows), rows)
            self.assertFalse(any("feedback" in row for row in rows))
            key = rows[-1]["references"][0]
            self.cli(*complete, "--used-knowledge", key, "--used-knowledge", key)
        baseline = self.cli(*scan, "--no-adaptation")
        adapted = self.cli(*scan)
        self.assertEqual(key, baseline["domains"][-1]["references"][0])
        self.assertEqual(key, adapted["domains"][0]["references"][0])
        self.assertEqual(3, adapted["domains"][0]["feedback"]["tasks"])
        self.assertEqual(baseline["signals"], adapted["signals"])
        rules.write_text(text.replace("offsets", "offsets today"))
        self.assertFalse(any("feedback" in r for r in self.cli(*scan)["domains"]))

    def test_feedback_requires_use_and_distinct_completed_tasks(self):
        from agent_devtools.work.adaptive_ranking import remember, rank
        from agent_devtools.work.projection_delta import fingerprint
        record = {"id": "finance-rule"}
        ref = "knowledge:finance-rule@" + fingerprint(record)
        task = {"goal": "зачёт аванса.", "status": "completed"}
        rows = [{"domain": "sales", "matches": 2}, {"domain": "finance", "matches": 1}]
        groups = {"sales": [], "finance": [record]}
        for key, events in [("a", ["expanded"]), ("b", ["used", "irrelevant"]),
                            ("c", ["used"]), ("c", ["used"]), ("d", ["used"])]:
            task["taskId"] = key
            for event in events:
                cues.event(self.root, ref, event, task)
            remember(self.root, task, [])
        rank(self.root, "проверка аванса", rows, groups)
        self.assertNotIn("feedback", rows[1])
        task["taskId"] = "e"
        cues.event(self.root, ref, "used", task)
        remember(self.root, task, [])
        rank(self.root, "доставка", rows, groups)
        self.assertNotIn("feedback", rows[1])
        rank(self.root, "проверка аванса", rows, groups)
        self.assertEqual(3, rows[1]["feedback"]["tasks"])
        self.assertEqual("аванса", rows[1]["feedback"]["term"])
        self.assertEqual("sales", rows[0]["domain"])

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
