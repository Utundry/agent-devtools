import copy
import json
import unittest

from agent_devtools.core.result_view import check_result, suite_lines
from agent_devtools.operations import compact


def scenarios():
    base = dict(status="PASS", runDirectory="/fixture/R1", checks={
        f"suite{i}": dict(status="pass", cache=dict(status="miss"),
                          taskReuseDiagnostic=dict(reason="key-changed", changed=["inputs"]))
        for i in range(8)})
    yield "success", base
    for name, change in (
        ("failure", dict(status="FAIL", message="expected 3, got 6")),
        ("running", dict(status="RUNNING", currentStage="suite2")),
        ("partial", dict(status="PARTIAL", resumable=True)),
        ("stale", dict(status="STALE", message="source changed")),
        ("blocked", dict(status="BLOCKED", message="user approval required")),
    ):
        row = copy.deepcopy(base)
        row.update(change)
        yield name, row
    for name, update in (
        ("task-reuse", dict(taskReuse={"source":"R0"})),
        ("cross-task", dict(crossTaskReuse={"source":"R0"})),
        ("nested", dict(nestedReuse={"parent":"parent-suite"})),
        ("nested-fallback", dict(nestedFallback={"reason":"scope changed"})),
        ("warning", dict(diagnostics=["review manually"])),
        ("missing", dict(status="not-run", log="/fixture/log")),
    ):
        row = copy.deepcopy(base)
        row["checks"]["suite0"].update(update)
        yield name, row


class ResultViewTests(unittest.TestCase):
    def test_twelve_contract_scenarios_preserve_state_and_evidence(self):
        rows = list(scenarios())
        self.assertEqual(len(rows), 12)
        for name, report in rows:
            with self.subTest(name=name):
                before = copy.deepcopy(report)
                view = compact("check_run", report)
                self.assertEqual(view["status"], report["status"])
                self.assertEqual(view["runDirectory"], report["runDirectory"])
                if report.get("message"):
                    self.assertEqual(view["message"], report["message"])
                for key in ("taskReuse", "crossTaskReuse", "nestedReuse", "nestedFallback",
                            "taskReuseDiagnostic", "diagnostics", "log"):
                    if key in report["checks"]["suite0"]:
                        self.assertEqual(view["checks"]["suite0"][key], report["checks"]["suite0"][key])
                self.assertEqual(before, report)
                text = "\n".join(suite_lines(report, report["checks"]))
                for suite in report["checks"]:
                    self.assertIn(suite, text)
                if report["status"] != "PASS":
                    self.assertEqual(len(suite_lines(report, report["checks"])), 8)

    def test_success_grouping_saves_output_without_new_call(self):
        report = next(scenarios())[1]
        baseline = "\n".join(suite_lines(report, report["checks"], compact=False))
        candidate = "\n".join(suite_lines(report, report["checks"]))
        self.assertLess(len(candidate), len(baseline)*.5)
        self.assertEqual(len(suite_lines(report, report["checks"], compact=False)), 8)
        self.assertEqual(len(suite_lines(report, report["checks"])), 1)

    def test_reuse_provenance_kept_separate(self):
        for name, report in scenarios():
            if name in ("task-reuse", "cross-task", "nested", "nested-fallback", "warning"):
                self.assertEqual(len(suite_lines(report, report["checks"])), 2, name)

    def test_continuation_retains_recorded_constraints_decisions_and_next_action(self):
        payload = dict(status="active", goal="Fix stock", summary="Examined reservation",
                       nextAction="Read D-STOCK before changing quantity",
                       constraints=["Count quantity once"], decisions=["Use existing ledger"],
                       openQuestions=["Which event commits reservation?"], blockers=["Await scope decision"],
                       definitionOfDone=["Single-count regression test"], evidence=["R1"],
                       completionVerification=dict(action="reused", sourceReport="/fixture/R1", coveredSuites=["stock"]),
                       verification=dict(running=False, count=1), requirements=["Preserve compatibility"])
        result = compact("task_report", payload)
        for key in ("goal", "summary", "nextAction", "constraints", "decisions", "openQuestions",
                    "blockers", "definitionOfDone", "evidence", "requirements"):
            self.assertEqual(result[key], payload[key])
        self.assertEqual(result["verification"]["sourceReport"], "/fixture/R1")
        self.assertNotIn("PASS", json.dumps(result))
