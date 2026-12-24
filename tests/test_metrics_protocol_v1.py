#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""名称集合评估规程的最小判例。"""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "src/05_evaluation/metrics_protocol_v1.py"
SPEC = importlib.util.spec_from_file_location("metrics_protocol_v1", MODULE_PATH)
METRICS = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(METRICS)


def rec(**values):
    values.setdefault("_origin_file", "fixture.jsonl")
    values.setdefault("_origin_line", 1)
    values.setdefault("_origin_sha256", METRICS.sha256_bytes(METRICS.stable_json(values).encode("utf-8")))
    return values


class MetricsProtocolV1Tests(unittest.TestCase):
    def setUp(self):
        self.source = "DOC_1"
        self.documents = [{"source_id": self.source, "volume": "DA"}]
        self.scope = {self.source: {
            "entity_scope": "full", "relation_scope": "full", "prediction_status": "complete"
        }}

    def evaluate(self, gold_e, gold_r, pred_e, pred_r):
        return METRICS.evaluate_loaded(
            self.documents, gold_e, gold_r, pred_e, pred_r, self.scope,
        )

    def test_normalize_does_not_turn_null_into_text(self):
        self.assertEqual(METRICS.normalize(None), "")
        self.assertEqual(METRICS.normalize("Ａ “甲”\n　乙"), 'A"甲"乙')

    def test_exact_entity_is_deduplicated_within_document(self):
        gold = [rec(source_id=self.source, gold_entity_id="G1", mention_text="合興宮", entity_type="Temple")]
        predicted = [
            rec(source_id=self.source, mention_id="P1", mention_text="合興宮", entity_type="Temple"),
            rec(source_id=self.source, mention_id="P2", mention_text="合興宮", entity_type="Temple"),
            rec(source_id=self.source, mention_id="P3", mention_text="合興宮", entity_type="Temple"),
        ]
        result = self.evaluate(gold, [], predicted, [])
        counts = result["summary"]["all"]["entity"]
        self.assertEqual((counts["tp"], counts["fp"], counts["fn"]), (1, 0, 0))
        self.assertEqual(counts["prediction_keys"], 1)

    def test_entity_type_participates_in_key(self):
        gold = [
            rec(source_id=self.source, gold_entity_id="G1", mention_text="甲", entity_type="Artifact"),
            rec(source_id=self.source, gold_entity_id="G2", mention_text="甲", entity_type="Organization"),
        ]
        predicted = [rec(source_id=self.source, mention_id="P1", mention_text="甲", entity_type="Artifact")]
        counts = self.evaluate(gold, [], predicted, [])["summary"]["all"]["entity"]
        self.assertEqual((counts["tp"], counts["fp"], counts["fn"]), (1, 0, 1))

    def test_ambiguous_generic_name_does_not_claim_two_temples(self):
        gold = [
            rec(source_id=self.source, gold_entity_id="G1", mention_text="鹿港天后宮", entity_type="Temple"),
            rec(source_id=self.source, gold_entity_id="G2", mention_text="北港天后宮", entity_type="Temple"),
        ]
        predicted = [rec(source_id=self.source, mention_id="P1", mention_text="天后宮", entity_type="Temple")]
        counts = self.evaluate(gold, [], predicted, [])["summary"]["all"]["entity"]
        self.assertEqual((counts["tp"], counts["fp"], counts["fn"]), (0, 1, 2))

    def test_relation_uses_direction_and_deduplicates_evidence(self):
        gold = [rec(source_id=self.source, gold_relation_id="G1", subject="A", predicate="P", object="B")]
        mentions = [
            rec(source_id=self.source, mention_id="A1", mention_text="A", entity_type="Person"),
            rec(source_id=self.source, mention_id="B1", mention_text="B", entity_type="Temple"),
        ]
        predicted = [
            rec(source_id=self.source, relation_id="R1", subject_mention_id="A1", predicate="P", object_mention_id="B1"),
            rec(source_id=self.source, relation_id="R2", subject_mention_id="A1", predicate="P", object_mention_id="B1"),
            rec(source_id=self.source, relation_id="R3", subject_mention_id="B1", predicate="P", object_mention_id="A1"),
        ]
        result = self.evaluate([], gold, mentions, predicted)
        counts = result["summary"]["all"]["relation"]
        self.assertEqual((counts["tp"], counts["fp"], counts["fn"]), (1, 1, 0))
        self.assertEqual(result["relation"]["counts"]["valid_prediction_keys"], 2)

    def test_broken_relation_endpoint_is_one_traceable_fp(self):
        gold = [rec(source_id=self.source, gold_relation_id="G1", subject="A", predicate="P", object="B")]
        mentions = [rec(source_id=self.source, mention_id="A1", mention_text="A", entity_type="Person")]
        predicted = [rec(source_id=self.source, relation_id="R1", subject_mention_id="A1",
                         predicate="P", object_mention_id="MISSING")]
        result = self.evaluate([], gold, mentions, predicted)
        counts = result["summary"]["all"]["relation"]
        self.assertEqual((counts["tp"], counts["fp"], counts["fn"]), (0, 1, 1))
        self.assertEqual(result["relation"]["invalid"][0]["prediction_id"], "R1")

    def test_relation_scores_actual_referenced_mentions_not_redundant_text(self):
        gold = [rec(source_id=self.source, gold_relation_id="G1", subject="A", predicate="P", object="B")]
        mentions = [
            rec(source_id=self.source, mention_id="X1", mention_text="X", entity_type="Person"),
            rec(source_id=self.source, mention_id="B1", mention_text="B", entity_type="Temple"),
        ]
        predicted = [rec(source_id=self.source, relation_id="R1", subject_mention_id="X1",
                         subject_text="A", predicate="P", object_mention_id="B1", object_text="B")]
        result = self.evaluate([], gold, mentions, predicted)
        counts = result["summary"]["all"]["relation"]
        self.assertEqual((counts["tp"], counts["fp"], counts["fn"]), (0, 1, 1))
        self.assertEqual(result["relation"]["anomalies"][0]["code"],
                         "subject_text_differs_from_referenced_mention")

    def test_order_invariance(self):
        gold_e = [rec(source_id=self.source, gold_entity_id="G1", mention_text="甲", entity_type="Person")]
        pred_e = [rec(source_id=self.source, mention_id="P1", mention_text="甲", entity_type="Person")]
        args = (self.documents, gold_e, [], pred_e, [], self.scope)
        baseline = METRICS.evaluate_loaded(*args)
        check = METRICS.verify_order_invariance(args, baseline, seeds=(0, 3))
        self.assertTrue(check["passed"])


if __name__ == "__main__":
    unittest.main()
