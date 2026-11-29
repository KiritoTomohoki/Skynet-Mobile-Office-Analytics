import json
from unittest import TestCase

from optimizer.cases import decode, score


class VisitMetricTests(TestCase):
    def setUp(self):
        self.gold = {
            "transcript": [{"turn_id": "t1", "role": "customer", "text": "Я подал заявку."},
                           {"turn_id": "t2", "role": "unknown", "text": "[шум]"}],
            "expected": {"outcome": "application", "sale_stage": "application_only", "objections": [],
                         "evidence_turn_ids": ["t1", "t2"], "price_claims": [], "coaching": None},
        }
        self.answer = {"outcome": "application", "sale_stage": "application_only", "objections": [],
                       "evidence": [{"turn_id": "t1", "role": "customer"}, {"turn_id": "t2", "role": "unknown"}],
                       "price_claims": [], "coaching": None}

    def test_sale_stage_and_unknown_evidence_affect_distinct_criteria(self):
        output = decode(json.dumps(self.answer), "stop")
        self.assertEqual(score(self.gold, output)["score"], 1)
        output["sale_stage"] = "completed_sale"
        self.assertAlmostEqual(score(self.gold, output)["score"], 0.8)
        output["evidence"][1]["role"] = "seller"
        self.assertIn("unverified_speaker", score(self.gold, output)["critical_errors"])

    def test_invalid_sale_stage_yields_format_error(self):
        self.answer["sale_stage"] = ["none"]
        output = decode(json.dumps(self.answer), "stop")
        self.assertEqual(score(self.gold, output)["critical_errors"], ["format"])
