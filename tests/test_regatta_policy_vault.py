"""Unit tests for regatta_policy_vault."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from sail_regatta_rank.gust_window_rerank import GustRerankCandidate, GustWindowRerankService
from sail_regatta_rank.leg_safety_ranker import LegCandidateInput, LegSafetyRankerService
from sail_regatta_rank.regatta_policy_vault import (
    PolicyPublishRequest,
    PolicyRollbackRequest,
    RegattaPolicyVaultService,
    StalePolicyVersionError,
)
from sail_regatta_rank.sail_rank_ledger import SailRankLedgerService


class TestRegattaPolicyVault(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "policy_vault.db"
        self.vault = RegattaPolicyVaultService(self.db_path)

    def tearDown(self) -> None:
        self.vault.close()
        self._tmpdir.cleanup()

    def test_seed_initializes_version_one_in_wal_mode(self) -> None:
        snap = self.vault.seed_if_empty()
        self.assertEqual(snap.version, 1)
        self.assertEqual(snap.status, "ACTIVE")
        self.assertEqual(len(snap.config_hash), 24)

    def test_optimistic_lock_rejects_stale_version(self) -> None:
        v1 = self.vault.seed_if_empty()
        receipt_v2 = self.vault.publish_policy(
            PolicyPublishRequest(
                expected_version=v1.version,
                sector_weights={"INNER_BAY": "0.50", "OUTER_CHANNEL": "0.50"},
                temperature=1.35,
                ood_energy_threshold=-1.1,
                max_safe_gust_knots=26.0,
                author="duty_officer_a",
                note="Tighten gust cap",
            )
        )
        self.assertEqual(receipt_v2.snapshot.version, 2)

        with self.assertRaises(StalePolicyVersionError) as cm:
            self.vault.publish_policy(
                PolicyPublishRequest(
                    expected_version=1,
                    sector_weights={"INNER_BAY": "1.0"},
                    temperature=1.0,
                    ood_energy_threshold=-1.0,
                    max_safe_gust_knots=22.0,
                    author="duty_officer_b",
                )
            )
        self.assertEqual(cm.exception.code, "STALE_VERSION_CONFLICT")
        self.assertEqual(cm.exception.actual_version, 2)
        self.assertEqual(self.vault.get_active_policy().version, 2)

    def test_monotonic_rollback_restores_prior_parameters_with_new_version(self) -> None:
        v1 = self.vault.seed_if_empty()
        r2 = self.vault.publish_policy(
            PolicyPublishRequest(
                expected_version=1,
                sector_weights={"INNER_BAY": "0.70", "OUTER_CHANNEL": "0.30"},
                temperature=1.80,
                ood_energy_threshold=-0.9,
                max_safe_gust_knots=24.0,
                note="Temporary storm stance",
            )
        )
        r3 = self.vault.rollback_to(
            PolicyRollbackRequest(expected_version=r2.snapshot.version, target_version=1, note="Storm cleared")
        )
        self.assertEqual(r3.snapshot.version, 3)
        self.assertEqual(r3.snapshot.status, "ACTIVE")
        self.assertEqual(r3.snapshot.sector_weights, v1.sector_weights)
        self.assertAlmostEqual(r3.snapshot.temperature, v1.temperature)
        self.assertNotEqual(r3.snapshot.config_hash, r2.snapshot.config_hash)

    def test_broadcast_invalidates_three_downstream_subscribers(self) -> None:
        v1 = self.vault.seed_if_empty()
        ranker = LegSafetyRankerService()
        reranker = GustWindowRerankService()
        ledger = SailRankLedgerService(":memory:", active_config_hash=v1.config_hash)

        self.vault.register_subscriber("leg_safety_ranker", ranker)
        self.vault.register_subscriber("gust_window_rerank", reranker)
        self.vault.register_subscriber("sail_rank_ledger", ledger)

        # Populate caches in all three subscribers before publishing v2.
        ranker.score_request("R1", [LegCandidateInput("L1", "INNER_BAY", 3.1)], use_cache=True)
        reranker.rerank(
            [GustRerankCandidate("L1", "INNER_BAY", 0.8, 14.0, "2026-12-06T09:00:00Z")],
            (),
            "2026-12-06T10:00:00Z",
            "2026-12-06T12:00:00Z",
            use_cache=True,
        )
        ledger.get_summary_view(use_cache=True)

        self.assertEqual(ranker.cache_size, 1)
        self.assertEqual(reranker.cache_size, 1)
        self.assertEqual(ledger.view_cache_size, 1)

        receipt = self.vault.publish_policy(
            PolicyPublishRequest(
                expected_version=1,
                sector_weights={"INNER_BAY": "0.40", "OUTER_CHANNEL": "0.60"},
                temperature=1.25,
                ood_energy_threshold=-1.2,
                max_safe_gust_knots=29.0,
            )
        )
        self.assertEqual(receipt.invalidated_modules["leg_safety_ranker"], 1)
        self.assertEqual(receipt.invalidated_modules["gust_window_rerank"], 1)
        self.assertEqual(receipt.invalidated_modules["sail_rank_ledger"], 1)
        self.assertEqual(ranker.cache_size, 0)
        self.assertEqual(reranker.cache_size, 0)
        self.assertEqual(ledger.view_cache_size, 0)
        self.assertEqual(ledger.active_config_hash, receipt.snapshot.config_hash)
        ledger.close()

    def test_stale_rollback_raises_conflict(self) -> None:
        self.vault.seed_if_empty()
        self.vault.publish_policy(
            PolicyPublishRequest(
                expected_version=1,
                sector_weights={"INNER_BAY": "1.0"},
                temperature=1.1,
                ood_energy_threshold=-1.2,
                max_safe_gust_knots=25.0,
            )
        )
        with self.assertRaises(StalePolicyVersionError):
            self.vault.rollback_to(PolicyRollbackRequest(expected_version=1, target_version=1))

    def test_invalid_sector_weights_rejected(self) -> None:
        self.vault.seed_if_empty()
        with self.assertRaises(ValueError):
            self.vault.publish_policy(
                PolicyPublishRequest(
                    expected_version=1,
                    sector_weights={"INNER_BAY": "-0.5"},
                    temperature=1.0,
                    ood_energy_threshold=-1.2,
                    max_safe_gust_knots=25.0,
                )
            )

    def test_list_versions_preserves_full_history(self) -> None:
        self.vault.seed_if_empty()
        self.vault.publish_policy(
            PolicyPublishRequest(
                expected_version=1,
                sector_weights={"INNER_BAY": "0.6", "OUTER_CHANNEL": "0.4"},
                temperature=1.2,
                ood_energy_threshold=-1.2,
                max_safe_gust_knots=27.0,
            )
        )
        versions = self.vault.list_versions()
        self.assertEqual([v.version for v in versions], [1, 2])
        self.assertEqual(versions[0].status, "SUPERSEDED")
        self.assertEqual(versions[1].status, "ACTIVE")


if __name__ == "__main__":
    unittest.main()
