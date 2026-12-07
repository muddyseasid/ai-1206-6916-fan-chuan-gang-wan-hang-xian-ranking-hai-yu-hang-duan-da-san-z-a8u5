"""Contracts for tamper-evident sailing route ranking ledger and atomic JSON export."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


GENESIS_HASH: str = "0" * 64


@dataclass(frozen=True)
class SailLedgerEntry:
    """Immutable hash-chained audit record of a ranking and gale-exclusion decision."""

    seq_no: int
    entry_id: str
    request_id: str
    skipper_id: str
    config_hash: str
    policy_version: int
    selected_leg_ids: tuple[str, ...]
    excluded_legs: tuple[dict[str, Any], ...]
    ood_rejected: bool
    ood_reasons: tuple[str, ...]
    quota_summary: dict[str, int]
    prev_hash: str
    entry_hash: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq_no": self.seq_no,
            "entry_id": self.entry_id,
            "request_id": self.request_id,
            "skipper_id": self.skipper_id,
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "selected_leg_ids": list(self.selected_leg_ids),
            "excluded_legs": [dict(x) for x in self.excluded_legs],
            "ood_rejected": self.ood_rejected,
            "ood_reasons": list(self.ood_reasons),
            "quota_summary": dict(self.quota_summary),
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class LedgerSummaryView:
    """Cached summary view keyed by active config_hash."""

    config_hash: str
    policy_version: int
    total_entries: int
    active_config_entries: int
    ood_rejected_count: int
    total_excluded_legs: int
    latest_entry_hash: str
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "total_entries": self.total_entries,
            "active_config_entries": self.active_config_entries,
            "ood_rejected_count": self.ood_rejected_count,
            "total_excluded_legs": self.total_excluded_legs,
            "latest_entry_hash": self.latest_entry_hash,
            "cache_hit": self.cache_hit,
        }


@dataclass(frozen=True)
class LedgerVerificationReport:
    """Result of full SHA-256 chain integrity verification."""

    valid: bool
    total_entries: int
    broken_seq_no: int | None = None
    reason: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "total_entries": self.total_entries,
            "broken_seq_no": self.broken_seq_no,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class LedgerExportReceipt:
    """Metadata returned by atomic os.replace JSON export."""

    output_path: str
    entry_count: int
    bytes_written: int
    sha256: str
    config_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": self.output_path,
            "entry_count": self.entry_count,
            "bytes_written": self.bytes_written,
            "sha256": self.sha256,
            "config_hash": self.config_hash,
        }
