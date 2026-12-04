from __future__ import annotations

import copy
import json
import sqlite3
import unittest

from agent_devtools.work.context_accounting import account_projection, accounting_status, record_accounting
from agent_devtools.work.projection_delta import fingerprint


def projection():
    return {
        "format": "agent-devtools-context-projection", "formatVersion": 1,
        "task": {"taskId": "T1", "currentObjective": "Проверить изменения"},
        "operational": {"stage": "implementation", "nextSafeAction": "Проверить"},
        "stage": "implementation", "budget": 1400,
        "knowledge": [{"id": "K1", "kind": "decision", "subject": "a/b", "mode": "full",
                       "statement": "Утверждение 😀", "scope": ["a"], "score": 42,
                       "reason": ["scope:exact"], "expandRef": "knowledge:K1"}],
        "possiblyRelated": [{"id": "K2", "kind": "finding", "subject": "c", "summary": "Finding"}],
    }


def hashes(p):
    return account_projection(p)["fingerprints"]


class AccountingTests(unittest.TestCase):
    def test_hashes_detect_content_change_with_same_id(self):
        p = projection()
        original = hashes(p)
        p["knowledge"][0]["statement"] += " with an exception"
        h = hashes(p)
        self.assertNotEqual(original["knowledgeContent"], h["knowledgeContent"])
        self.assertNotEqual(original["canonicalProjection"], h["canonicalProjection"])
        self.assertEqual(original["taskState"], h["taskState"])
        self.assertEqual(original["operational"], h["operational"])

    def test_task_and_operational_change_independently(self):
        p = projection(); h = hashes(p)
        p["task"]["findings"] = ["New fact"]
        h2 = hashes(p)
        self.assertNotEqual(h["taskState"], h2["taskState"])
        self.assertEqual(h["knowledgeContent"], h2["knowledgeContent"])
        self.assertEqual(h["operational"], h2["operational"])
        p["operational"]["nextSafeAction"] = "Obtain evidence"
        h3 = hashes(p)
        self.assertNotEqual(h2["operational"], h3["operational"])
        self.assertEqual(h2["taskState"], h3["taskState"])
        self.assertEqual(h2["knowledgeContent"], h3["knowledgeContent"])

    def test_diagnostics_do_not_change_knowledge_but_change_canonical_body(self):
        p = projection(); h = hashes(p)
        p["knowledge"][0].update(score=99, reason=["another reason"], expandRef="alias:K1")
        h2 = hashes(p)
        self.assertEqual(h["knowledgeContent"], h2["knowledgeContent"])
        self.assertNotEqual(h["canonicalProjection"], h2["canonicalProjection"])
        p["knowledge"][0]["confidence"] = "high"
        self.assertNotEqual(h2["knowledgeContent"], hashes(p)["knowledgeContent"])

    def test_order_and_channel_are_part_of_visible_knowledge(self):
        p = projection()
        p["knowledge"].append({"id": "K3", "statement": "B"})
        h = hashes(p)
        p["knowledge"].reverse()
        h2 = hashes(p)
        self.assertNotEqual(h["knowledgeContent"], h2["knowledgeContent"])
        p["possiblyRelated"].append(p["knowledge"].pop())
        self.assertNotEqual(h2["knowledgeContent"], hashes(p)["knowledgeContent"])

    def test_receipt_excluded_only_from_canonical_accounting(self):
        p = projection(); h = hashes(p)
        exact = fingerprint(p)
        p["efficiency"] = {"projectionId": "random"}
        p["runtimeWarnings"] = ["diagnostic"]
        self.assertEqual(h, hashes(p))
        self.assertNotEqual(exact, fingerprint(p))
        self.assertEqual(h["canonicalProjection"], exact)

    def test_partition_adds_up_for_unicode_and_no_mutation(self):
        p = projection(); snapshot = copy.deepcopy(p)
        v = account_projection(p)["volumes"]
        raw = json.dumps(p, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.assertEqual(len(raw), v["total"]["characters"])
        self.assertEqual(len(raw.encode("utf-8")), v["total"]["utf8Bytes"])
        self.assertGreater(v["total"]["utf8Bytes"], v["total"]["characters"])
        for metric in ("characters", "utf8Bytes"):
            self.assertEqual(v["total"][metric], sum(x[metric] for k, x in v.items() if k != "total"))
        self.assertEqual((len(raw)+3)//4, v["total"]["estimatedTokens"])
        self.assertEqual(snapshot, p)

    def test_empty_knowledge_has_zero_content_cost(self):
        p = projection(); p["knowledge"] = []; p["possiblyRelated"] = []
        self.assertEqual({"characters": 0, "utf8Bytes": 0, "estimatedTokens": 0},
                         account_projection(p)["volumes"]["knowledge"])


class AccountingStorageTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE context_projections (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                          "projection_id TEXT UNIQUE, task_id TEXT NOT NULL)")

    def add(self, ident, p=None, task="T1"):
        with self.conn:
            self.conn.execute("INSERT INTO context_projections(projection_id,task_id) VALUES (?,?)", (ident, task))
            if p is not None:
                return record_accounting(self.conn, projection_id=ident, task_id=task,
                                         accounting=account_projection(p))

    def status(self, task="T1"):
        count = self.conn.execute("SELECT count(*) FROM context_projections WHERE task_id=?", (task,)).fetchone()[0]
        return accounting_status(self.conn, task_id=task, projections=count)

    def test_legacy_db_read_only_and_first_measurement(self):
        self.add("legacy")
        before = self.conn.total_changes
        status = self.status()
        self.assertEqual(0, status["measuredProjections"])
        self.assertEqual(1, status["unmeasuredProjections"])
        self.assertEqual(before, self.conn.total_changes)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='context_projection_accounting'").fetchone())
        self.assertFalse(any(self.add("first", projection()).values()))
        self.assertTrue(all(self.add("second", projection()).values()))
        status = self.status()
        self.assertEqual(2, status["measuredProjections"])
        self.assertEqual(1, status["unmeasuredProjections"])
        self.assertEqual(1, status["repeatCounts"]["knowledgeContent"])
        self.assertIsNone(status["actualModelTokens"])
        self.assertEqual(2*account_projection(projection())["volumes"]["total"]["utf8Bytes"],
                         status["volumes"]["total"]["utf8Bytes"])

    def test_no_repeat_across_legacy_gap_or_task_boundary(self):
        self.add("first", projection())
        self.add("older-runtime")
        self.assertFalse(any(self.add("after-gap", projection()).values()))
        self.assertFalse(any(self.add("other", projection(), task="T2").values()))
        self.assertEqual(0, self.status("T2")["repeatCounts"]["knowledgeContent"])

    def test_task_changes_but_knowledge_repeat_measured(self):
        p = projection(); self.add("first", p)
        p["task"]["findings"] = ["new"]
        result = self.add("second", p)
        self.assertTrue(result["knowledgeContent"])
        self.assertFalse(result["taskState"])
        self.assertFalse(result["canonicalProjection"])

    def test_bad_accounting_row_is_not_reported_as_measurement(self):
        self.add("first", projection())
        self.conn.execute("UPDATE context_projection_accounting SET volumes_json='{}'")
        self.assertEqual(0, self.status()["measuredProjections"])
        self.assertEqual(1, self.status()["unmeasuredProjections"])

    def test_transaction_rolls_back_both_rows(self):
        with self.assertRaises(RuntimeError):
            with self.conn:
                self.conn.execute("INSERT INTO context_projections(projection_id,task_id) VALUES ('failed','T1')")
                record_accounting(self.conn, projection_id="failed", task_id="T1",
                                  accounting=account_projection(projection()))
                raise RuntimeError("simulate downstream telemetry failure")
        self.assertEqual(0, self.status()["measuredProjections"])
        self.assertEqual(0, self.status()["unmeasuredProjections"])


if __name__ == "__main__":
    unittest.main()
