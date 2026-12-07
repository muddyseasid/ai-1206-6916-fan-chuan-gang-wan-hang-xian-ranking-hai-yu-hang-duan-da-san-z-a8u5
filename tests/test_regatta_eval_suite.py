"""Unit tests for regatta_eval_suite."""

from __future__ import annotations

import math
import unittest

from sail_regatta_rank.regatta_eval_suite import (
    EvalQueryCase,
    RegattaEvalSuiteService,
)


class TestRegattaEvalSuite(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = RegattaEvalSuiteService()

    def test_empty_and_zero_relevant_safe_handling(self) -> None:
        empty_case = EvalQueryCase(
            query_id="Q-EMPTY",
            ranked_leg_ids=(),
            relevance_by_leg={},
            sector_by_leg={},
        )
        zero_rel_case = EvalQueryCase(
            query_id="Q-ZERO-REL",
            ranked_leg_ids=("LEG-1", "LEG-2"),
            relevance_by_leg={"LEG-1": 0, "LEG-2": 0},
            sector_by_leg={"LEG-1": "INNER_BAY", "LEG-2": "OUTER_CHANNEL"},
        )
        summary = self.svc.evaluate_suite([empty_case, zero_rel_case], k=5)
        self.assertEqual(summary.empty_candidate_queries, 1)
        self.assertEqual(summary.zero_relevant_queries, 1)
        self.assertEqual(summary.evaluable_queries, 0)
        self.assertEqual(summary.mean_ndcg, 0.0)
        self.assertEqual(summary.per_query[0].status_code, "EMPTY_CANDIDATES")
        self.assertEqual(summary.per_query[1].status_code, "ZERO_RELEVANT_DOCS")

    def test_perfect_ranking_achieves_ndcg_one_and_mrr_one(self) -> None:
        case = EvalQueryCase(
            query_id="Q-PERFECT",
            ranked_leg_ids=("L1", "L2", "L3"),
            relevance_by_leg={"L1": 3, "L2": 2, "L3": 1},
            sector_by_leg={"L1": "INNER_BAY", "L2": "OUTER_CHANNEL", "L3": "HEADLAND_PASS"},
            expected_sector_weights={"INNER_BAY": 1 / 3, "OUTER_CHANNEL": 1 / 3, "HEADLAND_PASS": 1 / 3},
        )
        m = self.svc.evaluate_case(case, k=3)
        self.assertEqual(m.status_code, "OK")
        self.assertAlmostEqual(m.ndcg_at_k, 1.0, places=6)
        self.assertAlmostEqual(m.mrr, 1.0, places=6)
        self.assertAlmostEqual(m.diversity_entropy, math.log2(3), places=6)
        self.assertAlmostEqual(m.quota_l1_deviation, 0.0, places=6)

    def test_single_sector_only_flagged_with_zero_entropy(self) -> None:
        case = EvalQueryCase(
            query_id="Q-CLUSTERED",
            ranked_leg_ids=("L1", "L2", "L3"),
            relevance_by_leg={"L1": 2, "L2": 1},
            sector_by_leg={"L1": "INNER_BAY", "L2": "INNER_BAY", "L3": "INNER_BAY"},
        )
        m = self.svc.evaluate_case(case, k=3)
        self.assertEqual(m.status_code, "SINGLE_SECTOR_ONLY")
        self.assertEqual(m.diversity_entropy, 0.0)
        self.assertEqual(m.distinct_sectors, 1)

    def test_mrr_reflects_first_relevant_rank(self) -> None:
        case = EvalQueryCase(
            query_id="Q-MRR",
            ranked_leg_ids=("L1", "L2", "L3"),
            relevance_by_leg={"L1": 0, "L2": 0, "L3": 2},
            sector_by_leg={"L1": "INNER_BAY", "L2": "OUTER_CHANNEL", "L3": "REEF_CORRIDOR"},
        )
        m = self.svc.evaluate_case(case, k=3)
        self.assertAlmostEqual(m.mrr, 1.0 / 3.0, places=6)
        self.assertLess(m.ndcg_at_k, 1.0)

    def test_empty_suite_returns_zero_metrics(self) -> None:
        summary = self.svc.evaluate_suite([], k=5)
        self.assertEqual(summary.total_queries, 0)
        self.assertEqual(summary.mean_ndcg, 0.0)
        self.assertEqual(summary.mean_entropy, 0.0)

    def test_invalid_k_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.evaluate_suite([], k=0)

    def test_mixed_suite_excludes_degenerate_queries_from_ndcg_denominator(self) -> None:
        good = EvalQueryCase(
            query_id="Q-GOOD",
            ranked_leg_ids=("L1", "L2"),
            relevance_by_leg={"L1": 3, "L2": 1},
            sector_by_leg={"L1": "INNER_BAY", "L2": "OUTER_CHANNEL"},
        )
        empty = EvalQueryCase("Q-EMPTY", (), {}, {})
        summary = self.svc.evaluate_suite([good, empty], k=2)
        self.assertEqual(summary.evaluable_queries, 1)
        self.assertAlmostEqual(summary.mean_ndcg, 1.0, places=6)


if __name__ == "__main__":
    unittest.main()
