from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from scripts.compare_agent_runs import compare, collect_cli, digest, schedule


def plan():
    return {
        "format": "agent-devtools-abc-plan", "formatVersion": 1,
        "arms": {"A": None, "B": "0.16.49", "C": "0.16.56"},
        "model": {"id": "fixture-model", "effort": "fixed"},
        "environment": {"tools": "fixed"}, "budget": {"maxCalls": 100},
        "measurementProtocol": {"observer": "fixture-v1"}, "repetitions": 2,
        "cases": [{"id": "case-1", "sourceSha256": "1" * 64,
                   "knowledgeSha256": "2" * 64, "taskSha256": "3" * 64,
                   "acceptanceSha256": "4" * 64, "criteria": ["tests", "invariant"]}],
    }


def measurement(value, kind="platform", source="fixture-counter"):
    return {"value": value, "kind": kind, "source": source, "evidence": "fixture"}


def runs(p):
    return [{**row, "planFingerprint": digest(p), "caseFingerprint": digest(p["cases"][0]),
             "sessionId": f"session-{i}", "isolationConfirmed": True, "status": "completed",
             "artifactEvidence": "fixture-artifact", "acceptance": {k: {"status": "pass", "evidence": "fixture"}
                  for k in p["cases"][0]["criteria"]},
             "metrics": {"modelInputTokens": measurement({"A": 1000, "B": 800, "C": 400}[row["arm"]]),
                         "toolCalls": measurement(10, "observer")}}
            for i, row in enumerate(schedule(p))]


class BenchmarkTests(unittest.TestCase):
    def test_schedule_balances_all_six_orders(self):
        p = plan(); p["repetitions"] = 6
        rows = schedule(p)
        self.assertEqual(18, len(rows))
        self.assertEqual(6, len({tuple(r["arm"] for r in rows[i:i+3]) for i in range(0, 18, 3)}))

    def test_paired_results(self):
        p = plan(); result = compare(p, runs(p))
        self.assertEqual("evaluated", result["status"])
        self.assertEqual(-60, result["comparisons"]["C-vs-A"]["metrics"]["modelInputTokens"]["medianChangePercent"])
        self.assertEqual(-50, result["comparisons"]["C-vs-B"]["metrics"]["modelInputTokens"]["medianChangePercent"])
        self.assertEqual(2, result["quality"]["C"]["accepted"])

    def test_missing_run_and_missing_metrics_are_not_zero(self):
        p = plan(); rows = runs(p); rows.pop()
        for r in rows:
            r["metrics"].pop("modelInputTokens")
        result = compare(p, rows)
        self.assertEqual("incomplete", result["status"])
        self.assertEqual(1, len(result["missingRuns"]))
        m = result["comparisons"]["C-vs-A"]["metrics"]["modelInputTokens"]
        self.assertEqual(0, m["comparablePairs"])
        self.assertIsNone(m["medianChangePercent"])

    def test_quality_failure_cannot_create_savings(self):
        p = plan(); rows = runs(p)
        bad = next(r for r in rows if r["arm"] == "C")
        bad["acceptance"]["invariant"]["status"] = "fail"
        bad["metrics"]["modelInputTokens"]["value"] = 0
        result = compare(p, rows)
        self.assertEqual("quality-regression", result["status"])
        for c in result["comparisons"].values():
            self.assertEqual(1, c["candidateRegressions"])
            self.assertEqual(1, c["metrics"]["modelInputTokens"]["comparablePairs"])

    def test_all_failed_is_not_evaluated(self):
        p = plan(); rows = runs(p)
        for row in rows:
            row["status"] = "blocked"
        self.assertEqual("quality-unmet", compare(p, rows)["status"])

    def test_zero_baseline_absolute_only(self):
        p = plan(); rows = runs(p)
        for r in rows:
            r["metrics"]["toolCalls"]["value"] = 0 if r["arm"] == "B" else 2
        m = compare(p, rows)["comparisons"]["C-vs-B"]["metrics"]["toolCalls"]
        self.assertEqual(2, m["medianChange"])
        self.assertEqual(0, m["relativePairs"])
        self.assertIsNone(m["medianChangePercent"])

    def test_incompatible_source_not_compared(self):
        p = plan(); rows = runs(p)
        for r in rows:
            if r["arm"] == "C":
                r["metrics"]["modelInputTokens"]["source"] = "other-counter"
        m = compare(p, rows)["comparisons"]["C-vs-B"]["metrics"]["modelInputTokens"]
        self.assertEqual(0, m["comparablePairs"])
        self.assertEqual(2, m["missingOrIncompatiblePairs"])

    def test_invalid_identity_is_rejected(self):
        p = plan(); rows = runs(p)
        for key, value in (("runtimeVersion", "latest"), ("planFingerprint", "other"),
                           ("caseFingerprint", "other"), ("isolationConfirmed", False),
                           ("sessionId", rows[1]["sessionId"]), ("repetition", True)):
            with self.subTest(key=key):
                wrong = copy.deepcopy(rows); wrong[0][key] = value
                with self.assertRaises(ValueError):
                    compare(p, wrong)
        with self.assertRaises(ValueError):
            compare(p, rows + rows[:1])

    def test_estimates_and_invalid_numbers_rejected(self):
        p = plan(); rows = runs(p)
        for value in (measurement(100, "estimate"), measurement(-1), measurement(True), measurement(1.5)):
            with self.subTest(value=value):
                wrong = copy.deepcopy(rows); wrong[0]["metrics"]["modelInputTokens"] = value
                with self.assertRaises(ValueError):
                    compare(p, wrong)

    def test_acceptance_evidence_required(self):
        p = plan(); rows = runs(p); rows[0]["acceptance"].pop("tests")
        with self.assertRaises(ValueError):
            compare(p, rows)

    def test_cli_log_supports_legacy_missing_stderr(self):
        row = {"format": "agent-devtools-cli-overhead", "formatVersion": 1,
               "toolVersion": "0.16.49", "stdoutBytes": 100, "durationMs": 5.2}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cli.jsonl"
            path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
            result = collect_cli(path, "0.16.49")
            self.assertEqual(2, result["cliCalls"]["value"])
            self.assertEqual(200, result["cliStdoutBytes"]["value"])
            self.assertIsNone(result["cliStderrBytes"])
            self.assertNotIn("modelInputTokens", result)
            with self.assertRaises(ValueError):
                collect_cli(path, "0.16.55")

    def test_no_cli_metrics_for_A(self):
        p = plan(); rows = runs(p)
        next(r for r in rows if r["arm"] == "A")["metrics"]["cliCalls"] = measurement(0, "devtools-cli-log")
        with self.assertRaises(ValueError):
            compare(p, rows)


if __name__ == "__main__":
    unittest.main()
