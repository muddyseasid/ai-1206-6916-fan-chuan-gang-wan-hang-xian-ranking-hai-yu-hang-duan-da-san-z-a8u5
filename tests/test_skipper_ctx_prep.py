"""Unit tests for skipper_ctx_prep."""

from __future__ import annotations

from datetime import datetime, timezone
import unittest

from sail_regatta_rank.skipper_ctx_prep import (
    SkipperContextPrepService,
    SkipperRequestError,
    SkipperRouteRequest,
)


class TestSkipperCtxPrep(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = SkipperContextPrepService(
            reference_now=datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
        )

    def test_alias_and_bom_zero_width_normalization(self) -> None:
        ctx = self.svc.prepare(
            {
                "request_id": "REQ-01",
                "skipper_id": " SKP-101 ",
                "cert_level": "\ufeff沿岸船长\u200b",
                "vessel_class": "博纳多34",
                "draft_m": "1.95 m",
                "max_gust_knots": "28 kts",
                "crew_count": "5人",
                "slot_start": "2026-12-06T18:00:00+08:00",
                "slot_end": "2026-12-06T20:00:00+08:00",
            }
        )
        self.assertEqual(ctx.cert_level, "RYA_COASTAL")
        self.assertEqual(ctx.cert_rank, 3)
        self.assertEqual(ctx.vessel_class, "BENETEAU_34")
        self.assertAlmostEqual(ctx.draft_m, 1.95)
        self.assertEqual(ctx.crew_count, 5)
        self.assertEqual(ctx.slot_start_utc, datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(ctx.slot_end_utc, datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc))

    def test_null_sentinel_defaults_from_vessel_catalog(self) -> None:
        ctx = self.svc.prepare(
            SkipperRouteRequest(
                request_id="REQ-02",
                skipper_id="SKP-102",
                cert_raw="N/A",
                vessel_raw="j70",
                draft_m="-",
                max_gust_knots="未知",
                crew_count=None,
                slot_start="2026-12-06T09:00:00Z",
                slot_end="2026-12-06T11:00:00Z",
            )
        )
        self.assertEqual(ctx.cert_level, "RYA_DAY_SKIPPER")
        self.assertEqual(ctx.vessel_class, "J70_KEELBOAT")
        self.assertAlmostEqual(ctx.draft_m, 1.45)
        self.assertAlmostEqual(ctx.max_gust_knots, 26.0)
        self.assertEqual(ctx.crew_count, 3)
        codes = {d.code for d in ctx.diagnostics}
        self.assertIn("NULL_SENTINEL_REPLACED", codes)
        self.assertIn("ALIAS_MAPPED", codes)

    def test_fullwidth_vessel_and_naive_timestamp_utc(self) -> None:
        ctx = self.svc.prepare(
            {
                "skipper_id": "SKP-103",
                "cert_level": "asa 104",
                "vessel_class": "ｆｅ２８ｒ",
                "slot_start": "2026-12-06T13:00:00",
                "slot_end": None,
            }
        )
        self.assertEqual(ctx.cert_level, "ASA_104")
        self.assertEqual(ctx.vessel_class, "FAREAST_28R")
        self.assertEqual(ctx.slot_start_utc, datetime(2026, 12, 6, 13, 0, tzinfo=timezone.utc))
        self.assertEqual(ctx.slot_end_utc, datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc))
        self.assertTrue(any(d.code == "NAIVE_TIMESTAMP_ASSUMED_UTC" for d in ctx.diagnostics))

    def test_unknown_vessel_and_cert_preserved_with_flags(self) -> None:
        ctx = self.svc.prepare(
            {
                "skipper_id": "SKP-104",
                "cert_level": "CUSTOM_LOCAL_PERMIT",
                "vessel_class": "HYDROFOIL_99",
            }
        )
        self.assertFalse(ctx.cert_known)
        self.assertFalse(ctx.vessel_known)
        self.assertEqual(ctx.cert_rank, 0)
        codes = {d.code for d in ctx.diagnostics}
        self.assertIn("UNKNOWN_CERT_PRESERVED", codes)
        self.assertIn("UNKNOWN_VESSEL_FLAGGED", codes)

    def test_missing_skipper_id_raises(self) -> None:
        with self.assertRaises(SkipperRequestError) as cm:
            self.svc.prepare({"skipper_id": "   ", "vessel_class": "j70"})
        self.assertEqual(cm.exception.code, "MISSING_SKIPPER_ID")

    def test_inverted_window_raises(self) -> None:
        with self.assertRaises(SkipperRequestError) as cm:
            self.svc.prepare(
                {
                    "skipper_id": "SKP-105",
                    "slot_start": "2026-12-06T12:00:00Z",
                    "slot_end": "2026-12-06T11:00:00Z",
                }
            )
        self.assertEqual(cm.exception.code, "INVERTED_SAILING_WINDOW")

    def test_preferred_sectors_deduplicated_and_uppercased(self) -> None:
        ctx = self.svc.prepare(
            {
                "skipper_id": "SKP-106",
                "preferred_sectors": ["inner bay", "INNER_BAY", "outer-channel"],
            }
        )
        self.assertEqual(ctx.preferred_sectors, ("INNER_BAY", "OUTER_CHANNEL"))


if __name__ == "__main__":
    unittest.main()
