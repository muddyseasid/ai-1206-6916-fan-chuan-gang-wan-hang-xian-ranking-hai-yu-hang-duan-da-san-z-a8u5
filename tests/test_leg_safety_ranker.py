"""Unit tests for leg_safety_ranker."""

from __future__ import annotations

import math
import unittest

from sail_regatta_rank.leg_safety_ranker import (
    LegCandidateInput,
    LegSafetyRankerService,
    RankerCalibrationConfig,
)
from sail_regatta_rank.leg_safety_ranker.service import (
    decimal_logsumexp_softmax_oracle,
    stable_logsumexp,
    stable_softmax,
)


class TestLegSafetyRanker(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = LegSafetyRankerService()

    def test_shifted_logsumexp_extreme_logits(self) -> None:
        for logits in ([500.0, 499.0, 495.0], [-500.0, -502.0, -505.0], [-450.0, 0.0, 500.0]):
            lse = stable_logsumexp(logits, temperature=1.25)
            probs = stable_softmax(logits, temperature=1.25)
            oracle_lse, oracle_probs = decimal_logsumexp_softmax_oracle(logits, temperature=1.25)

            self.assertTrue(math.isfinite(lse))
            self.assertLess(abs(lse - oracle_lse), 1e-6)
            self.assertAlmostEqual(sum(probs), 1.0, places=9)
            for p, op in zip(probs, oracle_probs):
                self.assertTrue(math.isfinite(p))
                self.assertLess(abs(p - op), 1e-6)

    def test_temperature_calibration_and_ood_rejection(self) -> None:
        logit_groups = [
            [4.5, 0.2, -0.3],
            [4.1, 0.5, -0.8],
            [0.3, 4.4, -0.4],
            [-0.2, 0.1, 4.2],
        ]
        label_groups = [
            [1, 0, 0],
            [1, 0, 0],
            [0, 1, 0],
            [0, 0, 1],
        ]
        audit = self.svc.fit_temperature_grid(logit_groups, label_groups)
        self.assertLessEqual(audit.calibrated_ece, audit.raw_ece + 1e-6)
        self.assertGreater(audit.optimal_temperature, 0.0)

        ood_candidates = [
            LegCandidateInput(
                leg_id="LEG-STORM-99",
                sector="OPEN_SOUND",
                base_logit=-2.5,
                sea_state_index=-1.5,
                gust_knots=41.0,
                swell_height_m=3.6,
                min_depth_m=2.0,
                vessel_draft_m=2.1,
                vessel_class="EXPERIMENTAL_FOIL_Z",
            )
        ]
        res = self.svc.score_request("REQ-OOD", ood_candidates)
        self.assertTrue(res.ood.ood_rejected)
        self.assertIn("OOD_UNKNOWN_VESSEL", res.ood.reasons)
        self.assertIn("OOD_EXTREME_METEO", res.ood.reasons)
        self.assertIn("OOD_FREE_ENERGY_EXCEEDED", res.ood.reasons)

    def test_dynamic_padding_batch_invariance(self) -> None:
        req_short = [
            LegCandidateInput("LEG-A", "INNER_BAY", base_logit=3.2, sea_state_index=0.4),
            LegCandidateInput("LEG-B", "OUTER_CHANNEL", base_logit=2.6, sea_state_index=0.1),
        ]
        req_long = [
            LegCandidateInput("LEG-C", "HEADLAND_PASS", base_logit=2.9, sea_state_index=-0.1),
            LegCandidateInput("LEG-D", "REEF_CORRIDOR", base_logit=2.1, sea_state_index=0.2),
            LegCandidateInput("LEG-E", "OPEN_SOUND", base_logit=1.7, sea_state_index=-0.3),
            LegCandidateInput("LEG-F", "INNER_BAY", base_logit=3.5, sea_state_index=0.6),
        ]

        solo_short = self.svc.score_request("R-SHORT", req_short, use_cache=False)
        padded_short = req_short + [
            LegCandidateInput.padding_slot(2, sentinel_logit=9999.0),
            LegCandidateInput.padding_slot(3, sentinel_logit=-9999.0),
        ]
        batch_res = self.svc.score_batch(
            [("R-SHORT", padded_short), ("R-LONG", req_long)], use_cache=False
        )
        batched_short = batch_res.results[0]

        self.assertEqual(len(batched_short.ranked_legs), len(solo_short.ranked_legs))
        self.assertLess(abs(batched_short.logsumexp - solo_short.logsumexp), 1e-6)
        self.assertLess(abs(batched_short.ood.free_energy - solo_short.ood.free_energy), 1e-6)
        for a, b in zip(solo_short.ranked_legs, batched_short.ranked_legs):
            self.assertEqual(a.leg_id, b.leg_id)
            self.assertLess(abs(a.calibrated_prob - b.calibrated_prob), 1e-6)
            self.assertLess(abs(a.safety_score - b.safety_score), 1e-6)

    def test_in_distribution_fleet_passes_ood_gate(self) -> None:
        cands = [
            LegCandidateInput("L1", "INNER_BAY", base_logit=3.4, sea_state_index=0.5, gust_knots=14.0),
            LegCandidateInput("L2", "OUTER_CHANNEL", base_logit=3.1, sea_state_index=0.2, gust_knots=16.0),
        ]
        res = self.svc.score_request("REQ-CLEAN", cands)
        self.assertFalse(res.ood.ood_rejected)
        self.assertEqual(res.ood.reasons, ())
        self.assertEqual(res.ranked_legs[0].leg_id, "L1")

    def test_empty_candidates_triggers_ood_empty_pool(self) -> None:
        res = self.svc.score_request("REQ-EMPTY", [])
        self.assertTrue(res.ood.ood_rejected)
        self.assertIn("OOD_EMPTY_CANDIDATE_POOL", res.ood.reasons)
        self.assertEqual(res.ranked_legs, ())

    def test_cache_hit_and_config_hash_invalidation(self) -> None:
        cands = [LegCandidateInput("L1", "INNER_BAY", base_logit=3.0)]
        first = self.svc.score_request("REQ-CACHE", cands, use_cache=True)
        second = self.svc.score_request("REQ-CACHE", cands, use_cache=True)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(self.svc.cache_size, 1)

        cleared = self.svc.invalidate_cache("hash-v2-new", 2)
        self.assertEqual(cleared, 1)
        self.assertEqual(self.svc.cache_size, 0)
        third = self.svc.score_request("REQ-CACHE", cands, use_cache=True)
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "hash-v2-new")

    def test_insufficient_underkeel_clearance_penalized_and_flagged(self) -> None:
        shallow = [
            LegCandidateInput(
                "SHALLOW-1",
                "REEF_CORRIDOR",
                base_logit=2.5,
                min_depth_m=1.4,
                vessel_draft_m=1.9,
            )
        ]
        res = self.svc.score_request("REQ-SHALLOW", shallow)
        self.assertTrue(res.ood.ood_rejected)
        self.assertIn("OOD_INSUFFICIENT_UNDERKEEL_CLEARANCE", res.ood.reasons)

    def test_update_config_refreshes_thresholds(self) -> None:
        self.svc.update_config(
            RankerCalibrationConfig(
                config_hash="strict-v2",
                policy_version=2,
                max_safe_gust_knots=18.0,
            )
        )
        cands = [LegCandidateInput("L1", "HEADLAND_PASS", base_logit=3.5, gust_knots=21.0)]
        res = self.svc.score_request("REQ-GUST-CAP", cands)
        self.assertTrue(res.ood.ood_rejected)
        self.assertIn("OOD_EXTREME_METEO", res.ood.reasons)


if __name__ == "__main__":
    unittest.main()
