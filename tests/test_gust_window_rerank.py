"""Unit tests for gust_window_rerank."""

from __future__ import annotations

import unittest

from sail_regatta_rank.gust_window_rerank import (
    GaleWarningWindow,
    GustRerankCandidate,
    GustWindowRerankService,
    RegattaTimeDecayConfig,
)


class TestGustWindowRerank(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = GustWindowRerankService()

    def test_half_open_gale_window_boundary_and_timezone(self) -> None:
        cands = [
            GustRerankCandidate("LEG-HP-1", "HEADLAND_PASS", 0.82, 16.0, "2026-12-06T09:30:00Z"),
            GustRerankCandidate("LEG-OC-1", "OUTER_CHANNEL", 0.79, 15.0, "2026-12-06T09:30:00Z"),
            GustRerankCandidate("LEG-IB-1", "INNER_BAY", 0.75, 13.0, "2026-12-06T09:30:00Z"),
        ]
        # Warning ends at 18:00+08:00 == 10:00Z; slot starts at 10:00Z -> touching, NOT overlapping.
        # Warning on OUTER_CHANNEL overlaps by 1 minute (10:00Z..10:01Z) -> MUST exclude.
        warnings = [
            GaleWarningWindow(
                warning_id="W-TOUCH-OK",
                sector="HEADLAND_PASS",
                gale_start="2026-12-06T16:00:00+08:00",
                gale_end="2026-12-06T18:00:00+08:00",
                peak_gust_knots=35.0,
            ),
            GaleWarningWindow(
                warning_id="W-OVERLAP-1MIN",
                sector="OUTER_CHANNEL",
                gale_start="2026-12-06T09:00:00Z",
                gale_end="2026-12-06T10:01:00Z",
                peak_gust_knots=33.0,
            ),
        ]
        res = self.svc.rerank(
            candidates=cands,
            warnings=warnings,
            slot_start="2026-12-06T10:00:00Z",
            slot_end="2026-12-06T12:00:00Z",
        )
        surviving_ids = [item.leg_id for item in res.reranked_legs]
        excluded_ids = [item.leg_id for item in res.excluded_legs]
        self.assertIn("LEG-HP-1", surviving_ids)
        self.assertIn("LEG-IB-1", surviving_ids)
        self.assertEqual(excluded_ids, ["LEG-OC-1"])
        self.assertEqual(res.excluded_legs[0].reason_code, "GALE_WINDOW_OVERLAP")

    def test_leg_specific_warning_does_not_block_sibling_legs(self) -> None:
        cands = [
            GustRerankCandidate("LEG-RC-401", "REEF_CORRIDOR", 0.80, 15.0, "2026-12-06T09:50:00Z"),
            GustRerankCandidate("LEG-RC-402", "REEF_CORRIDOR", 0.85, 15.5, "2026-12-06T09:50:00Z"),
        ]
        warnings = [
            GaleWarningWindow(
                warning_id="W-LEG402",
                sector="REEF_CORRIDOR",
                leg_id="LEG-RC-402",
                gale_start="2026-12-06T11:00:00Z",
                gale_end="2026-12-06T13:00:00Z",
                peak_gust_knots=31.0,
            )
        ]
        res = self.svc.rerank(
            cands, warnings, "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z"
        )
        self.assertEqual([x.leg_id for x in res.reranked_legs], ["LEG-RC-401"])
        self.assertEqual([x.leg_id for x in res.excluded_legs], ["LEG-RC-402"])

    def test_time_decay_prefers_fresher_forecast_and_ideal_breeze(self) -> None:
        cands = [
            GustRerankCandidate("LEG-STALE", "INNER_BAY", 0.80, 14.0, "2026-12-06T00:00:00Z"),
            GustRerankCandidate("LEG-FRESH", "INNER_BAY", 0.80, 14.0, "2026-12-06T09:45:00Z"),
        ]
        res = self.svc.rerank(
            cands, (), "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z"
        )
        self.assertEqual(res.reranked_legs[0].leg_id, "LEG-FRESH")
        self.assertGreater(res.reranked_legs[0].decay_weight, res.reranked_legs[1].decay_weight)

    def test_gust_ceiling_exceeded_excludes_leg(self) -> None:
        cands = [
            GustRerankCandidate("LEG-CALM", "INNER_BAY", 0.70, 13.0, "2026-12-06T09:50:00Z"),
            GustRerankCandidate("LEG-GUSTY", "HEADLAND_PASS", 0.90, 27.5, "2026-12-06T09:50:00Z"),
        ]
        res = self.svc.rerank(
            cands, (), "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z", skipper_max_gust_knots=24.0
        )
        self.assertEqual([x.leg_id for x in res.reranked_legs], ["LEG-CALM"])
        self.assertEqual(res.excluded_legs[0].reason_code, "GUST_CEILING_EXCEEDED")

    def test_inverted_and_overlapping_warnings_reported_in_conflicts(self) -> None:
        warnings = [
            GaleWarningWindow("W-INV", "INNER_BAY", "2026-12-06T12:00:00Z", "2026-12-06T11:00:00Z", 30.0),
            GaleWarningWindow("W-1", "OUTER_CHANNEL", "2026-12-06T10:00:00Z", "2026-12-06T11:30:00Z", 31.0),
            GaleWarningWindow("W-2", "OUTER_CHANNEL", "2026-12-06T11:00:00Z", "2026-12-06T12:30:00Z", 34.0),
        ]
        res = self.svc.rerank([], warnings, "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z")
        self.assertIn("INVERTED_WARNING_WINDOW:W-INV", res.warning_conflicts)
        self.assertIn("OVERLAPPING_WARNINGS:W-1+W-2", res.warning_conflicts)

    def test_cache_invalidation_on_policy_rotation(self) -> None:
        cands = [GustRerankCandidate("L1", "INNER_BAY", 0.80, 14.0, "2026-12-06T09:50:00Z")]
        r1 = self.svc.rerank(cands, (), "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z", use_cache=True)
        r2 = self.svc.rerank(cands, (), "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z", use_cache=True)
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r2.cache_hit)

        cleared = self.svc.invalidate_cache("cfg-v2", 2)
        self.assertEqual(cleared, 1)
        r3 = self.svc.rerank(cands, (), "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z", use_cache=True)
        self.assertFalse(r3.cache_hit)
        self.assertEqual(r3.config_hash, "cfg-v2")

    def test_update_config_alters_decay_half_life(self) -> None:
        cands = [GustRerankCandidate("L1", "INNER_BAY", 0.80, 14.0, "2026-12-06T06:00:00Z")]
        res_4h = self.svc.rerank(cands, (), "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z")
        self.svc.update_config(RegattaTimeDecayConfig(config_hash="fast-decay", half_life_hours=1.0))
        res_1h = self.svc.rerank(cands, (), "2026-12-06T10:00:00Z", "2026-12-06T12:00:00Z")
        self.assertGreater(res_4h.reranked_legs[0].decay_weight, res_1h.reranked_legs[0].decay_weight)


if __name__ == "__main__":
    unittest.main()
