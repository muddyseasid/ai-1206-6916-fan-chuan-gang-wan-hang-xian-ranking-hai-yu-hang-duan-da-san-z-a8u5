"""Unit tests for swell_welford_norm."""

from __future__ import annotations

import math
import unittest

from sail_regatta_rank.swell_welford_norm import (
    SeaLegTelemetry,
    SwellWelfordNormService,
    TELEMETRY_CHANNELS,
)


class TestSwellWelfordNorm(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = SwellWelfordNormService()

    def test_large_offset_and_zero_variance_stability(self) -> None:
        offset = 1_000_000.0
        legs = [
            SeaLegTelemetry(
                leg_id=f"LEG-{i}",
                sector="INNER_BAY",
                swell_height_m=offset + (i - 1) * 1e-4,
                gust_knots=15.0,
                distance_nm=5.0,
                tidal_drift_knots=0.5,
                depth_margin_m=2.0,
            )
            for i in range(4)
        ]
        report = self.svc.normalize_batch(legs)
        swell_stats = report.stats_by_channel["swell_height_m"]
        gust_stats = report.stats_by_channel["gust_knots"]

        self.assertGreaterEqual(swell_stats.variance, 0.0)
        self.assertTrue(math.isfinite(swell_stats.std_eff))
        self.assertFalse(swell_stats.zero_variance)
        self.assertTrue(gust_stats.zero_variance)
        self.assertIn("ZERO_VARIANCE_CHANNEL:gust_knots", report.diagnostics)
        for item in report.normalized_legs:
            self.assertEqual(item.z_scores["gust_knots"], 0.0)
            self.assertTrue(math.isfinite(item.z_scores["swell_height_m"]))

    def test_welford_matches_two_pass_fp64_reference(self) -> None:
        legs = [
            SeaLegTelemetry("L1", "INNER_BAY", 0.6, 12.0, 3.5, 0.3, 1.1),
            SeaLegTelemetry("L2", "OUTER_CHANNEL", 1.1, 16.5, 6.2, 0.9, 2.4),
            SeaLegTelemetry("L3", "HEADLAND_PASS", 1.8, 22.0, 9.1, 1.4, 3.8),
            SeaLegTelemetry("L4", "REEF_CORRIDOR", 0.9, 14.5, 5.0, 0.7, 1.5),
        ]
        stats = self.svc.fit_stats(legs)
        for ch in TELEMETRY_CHANNELS:
            vals = [leg.channel_value(ch) for leg in legs]
            ref_mean = sum(vals) / len(vals)
            ref_var = sum((v - ref_mean) ** 2 for v in vals) / len(vals)
            self.assertAlmostEqual(stats[ch].mean, ref_mean, places=10)
            self.assertAlmostEqual(stats[ch].variance, ref_var, places=10)

    def test_single_leg_batch_triggers_zero_variance_safely(self) -> None:
        legs = [SeaLegTelemetry("SOLO-1", "INNER_BAY", 0.85, 13.0, 4.0)]
        report = self.svc.normalize_batch(legs)
        self.assertEqual(len(report.normalized_legs), 1)
        for ch in TELEMETRY_CHANNELS:
            self.assertTrue(report.stats_by_channel[ch].zero_variance)
            self.assertEqual(report.normalized_legs[0].z_scores[ch], 0.0)
        self.assertEqual(report.normalized_legs[0].sea_state_index, 0.0)

    def test_empty_batch_returns_diagnostic_without_crash(self) -> None:
        report = self.svc.normalize_batch([])
        self.assertEqual(report.normalized_legs, ())
        self.assertIn("EMPTY_TELEMETRY_BATCH", report.diagnostics)
        for ch in TELEMETRY_CHANNELS:
            self.assertEqual(report.stats_by_channel[ch].count, 0)

    def test_frozen_reference_stats_preserve_single_item_parity(self) -> None:
        catalog = [
            SeaLegTelemetry("C1", "INNER_BAY", 0.5, 11.0, 3.0, 0.3, 1.2),
            SeaLegTelemetry("C2", "OUTER_CHANNEL", 1.3, 18.0, 7.0, 1.1, 2.8),
            SeaLegTelemetry("C3", "OPEN_SOUND", 1.9, 23.0, 11.0, 1.5, 4.5),
        ]
        frozen = self.svc.fit_stats(catalog)
        batch_out = self.svc.normalize_batch(catalog, reference_stats=frozen)
        single_out = self.svc.transform_leg(catalog[1], frozen)
        self.assertEqual(batch_out.normalized_legs[1].z_scores, single_out.z_scores)
        self.assertEqual(batch_out.normalized_legs[1].sea_state_index, single_out.sea_state_index)

    def test_non_finite_value_raises_explicit_error(self) -> None:
        bad_leg = SeaLegTelemetry("BAD-NAN", "INNER_BAY", float("nan"), 12.0, 4.0)
        with self.assertRaises(ValueError):
            self.svc.normalize_batch([bad_leg])

    def test_calm_leg_scores_higher_sea_state_index_than_rough_leg(self) -> None:
        calm = SeaLegTelemetry("CALM", "INNER_BAY", 0.4, 10.0, 3.0, 0.2, 3.5)
        rough = SeaLegTelemetry("ROUGH", "OPEN_SOUND", 2.1, 25.0, 12.0, 1.8, 0.8)
        report = self.svc.normalize_batch([calm, rough])
        self.assertGreater(
            report.normalized_legs[0].sea_state_index,
            report.normalized_legs[1].sea_state_index,
        )


if __name__ == "__main__":
    unittest.main()
