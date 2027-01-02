import json
import unittest
from unittest.mock import patch

from agent_devtools import maiden
from agent_devtools.core.maiden_advice import projection, validate, fragments


class AdviceTests(unittest.TestCase):
    def answer(self, **updates):
        value = dict(verdict="complementary", reason="One process",
                     problem="Related stages need joint review", action="Apply both rules when checking payment",
                     quotes=["Расход", "Payment"])
        value.update(updates)
        return value

    def review(self, value):
        wire = dict(value)
        if "quotes" in wire:
            wire.pop("quotes")
            wire.update(fragmentA="A1", fragmentB="B1")
        raw = json.dumps(dict(model="small", choices=[dict(finish_reason="stop",
                message=dict(content=json.dumps(wire)))])).encode()
        with patch("agent_devtools.core.inference_client._post", return_value=raw) as post:
            result = maiden.review(dict(models=dict(generate="small")), ["Расход материала", "Payment recorded"],
                                 actionable=True)
            schema = post.call_args.args[3]["response_format"]["json_schema"]["schema"]["properties"]
            self.assertEqual(schema["problem"]["minLength"], 1)
            self.assertEqual(schema["action"]["maxLength"], 240)
            self.assertEqual(schema["fragmentA"]["enum"], ["A1"])
            self.assertNotIn("quotes", schema)
            return result

    def test_exact_source_evidence_and_untrusted_proposal(self):
        value = self.answer()
        verdict, result = self.review(value)
        self.assertEqual(verdict, "complementary")
        advice = projection(json.dumps(result), ["D-A","D-B"], ["Расход материала", "Payment recorded"])
        self.assertEqual(advice["evidence"][0]["excerpt"], "Расход материала")
        self.assertEqual(advice["evidence"][1]["record"], "D-B")
        self.assertFalse(advice["verification"]["codeVerified"])
        self.assertEqual(advice["untrustedAction"], value["action"])

    def test_reject_invented_swapped_or_missing_quotes_and_empty_action(self):
        for updates in [dict(quotes=["invented","Payment"]), dict(quotes=["Payment","Расход"]),
                        dict(quotes=["Расход"]), dict(action=""), dict(problem=""), dict(action="x"*241)]:
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                validate(self.answer(**updates), ["Расход материала", "Payment recorded"])

    def test_legacy_and_invalid_payloads_do_not_invent_action(self):
        legacy = projection(None, ["A","B"], ["a","b"])
        self.assertEqual(legacy["format"], "legacy")
        self.assertNotIn("untrustedAction", legacy)
        invalid = projection(json.dumps(self.answer()), ["A","B"], ["changed","text"])
        self.assertEqual(invalid["format"], "invalid")

    def test_fragment_partition_and_unknown_ids(self):
        texts = ["x"*700, "word "*140]
        for text, rows in zip(texts, fragments(texts)):
            self.assertEqual(text, "".join(r["text"] for r in rows))
            self.assertTrue(all(len(r["text"]) <= 160 for r in rows))
        value = self.answer()
        value.pop("quotes")
        value.update(fragmentA="B1", fragmentB="B1")
        with self.assertRaisesRegex(ValueError, "fragmentA.unknown-id"):
            self.review(value)

    def test_precise_quote_errors(self):
        for quote, expected in [("Расход"*70, "too-long"), ("invented", "not-in-source")]:
            with self.assertRaisesRegex(ValueError, expected):
                validate(self.answer(quotes=[quote, "Payment"]), ["Расход материала", "Payment recorded"])
