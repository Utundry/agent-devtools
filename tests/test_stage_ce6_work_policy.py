from __future__ import annotations

import unittest
from pathlib import Path

from agent_devtools.check.policy import RESERVED_GLOBAL, RESERVED_UNKNOWN, load_policy

ROOT = Path(__file__).resolve().parents[1]


class WorkPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = load_policy(ROOT / "agent-check.policy.json")

    def test_all_work_modules_are_classified_and_keep_all_suites(self):
        paths = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "agent_devtools/work").rglob("*.py"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path):
                _, by_file = self.policy.classify([path])
                self.assertNotIn(RESERVED_UNKNOWN, by_file[path])
                self.assertNotIn(RESERVED_GLOBAL, by_file[path])
                plan = self.policy.plan("affected", [path])
                self.assertFalse(plan.fallback_full)
                self.assertEqual(["compile", "tests"], sorted(row["id"] for row in plan.selected))

    def test_context_and_verification_have_distinct_direct_scope(self):
        _, by_file = self.policy.classify(["agent_devtools/work/context_projection.py", "agent_devtools/work/verification.py", "agent_devtools/work/knowledge.py"])
        self.assertEqual(("context",), by_file["agent_devtools/work/context_projection.py"])
        self.assertEqual(("check", "core"), by_file["agent_devtools/work/verification.py"])
        self.assertEqual(("core",), by_file["agent_devtools/work/knowledge.py"])

    def test_future_unknown_path_and_policy_change_remain_fail_safe(self):
        for path in ("agent_devtools/work/future_unclassified_module.py", "agent-check.policy.json"):
            with self.subTest(path=path):
                plan = self.policy.plan("affected", [path])
                self.assertTrue(plan.fallback_full)
                self.assertEqual(["compile", "tests"], sorted(row["id"] for row in plan.selected))


if __name__ == "__main__":
    unittest.main()
