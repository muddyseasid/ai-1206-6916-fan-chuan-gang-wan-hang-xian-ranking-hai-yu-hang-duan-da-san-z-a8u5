"""End-to-end integration tests for sail_regatta_rank pipeline, CLI, and HTTP API."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from sail_regatta_rank import SailRegattaOrchestrator
from sail_regatta_rank.cli import main as cli_main
from sail_regatta_rank.http_api import create_http_server
from sail_regatta_rank.regatta_policy_vault import StalePolicyVersionError


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestEndToEndSailPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "regatta_e2e.db"
        self.orch = SailRegattaOrchestrator(
            db_path=self.db_path, config_dir=PROJECT_ROOT / "configs"
        )

    def tearDown(self) -> None:
        self.orch.close()
        self._tmpdir.cleanup()

    def test_full_pipeline_excludes_gale_windows_and_balances_sectors(self) -> None:
        warnings = json.loads(
            (PROJECT_ROOT / "sample_data" / "gale_windows_dirty.json").read_text(encoding="utf-8")
        )["warnings"]
        res = self.orch.rank_regatta_routes(
            raw_request={
                "request_id": "E2E-REQ-01",
                "skipper_id": "SKP-E2E-1",
                "cert_level": "沿岸船长",
                "vessel_class": "博纳多34",
                "slot_start": "2026-12-06T10:00:00Z",
                "slot_end": "2026-12-06T12:00:00Z",
            },
            gale_warnings=warnings,
            top_k=5,
        )
        self.assertFalse(res["ood_rejected"])
        self.assertEqual(len(res["final_shortlist"]), 5)
        self.assertEqual(res["sector_mix"]["consecutive_violations"], 0)
        self.assertTrue(res["sector_mix"]["quota_report"]["conservation_ok"])
        excluded_ids = {item["leg_id"] for item in res["gust_rerank"]["excluded_legs"]}
        self.assertIn("LEG-OS-501", excluded_ids)
        self.assertIn("LEG-RC-402", excluded_ids)
        # Touching boundary [16:00+08, 18:00+08) == [08:00Z, 10:00Z) must NOT exclude HEADLAND_PASS.
        self.assertNotIn("LEG-HP-301", excluded_ids)
        self.assertTrue(self.orch.ledger.verify_hash_chain().valid)

    def test_policy_mutation_invalidates_downstream_caches(self) -> None:
        req = {
            "request_id": "E2E-CACHE-01",
            "skipper_id": "SKP-CACHE",
            "cert_level": "RYA_COASTAL",
            "vessel_class": "J70_KEELBOAT",
            "slot_start": "2026-12-06T10:00:00Z",
            "slot_end": "2026-12-06T12:00:00Z",
        }
        first = self.orch.rank_regatta_routes(req, top_k=5)
        self.orch.ledger.get_summary_view(use_cache=True)
        self.assertGreater(self.orch.safety_ranker.cache_size, 0)
        self.assertGreater(self.orch.gust_rerank.cache_size, 0)
        self.assertGreater(self.orch.ledger.view_cache_size, 0)

        receipt = self.orch.publish_policy(
            {
                "expected_version": first["policy_version"],
                "sector_weights": {
                    "INNER_BAY": "0.50",
                    "OUTER_CHANNEL": "0.20",
                    "HEADLAND_PASS": "0.10",
                    "REEF_CORRIDOR": "0.10",
                    "OPEN_SOUND": "0.10",
                },
                "temperature": 1.40,
                "ood_energy_threshold": -1.10,
                "max_safe_gust_knots": 27.0,
                "note": "Shift balance toward inner bay",
            }
        )
        self.assertEqual(receipt.snapshot.version, 2)
        self.assertEqual(self.orch.safety_ranker.cache_size, 0)
        self.assertEqual(self.orch.gust_rerank.cache_size, 0)
        self.assertEqual(self.orch.ledger.view_cache_size, 0)
        self.assertEqual(self.orch.safety_ranker.config.config_hash, receipt.snapshot.config_hash)
        self.assertEqual(self.orch.gust_rerank.config.config_hash, receipt.snapshot.config_hash)
        self.assertEqual(self.orch.ledger.active_config_hash, receipt.snapshot.config_hash)

    def test_batch_route_scoring_matches_single_request_scores(self) -> None:
        legs_seed = json.loads(
            (PROJECT_ROOT / "configs" / "sea_legs_seed.json").read_text(encoding="utf-8")
        )["legs"]
        batch_out = self.orch.rank_batch_routes(
            [
                {
                    "request_id": "B-1",
                    "vessel_class": "J70_KEELBOAT",
                    "draft_m": 1.45,
                    "candidates": legs_seed[:3] + [{"is_padding": True, "base_logit": 9999.0}],
                },
                {
                    "request_id": "B-2",
                    "vessel_class": "BENETEAU_34",
                    "draft_m": 1.95,
                    "candidates": legs_seed[:5],
                },
            ]
        )
        solo_out = self.orch.rank_batch_routes(
            [
                {
                    "request_id": "B-1",
                    "vessel_class": "J70_KEELBOAT",
                    "draft_m": 1.45,
                    "candidates": legs_seed[:3],
                }
            ]
        )
        r_batch = batch_out["results"][0]
        r_solo = solo_out["results"][0]
        self.assertAlmostEqual(r_batch["logsumexp"], r_solo["logsumexp"], places=6)
        self.assertEqual(
            [x["leg_id"] for x in r_batch["ranked_legs"]],
            [x["leg_id"] for x in r_solo["ranked_legs"]],
        )

    def test_stale_policy_commit_raises_and_preserves_state(self) -> None:
        active = self.orch.policy_vault.get_active_policy()
        with self.assertRaises(StalePolicyVersionError):
            self.orch.publish_policy(
                {
                    "expected_version": active.version + 5,
                    "sector_weights": active.sector_weights,
                    "temperature": 1.1,
                    "ood_energy_threshold": -1.2,
                    "max_safe_gust_knots": 28.0,
                }
            )
        self.assertEqual(self.orch.policy_vault.get_active_policy().version, active.version)

    def test_atomic_ledger_export_roundtrip(self) -> None:
        self.orch.run_demo(PROJECT_ROOT / "sample_data")
        export_file = Path(self._tmpdir.name) / "ledger_dump.json"
        receipt = self.orch.export_ledger(export_file)
        self.assertTrue(export_file.is_file())
        self.assertGreaterEqual(receipt["entry_count"], 1)
        loaded = json.loads(export_file.read_text(encoding="utf-8"))
        self.assertTrue(loaded["chain_valid"])

    def test_http_api_live_roundtrip(self) -> None:
        server, _ = create_http_server(host="127.0.0.1", port=0, orchestrator=self.orch)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["service"], "sail_regatta_rank")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                routes = json.loads(resp.read().decode("utf-8"))["routes"]
                paths = {r["path"] for r in routes}
                self.assertIn("/api/rank/routes", paths)
                self.assertIn("/api/policy/publish", paths)

            rank_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/rank/routes",
                data=json.dumps(
                    {
                        "request": {
                            "request_id": "HTTP-01",
                            "skipper_id": "SKP-HTTP",
                            "cert_level": "RYA_COASTAL",
                            "vessel_class": "J70_KEELBOAT",
                        },
                        "top_k": 4,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(rank_req, timeout=3) as resp:
                ranked = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(ranked["final_shortlist"]), 4)

            stale_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/policy/publish",
                data=json.dumps(
                    {
                        "expected_version": 999,
                        "sector_weights": {"INNER_BAY": "1.0"},
                        "temperature": 1.2,
                        "ood_energy_threshold": -1.2,
                        "max_safe_gust_knots": 28.0,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(stale_req, timeout=3)
            self.assertEqual(cm.exception.code, 409)
        finally:
            server.shutdown()
            server.server_close()

    def test_cli_demo_and_degraded_exit_zero(self) -> None:
        rc_demo = cli_main(
            [
                "--db-path",
                str(self.db_path),
                "--config-dir",
                str(PROJECT_ROOT / "configs"),
                "demo",
                "--sample-dir",
                str(PROJECT_ROOT / "sample_data"),
            ]
        )
        rc_deg = cli_main(
            [
                "--db-path",
                str(self.db_path),
                "--config-dir",
                str(PROJECT_ROOT / "configs"),
                "degraded",
                "--sample-dir",
                str(PROJECT_ROOT / "sample_data"),
            ]
        )
        self.assertEqual(rc_demo, 0)
        self.assertEqual(rc_deg, 0)


if __name__ == "__main__":
    unittest.main()
