"""Hash-chained ledger service with config_hash view invalidation and os.replace export."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Sequence

from .contracts import (
    GENESIS_HASH,
    LedgerExportReceipt,
    LedgerSummaryView,
    LedgerVerificationReport,
    SailLedgerEntry,
)


def compute_entry_hash(prev_hash: str, payload: dict[str, Any]) -> str:
    """Compute SHA-256 link hash combining previous hash and canonical decision payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    material = f"{prev_hash}|{canonical}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


class SailRankLedgerService:
    """Persists final route shortlists and gale exclusions into a tamper-evident WAL ledger."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        active_config_hash: str = "policy-v1-seed",
        active_policy_version: int = 1,
    ) -> None:
        self._db_path = str(db_path)
        self._active_config_hash = active_config_hash
        self._active_policy_version = active_policy_version
        self._view_cache: dict[str, LedgerSummaryView] = {}
        self._invalidation_count = 0
        self._conn = sqlite3.connect(self._db_path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS rank_ledger (
                seq_no INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_id TEXT NOT NULL UNIQUE,
                request_id TEXT NOT NULL,
                skipper_id TEXT NOT NULL,
                config_hash TEXT NOT NULL,
                policy_version INTEGER NOT NULL,
                selected_leg_ids_json TEXT NOT NULL,
                excluded_legs_json TEXT NOT NULL,
                ood_rejected INTEGER NOT NULL,
                ood_reasons_json TEXT NOT NULL,
                quota_summary_json TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

    def close(self) -> None:
        self._conn.close()

    @property
    def active_config_hash(self) -> str:
        return self._active_config_hash

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    @property
    def view_cache_size(self) -> int:
        return len(self._view_cache)

    def invalidate_cache(self, new_config_hash: str, new_policy_version: int) -> int:
        """Broadcast hook invoked by regatta_policy_vault when active policy rotates."""
        cleared = len(self._view_cache)
        self._view_cache.clear()
        self._invalidation_count += 1
        self._active_config_hash = new_config_hash
        self._active_policy_version = new_policy_version
        return cleared

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> SailLedgerEntry:
        return SailLedgerEntry(
            seq_no=int(row["seq_no"]),
            entry_id=str(row["entry_id"]),
            request_id=str(row["request_id"]),
            skipper_id=str(row["skipper_id"]),
            config_hash=str(row["config_hash"]),
            policy_version=int(row["policy_version"]),
            selected_leg_ids=tuple(json.loads(row["selected_leg_ids_json"])),
            excluded_legs=tuple(json.loads(row["excluded_legs_json"])),
            ood_rejected=bool(row["ood_rejected"]),
            ood_reasons=tuple(json.loads(row["ood_reasons_json"])),
            quota_summary=json.loads(row["quota_summary_json"]),
            prev_hash=str(row["prev_hash"]),
            entry_hash=str(row["entry_hash"]),
            created_at=str(row["created_at"]),
        )

    def append_decision(
        self,
        request_id: str,
        skipper_id: str,
        config_hash: str,
        policy_version: int,
        selected_leg_ids: Sequence[str],
        excluded_legs: Sequence[dict[str, Any]],
        ood_rejected: bool,
        ood_reasons: Sequence[str],
        quota_summary: dict[str, int],
    ) -> SailLedgerEntry:
        """Append a ranked regatta shortlist and exclusion record to the hash chain."""
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            last = self._conn.execute(
                "SELECT seq_no, entry_hash FROM rank_ledger ORDER BY seq_no DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(last["entry_hash"]) if last is not None else GENESIS_HASH
            next_seq = (int(last["seq_no"]) + 1) if last is not None else 1
            entry_id = f"LEDGER-{next_seq:06d}-{request_id}"

            payload = {
                "entry_id": entry_id,
                "request_id": request_id,
                "skipper_id": skipper_id,
                "config_hash": config_hash,
                "policy_version": policy_version,
                "selected_leg_ids": list(selected_leg_ids),
                "excluded_legs": [dict(x) for x in excluded_legs],
                "ood_rejected": bool(ood_rejected),
                "ood_reasons": list(ood_reasons),
                "quota_summary": dict(quota_summary),
                "created_at": now_iso,
            }
            entry_hash = compute_entry_hash(prev_hash, payload)
            self._conn.execute(
                """
                INSERT INTO rank_ledger (
                    entry_id, request_id, skipper_id, config_hash, policy_version,
                    selected_leg_ids_json, excluded_legs_json, ood_rejected,
                    ood_reasons_json, quota_summary_json, prev_hash, entry_hash, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    request_id,
                    skipper_id,
                    config_hash,
                    policy_version,
                    json.dumps(list(selected_leg_ids)),
                    json.dumps([dict(x) for x in excluded_legs], sort_keys=True),
                    1 if ood_rejected else 0,
                    json.dumps(list(ood_reasons)),
                    json.dumps(dict(quota_summary), sort_keys=True),
                    prev_hash,
                    entry_hash,
                    now_iso,
                ),
            )
            inserted = self._conn.execute(
                "SELECT * FROM rank_ledger WHERE entry_id = ?", (entry_id,)
            ).fetchone()
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

        self._view_cache.clear()
        return self._row_to_entry(inserted)

    def list_entries(self, limit: int = 50) -> list[SailLedgerEntry]:
        rows = self._conn.execute(
            "SELECT * FROM rank_ledger ORDER BY seq_no DESC LIMIT ?", (max(1, limit),)
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def get_summary_view(self, use_cache: bool = True) -> LedgerSummaryView:
        """Return cached summary view scoped to active config_hash."""
        if use_cache and self._active_config_hash in self._view_cache:
            cached = self._view_cache[self._active_config_hash]
            return LedgerSummaryView(
                config_hash=cached.config_hash,
                policy_version=cached.policy_version,
                total_entries=cached.total_entries,
                active_config_entries=cached.active_config_entries,
                ood_rejected_count=cached.ood_rejected_count,
                total_excluded_legs=cached.total_excluded_legs,
                latest_entry_hash=cached.latest_entry_hash,
                cache_hit=True,
            )

        rows = self._conn.execute("SELECT * FROM rank_ledger ORDER BY seq_no ASC").fetchall()
        entries = [self._row_to_entry(r) for r in rows]
        active_entries = [e for e in entries if e.config_hash == self._active_config_hash]
        ood_count = sum(1 for e in entries if e.ood_rejected)
        excl_count = sum(len(e.excluded_legs) for e in entries)
        latest_hash = entries[-1].entry_hash if entries else GENESIS_HASH

        summary = LedgerSummaryView(
            config_hash=self._active_config_hash,
            policy_version=self._active_policy_version,
            total_entries=len(entries),
            active_config_entries=len(active_entries),
            ood_rejected_count=ood_count,
            total_excluded_legs=excl_count,
            latest_entry_hash=latest_hash,
            cache_hit=False,
        )
        if use_cache:
            self._view_cache[self._active_config_hash] = summary
        return summary

    def verify_hash_chain(self) -> LedgerVerificationReport:
        """Verify prev_hash linkage and SHA-256 payload digest for every ledger row."""
        rows = self._conn.execute("SELECT * FROM rank_ledger ORDER BY seq_no ASC").fetchall()
        expected_prev = GENESIS_HASH
        for row in rows:
            entry = self._row_to_entry(row)
            if entry.prev_hash != expected_prev:
                return LedgerVerificationReport(
                    valid=False,
                    total_entries=len(rows),
                    broken_seq_no=entry.seq_no,
                    reason=f"prev_hash mismatch at seq_no={entry.seq_no}",
                )
            payload = {
                "entry_id": entry.entry_id,
                "request_id": entry.request_id,
                "skipper_id": entry.skipper_id,
                "config_hash": entry.config_hash,
                "policy_version": entry.policy_version,
                "selected_leg_ids": list(entry.selected_leg_ids),
                "excluded_legs": [dict(x) for x in entry.excluded_legs],
                "ood_rejected": bool(entry.ood_rejected),
                "ood_reasons": list(entry.ood_reasons),
                "quota_summary": dict(entry.quota_summary),
                "created_at": entry.created_at,
            }
            recomputed = compute_entry_hash(expected_prev, payload)
            if entry.entry_hash != recomputed:
                return LedgerVerificationReport(
                    valid=False,
                    total_entries=len(rows),
                    broken_seq_no=entry.seq_no,
                    reason=f"entry_hash mismatch at seq_no={entry.seq_no}",
                )
            expected_prev = entry.entry_hash

        return LedgerVerificationReport(valid=True, total_entries=len(rows), broken_seq_no=None, reason="OK")

    def export_json_atomic(self, output_path: str | Path) -> LedgerExportReceipt:
        """Export ledger snapshot atomically via same-directory tempfile + fsync + os.replace."""
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = self._conn.execute("SELECT * FROM rank_ledger ORDER BY seq_no ASC").fetchall()
        entries = [self._row_to_entry(r).to_dict() for r in rows]
        verification = self.verify_hash_chain()

        doc = {
            "exported_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "active_config_hash": self._active_config_hash,
            "active_policy_version": self._active_policy_version,
            "chain_valid": verification.valid,
            "entry_count": len(entries),
            "entries": entries,
        }
        encoded = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()

        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".sail_ledger_", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(tmp_fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        return LedgerExportReceipt(
            output_path=str(target),
            entry_count=len(entries),
            bytes_written=len(encoded),
            sha256=digest,
            config_hash=self._active_config_hash,
        )
