"""Unit tests for sector_div_mixer."""

from __future__ import annotations

from decimal import Decimal
import unittest

from sail_regatta_rank.sector_div_mixer import (
    SectorDivMixerService,
    SectorMixInput,
    SectorQuotaSpec,
)


class TestSectorDivMixer(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = SectorDivMixerService(window_size=3, max_in_window=1)

    def test_decimal_largest_remainder_conservation(self) -> None:
        specs = [
            SectorQuotaSpec("INNER_BAY", Decimal("1") / Decimal("3")),
            SectorQuotaSpec("OUTER_CHANNEL", Decimal("1") / Decimal("3")),
            SectorQuotaSpec("HEADLAND_PASS", Decimal("1") / Decimal("3")),
        ]
        for k in (5, 7, 10):
            report = self.svc.allocate_sector_quotas(total_slots=k, specs=specs)
            self.assertTrue(report.conservation_ok)
            self.assertEqual(sum(report.allocated_by_sector.values()), k)

        # Uneven ratios summing to 1.00 across 5 sectors for top_k=7.
        specs_5 = [
            SectorQuotaSpec.from_raw("INNER_BAY", "0.30"),
            SectorQuotaSpec.from_raw("OUTER_CHANNEL", "0.25"),
            SectorQuotaSpec.from_raw("HEADLAND_PASS", "0.20"),
            SectorQuotaSpec.from_raw("REEF_CORRIDOR", "0.15"),
            SectorQuotaSpec.from_raw("OPEN_SOUND", "0.10"),
        ]
        rep_5 = self.svc.allocate_sector_quotas(total_slots=7, specs=specs_5)
        self.assertTrue(rep_5.conservation_ok)
        self.assertEqual(sum(rep_5.allocated_by_sector.values()), 7)

    def test_sliding_window_prevents_consecutive_same_sector(self) -> None:
        cands = [
            SectorMixInput("IB-1", "INNER_BAY", 0.99),
            SectorMixInput("IB-2", "INNER_BAY", 0.98),
            SectorMixInput("IB-3", "INNER_BAY", 0.97),
            SectorMixInput("OC-1", "OUTER_CHANNEL", 0.85),
            SectorMixInput("OC-2", "OUTER_CHANNEL", 0.84),
            SectorMixInput("HP-1", "HEADLAND_PASS", 0.78),
            SectorMixInput("RC-1", "REEF_CORRIDOR", 0.75),
        ]
        specs = [
            SectorQuotaSpec.from_raw("INNER_BAY", "0.34"),
            SectorQuotaSpec.from_raw("OUTER_CHANNEL", "0.33"),
            SectorQuotaSpec.from_raw("HEADLAND_PASS", "0.17"),
            SectorQuotaSpec.from_raw("REEF_CORRIDOR", "0.16"),
        ]
        res = self.svc.mix_routes(cands, specs, top_k=6)
        self.assertEqual(len(res.items), 6)
        self.assertEqual(res.consecutive_violations, 0)
        self.assertTrue(res.quota_report.conservation_ok)
        self.assertEqual(sum(res.actual_counts.values()), 6)

    def test_deficit_redistribution_when_sector_understocked(self) -> None:
        cands = [
            SectorMixInput("IB-1", "INNER_BAY", 0.95),
            SectorMixInput("IB-2", "INNER_BAY", 0.90),
            SectorMixInput("IB-3", "INNER_BAY", 0.88),
            SectorMixInput("OC-1", "OUTER_CHANNEL", 0.85),
            SectorMixInput("OC-2", "OUTER_CHANNEL", 0.82),
            SectorMixInput("OC-3", "OUTER_CHANNEL", 0.80),
        ]
        specs = [
            SectorQuotaSpec.from_raw("INNER_BAY", "0.30"),
            SectorQuotaSpec.from_raw("OUTER_CHANNEL", "0.30"),
            SectorQuotaSpec.from_raw("OPEN_SOUND", "0.40"),
        ]
        res = self.svc.mix_routes(cands, specs, top_k=5)
        self.assertEqual(len(res.items), 5)
        self.assertEqual(sum(res.actual_counts.values()), 5)
        self.assertEqual(res.quota_report.allocated_by_sector["OPEN_SOUND"], 0)

    def test_single_sector_pool_relaxes_window_with_diagnostic(self) -> None:
        cands = [
            SectorMixInput("IB-1", "INNER_BAY", 0.92),
            SectorMixInput("IB-2", "INNER_BAY", 0.87),
            SectorMixInput("IB-3", "INNER_BAY", 0.81),
        ]
        specs = [SectorQuotaSpec.from_raw("INNER_BAY", "1.0")]
        res = self.svc.mix_routes(cands, specs, top_k=3)
        self.assertEqual(len(res.items), 3)
        self.assertIn("DIVERSITY_RELAXED", res.diagnostics)
        self.assertEqual(res.consecutive_violations, 2)

    def test_empty_candidates_returns_empty_conserving_report(self) -> None:
        specs = [SectorQuotaSpec.from_raw("INNER_BAY", "1.0")]
        res = self.svc.mix_routes([], specs, top_k=5)
        self.assertEqual(res.items, ())
        self.assertTrue(res.quota_report.conservation_ok)
        self.assertIn("EMPTY_MIX_INPUT", res.diagnostics)

    def test_min_slots_and_max_slots_respected(self) -> None:
        specs = [
            SectorQuotaSpec("INNER_BAY", Decimal("0.80"), min_slots=1, max_slots=3),
            SectorQuotaSpec("OUTER_CHANNEL", Decimal("0.10"), min_slots=1, max_slots=4),
            SectorQuotaSpec("HEADLAND_PASS", Decimal("0.10"), min_slots=1, max_slots=4),
        ]
        report = self.svc.allocate_sector_quotas(total_slots=6, specs=specs)
        self.assertTrue(report.conservation_ok)
        self.assertLessEqual(report.allocated_by_sector["INNER_BAY"], 3)
        self.assertGreaterEqual(report.allocated_by_sector["OUTER_CHANNEL"], 1)
        self.assertGreaterEqual(report.allocated_by_sector["HEADLAND_PASS"], 1)

    def test_zero_weights_fall_back_to_uniform_distribution(self) -> None:
        specs = [
            SectorQuotaSpec("INNER_BAY", Decimal("0")),
            SectorQuotaSpec("OUTER_CHANNEL", Decimal("0")),
        ]
        report = self.svc.allocate_sector_quotas(total_slots=4, specs=specs)
        self.assertTrue(report.conservation_ok)
        self.assertEqual(report.allocated_by_sector, {"INNER_BAY": 2, "OUTER_CHANNEL": 2})


if __name__ == "__main__":
    unittest.main()
