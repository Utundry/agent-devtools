import unittest
from agent_devtools import delegate
from agent_devtools.core.diagnostics import unique_diagnostics


class DelegateExcerptTests(unittest.TestCase):
    def test_generic_adapter_keeps_assertion_cause(self):
        lines = unique_diagnostics("FAIL: test_quantity\nTraceback (most recent call last):\nAssertionError: 6 != 3")
        self.assertIn("AssertionError: 6 != 3", lines)
        excerpt = delegate.failure_excerpt({"tests":dict(diagnostics=lines)}, ["tests"])
        self.assertEqual(excerpt["text"], "AssertionError: 6 != 3")
        result = dict(status="fail",job="J1",report="/fixture/report.json",failureExcerpt=excerpt)
        self.assertIn("6 != 3", delegate.summary(result, notification=True))
        self.assertIn("delegate status J1", delegate.summary(result, notification=True))

    def test_bounded_source_only_and_sensitive_content_withheld(self):
        text = "AssertionError: " + "x"*600
        excerpt = delegate.failure_excerpt({"t":dict(diagnostics=[text])}, ["t"])
        self.assertEqual(len(excerpt["text"]),240)
        self.assertTrue(excerpt["truncated"])
        self.assertEqual(excerpt["basis"],"native-diagnostic")
        self.assertIsNone(delegate.failure_excerpt(
            {"t":dict(diagnostics=["Authorization: Bearer private", "secret=private"])}, ["t"]))
        self.assertIsNone(delegate.failure_excerpt({"t":dict(diagnostics=[])}, ["t"]))
