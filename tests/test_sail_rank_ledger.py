"""Unit tests for sail_rank_ledger."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from sail_regatta_rank.sail_rank_ledger import SailRankLedgerService


class TestSailRankLedger(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "ledger.db"
        self.ledger = SailRankLedgerService(self.db_path, active_config_hash="cfg-v1", active_policy_version=1)

    def tearDown(self) -> None:
        self.ledger.close()
        self._tmpdir.cleanup()

    def test_append_and_verify_hash_chain(self) -> None:
        e1 = self.ledger.append_decision(
            request_id="REQ-1",
            skipper_id="SKP-1",
            config_hash="cfg-v1",
            policy_version=1,
            selected_leg_ids=["LEG-IB-101", "LEG-OC-201"],
            excluded_legs=[{"leg_id": "LEG-HP-301", "reason_code": "GALE_WINDOW_OVERLAP"}],
            ood_rejected=False,
            ood_reasons=(),
            quota_summary={"INNER_BAY": 1, "OUTER_CHANNEL": 1},
        )
        e2 = self.ledger.append_decision(
            request_id="REQ-2",
            skipper_id="SKP-2",
            config_hash="cfg-v1",
            policy_version=1,
            selected_leg_ids=(),
            excluded_legs=(),
            ood_rejected=True,
            ood_reasons=("OOD_UNKNOWN_VESSEL",),
            quota_summary={},
        )
        self.assertEqual(e2.prev_hash, e1.entry_hash)
        report = self.ledger.verify_hash_chain()
        self.assertTrue(report.valid)
        self.assertEqual(report.total_entries, 2)

    def test_tampered_row_breaks_hash_chain_verification(self) -> None:
        self.ledger.append_decision(
            request_id="REQ-1",
            skipper_id="SKP-1",
            config_hash="cfg-v1",
            policy_version=1,
            selected_leg_ids=["LEG-IB-101"],
            excluded_legs=(),
            ood_rejected=False,
            ood_reasons=(),
            quota_summary={"INNER_BAY": 1},
        )
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE rank_ledger SET skipper_id = 'TAMPERED' WHERE seq_no = 1")
        conn.commit()
        conn.close()

        report = self.ledger.verify_hash_chain()
        self.assertFalse(report.valid)
        self.assertEqual(report.broken_seq_no, 1)

    def test_atomic_os_replace_json_export(self) -> None:
        self.ledger.append_decision(
            request_id="REQ-EXP",
            skipper_id="SKP-88",
            config_hash="cfg-v1",
            policy_version=1,
            selected_leg_ids=["LEG-IB-101", "LEG-RC-401"],
            excluded_legs=[],
            ood_rejected=False,
            ood_reasons=(),
            quota_summary={"INNER_BAY": 1, "REEF_CORRIDOR": 1},
        )
        out_path = Path(self._tmpdir.name) / "exports" / "regatta_ledger.json"
        receipt = self.ledger.export_json_atomic(out_path)
        self.assertTrue(out_path.is_file())
        self.assertEqual(receipt.entry_count, 1)
        self.assertGreater(receipt.bytes_written, 50)
        leftover_tmps = list(out_path.parent.glob("*.tmp"))
        self.assertEqual(leftover_tmps, [])

        data = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertTrue(data["chain_valid"])
        self.assertEqual(data["entries"][0]["request_id"], "REQ-EXP")

    def test_summary_view_cache_hit_and_config_hash_invalidation(self) -> None:
        self.ledger.append_decision(
            request_id="REQ-S1",
            skipper_id="SKP-1",
            config_hash="cfg-v1",
            policy_version=1,
            selected_leg_ids=["LEG-IB-101"],
            excluded_legs=[],
            ood_rejected=False,
            ood_reasons=(),
            quota_summary={"INNER_BAY": 1},
        )
        v1_first = self.ledger.get_summary_view(use_cache=True)
        v1_second = self.ledger.get_summary_view(use_cache=True)
        self.assertFalse(v1_first.cache_hit)
        self.assertTrue(v1_second.cache_hit)
        self.assertEqual(v1_second.active_config_entries, 1)

        cleared = self.ledger.invalidate_cache("cfg-v2", 2)
        self.assertEqual(cleared, 1)
        v2 = self.ledger.get_summary_view(use_cache=True)
        self.assertFalse(v2.cache_hit)
        self.assertEqual(v2.config_hash, "cfg-v2")
        self.assertEqual(v2.active_config_entries, 0)

    def test_list_entries_orders_newest_first(self) -> None:
        self.ledger.append_decision("R1", "S1", "cfg-v1", 1, ["L1"], [], False, (), {"INNER_BAY": 1})
        self.ledger.append_decision("R2", "S2", "cfg-v1", 1, ["L2"], [], False, (), {"INNER_BAY": 1})
        entries = self.ledger.list_entries(limit=10)
        self.assertEqual([e.request_id for e in entries], ["R2", "R1"])

    def test_empty_ledger_verification_is_valid(self) -> None:
        report = self.ledger.verify_hash_chain()
        self.assertTrue(report.valid)
        self.assertEqual(report.total_entries, 0)

    def test_atomic_export_overwrites_existing_file_cleanly(self) -> None:
        out_path = Path(self._tmpdir.name) / "snapshot.json"
        out_path.write_text("stale content", encoding="utf-8")
        self.ledger.append_decision("R-NEW", "S-NEW", "cfg-v1", 1, ["L1"], [], False, (), {"INNER_BAY": 1})
        self.ledger.export_json_atomic(out_path)
        parsed = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(parsed["entry_count"], 1)


if __name__ == "__main__":
    unittest.main()
