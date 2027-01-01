import json
import unittest
from unittest.mock import patch

from agent_devtools import maiden
from agent_devtools.core.maiden_advice import projection


class AdviceTests(unittest.TestCase):
    def answer(self, **updates):
        value = dict(verdict="complementary", reason="One process",
                     problem="Related stages need joint review", action="Apply both rules when checking payment",
                     quotes=["Расход", "Payment"])
        value.update(updates)
        return value

    def review(self, value):
        raw = json.dumps(dict(model="small", choices=[dict(finish_reason="stop",
                message=dict(content=json.dumps(value)))])).encode()
        with patch("agent_devtools.core.inference_client._post", return_value=raw):
            return maiden.review(dict(models=dict(generate="small")), ["Расход материала", "Payment recorded"],
                                 actionable=True)

    def test_exact_source_evidence_and_untrusted_proposal(self):
        value = self.answer()
        verdict, result = self.review(value)
        self.assertEqual(verdict, "complementary")
        advice = projection(json.dumps(result), ["D-A","D-B"], ["Расход материала", "Payment recorded"])
        self.assertEqual(advice["evidence"][0]["excerpt"], "Расход")
        self.assertEqual(advice["evidence"][1]["record"], "D-B")
        self.assertFalse(advice["verification"]["codeVerified"])
        self.assertEqual(advice["untrustedAction"], value["action"])

    def test_reject_invented_swapped_or_missing_quotes_and_empty_action(self):
        for updates in [dict(quotes=["invented","Payment"]), dict(quotes=["Payment","Расход"]),
                        dict(quotes=["Расход"]), dict(action=""), dict(problem=""), dict(action="x"*241)]:
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                self.review(self.answer(**updates))

    def test_legacy_and_invalid_payloads_do_not_invent_action(self):
        legacy = projection(None, ["A","B"], ["a","b"])
        self.assertEqual(legacy["format"], "legacy")
        self.assertNotIn("untrustedAction", legacy)
        invalid = projection(json.dumps(self.answer()), ["A","B"], ["changed","text"])
        self.assertEqual(invalid["format"], "invalid")
