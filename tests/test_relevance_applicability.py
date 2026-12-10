from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools.check.policy import load_policy
from agent_devtools.work.cli import configure_begin_parser, main_begin
from agent_devtools.work.context_accounting import account_projection
from agent_devtools.work.context_projection import prepare_context, last_projection_path
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
from agent_devtools.work.state import start_task, align_task

ROOT = Path(__file__).resolve().parents[1]


class ApplicabilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        environment = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        environment.start()
        self.addCleanup(environment.stop)
        self.config = {"version": 1, "work": {"profile": "research"},
                       "runtimeUpdate": {"mode": "off"},
                       "check": {"policy": "agent-check.policy.json", "suiteOrder": ["tests"],
                                 "commands": {"tests": {"argv": ["{python}", "-V"]}}}}
        self.policy = {
            "format": "agent-devtools-check-policy", "formatVersion": 1,
            "features": {"materializer": {"affects": ["expressions"]},
                         "units": {"affects": []}, "expressions": {"affects": []},
                         "inventory": {"affects": []}},
            "sources": [{"patterns": ["src/**"], "impact": ["materializer"]}],
            "suites": {"tests": {"impact": ["materializer", "units", "expressions", "inventory"]}},
            "profiles": {"affected": {"selection": "affected", "suites": ["tests"]}},
            "knowledgeRelevance": {"version": 1, "scopeMap": {
                "geometry/materialization": ["materializer", "units"],
                "geometry/units": ["units"], "geometry/expressions": ["expressions"],
                "inventory": ["inventory"],
            }, "selectionMode": "applicable"},
        }
        self.write_config()
        self.write_policy()

    def write_config(self):
        (self.root / "agent-tools.json").write_text(json.dumps(self.config), encoding="utf-8")

    def write_policy(self):
        (self.root / "agent-check.policy.json").write_text(json.dumps(self.policy), encoding="utf-8")

    def record(self, ident, subject, text, *, kind="decision", scope=(),
               lifecycle="active", supersedes=(), source=True, compact=None):
        record = {
            "format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
            "id": ident, "kind": kind, "subject": subject, "statement": text,
            "status": "open" if kind == "finding" else "active", "lifecycleStatus": lifecycle,
            "scope": list(scope), "supersedes": list(supersedes),
            "anchors": [], "sourceRefs": [], "evidenceRefs": [], "changedFiles": [],
            "sourceSession": {"taskId": "old-task", "taskGoal": "Investigate a different problem"} if source else {},
            "createdAtUtc": "2026-10-19T00:00:00Z", "updatedAtUtc": "2026-10-19T00:00:00Z",
        }
        if compact is not None:
            record["compactKnowledge"] = compact
        path = self.root / ".agent-knowledge" / (kind + "s") / (ident + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")

    def task(self, goal="Construct analytical arcs", scope=("geometry/materialization",)):
        start_task(self.root, goal=goal, scope=list(scope))
        align_task(self.root, no_material_gaps=True, resolution="ready")

    def projection(self, **kw):
        return prepare_context(self.root, stage="orient", **kw)

    @staticmethod
    def ids(result, section="knowledge"):
        return {row["id"] for row in result.get(section, [])}

    def begin(self, *argv):
        parser = argparse.ArgumentParser()
        configure_begin_parser(parser)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(0, main_begin(self.root, parser.parse_args(list(argv))))
        return stdout.getvalue()

    def test_mask_admits_lexically_absent_record_and_keeps_check_selection(self):
        self.task()
        self.record("units", "geometry/units", "Все физические значения хранятся в миллиметрах.")
        self.policy["knowledgeRelevance"]["selectionMode"] = "shadow"
        self.write_policy()
        before_plan = load_policy(self.root / "agent-check.policy.json").plan("affected", ["src/a.js"]).to_dict()
        before = self.projection()
        self.assertNotIn("units", self.ids(before))
        self.policy["knowledgeRelevance"]["selectionMode"] = "applicable"
        self.write_policy()
        after = self.projection()
        self.assertIn("units", self.ids(after))
        self.assertIn("applicability:direct", after["knowledge"][0]["reason"])
        self.assertEqual("full", after["knowledge"][0]["mode"])
        self.assertEqual(before_plan, load_policy(self.root / "agent-check.policy.json").plan("affected", ["src/a.js"]).to_dict())
        report = json.loads(last_projection_path(self.root).with_name("last-relevance-shadow.json").read_text())
        self.assertEqual(["units"], report["addedSelectedIds"])
        self.assertIn("units", report["additionalComponentMatchIds"])
        self.assertEqual(0, report["legacyCandidateCount"])
        self.assertEqual("applicable", report["selectionMode"])

    def test_scope_and_language_independent_of_provenance(self):
        self.task()
        self.record("units", "geometry/units", "Use canonical physical units.")
        for query in ("Construct analytical arcs", "Создать параметрические детали", "构建圆弧"):
            with self.subTest(query=query):
                self.assertIn("units", self.ids(self.projection(task=query)))

    def test_global_indirect_unknown_and_disjoint_lexical_candidates(self):
        self.task()
        self.record("global", "architecture", "No application mutation during read-only operations.", scope=("global",))
        self.record("related", "geometry/expressions", "Единый вычислитель.", kind="finding")
        self.record("unknown", "unmapped", "Construct analytical arcs by explicit rules.", kind="finding", source=False)
        self.record("disjoint", "inventory/stock", "Construct analytical arcs for stock shapes.", kind="finding", source=False)
        self.record("unrelated", "inventory/purchase", "Invoices require external references.")
        result = self.projection(dedup_threshold=1)
        self.assertTrue({"global", "unknown", "disjoint"} <= self.ids(result))
        self.assertIn("related", self.ids(result, "possiblyRelated"))
        self.assertNotIn("unrelated", self.ids(result) | self.ids(result, "possiblyRelated"))
        self.assertTrue(self.ids(result).isdisjoint(self.ids(result, "possiblyRelated")))

    def test_active_lifecycle_only_and_no_dedup_of_direct_constraints(self):
        self.task()
        self.record("old", "geometry/units", "Use centimetres.")
        self.record("new", "geometry/units", "Use millimetres.", supersedes=("old",))
        self.record("other", "geometry/units/serialization", "Use millimetres for serialization.", kind="requirement")
        self.record("rejected", "geometry/units", "Use inches.", lifecycle="rejected")
        self.record("historical", "geometry/units", "Use feet.", lifecycle="historical")
        result = self.projection(dedup_threshold=0)
        self.assertEqual({"new", "other"}, self.ids(result))
        self.assertEqual(3, result["omitted"]["lifecycle"])

    def test_budget_reserves_direct_constraint_cues_and_qualifiers(self):
        self.task()
        for ident in ("a", "b"):
            self.record(ident, "geometry/units/" + ident, "Detailed contract " * 100,
                        compact={"summary": "Preserve exact unit semantics " + ident,
                                 "constraints": ["No silent conversion"], "exceptions": ["Explicit conversion only"]})
        result = self.projection(budget=330)
        self.assertEqual({"a", "b"}, self.ids(result))
        self.assertLessEqual(result["estimatedTokens"], 330)
        for row in result["knowledge"]:
            self.assertEqual("cue", row["mode"])
            self.assertEqual(["No silent conversion"], row["constraints"])
            self.assertEqual(["Explicit conversion only"], row["exceptions"])
            self.assertEqual("authored", row["summarySource"])

    def test_corroborated_composite_subject_is_not_blocked_by_source_goal(self):
        self.task("Проверить ошибку supersession после обновления Agent DevTools runtime", scope=())
        self.record("fix", "agent-devtools/semantic-closeout-supersession",
                    "Agent DevTools runtime: ошибка после обновления воспроизводилась в checkpoint.", kind="finding")
        self.record("weak", "different/other", "Agent DevTools runtime после обновления.", kind="finding")
        result = self.projection()
        self.assertIn("fix", self.ids(result))
        self.assertNotIn("weak", self.ids(result))
        self.assertIn("subject:corroborated:supersession", result["knowledge"][0]["reason"])

    def test_begin_delivers_primary_and_related_content_in_both_modes(self):
        self.record("units", "geometry/units", "Use canonical physical units.")
        self.record("related", "geometry/expressions", "Use a single evaluator.", kind="finding")
        first = self.begin("--goal", "Construct arcs", "--scope", "geometry/materialization")
        self.assertIn("Use canonical physical units.", first)
        self.assertIn("Use a single evaluator.", first)
        self.config["ui"] = {"verbosity": "verbose"}
        self.write_config()
        self.assertIn("Use canonical physical units.", self.begin())
        self.assertNotIn("Use canonical physical units.", self.begin("--no-context"))

    def test_empty_entry_catalogue_is_labeled_bounded_and_current_only(self):
        self.record("units", "geometry/units", "Use millimetres. sourceUnit is metadata and never scales physical values.")
        self.record("old", "geometry/units", "Use centimetres.", lifecycle="historical")
        output = self.begin("--goal", "Completely different goal")
        self.assertIn("active catalogue (applicability not established)", output)
        self.assertIn("sourceUnit is metadata and never scales physical values", output)
        self.assertNotIn("Use centimetres.", output)
        p = json.loads(last_projection_path(self.root).read_text())
        self.assertEqual(0, p["selectedRecords"])
        self.assertEqual({"units"}, self.ids(p, "entryCatalogue"))
        self.assertLessEqual(p["entryCatalogueEstimatedTokens"], p["budget"])
        self.assertNotIn("entryCatalogue", self.projection())
        output = json.loads(self.begin("--json"))
        self.assertEqual({"units"}, self.ids(output["contextProjection"], "entryCatalogue"))
        self.assertGreater(account_projection(p)["volumes"]["knowledge"]["characters"], 0)

    def test_large_unclassified_corpus_is_not_dumped(self):
        for i in range(13):
            self.record(str(i), "unmapped/" + str(i), "Unrelated item " + str(i))
        output = self.begin("--goal", "Completely different goal")
        self.assertNotIn("active catalogue (applicability not established)", output)
        self.assertIn("13 active record(s) did not match", output)

    def test_help_exit_code_is_measured_as_success(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        for argv, expected in ((["--help"], 0), (["not-a-command"], 2)):
            result = subprocess.run([sys.executable, str(ROOT / "agent.py"), *argv], cwd=self.root,
                                    env=env, capture_output=True, timeout=30)
            self.assertEqual(expected, result.returncode, result.stderr.decode(errors="replace"))
        rows = [json.loads(row) for row in (self.root / ".agent-work/cli-overhead.jsonl").read_text().splitlines()]
        self.assertEqual([0, 2], [r["exitCode"] for r in rows])


if __name__ == "__main__":
    unittest.main()
