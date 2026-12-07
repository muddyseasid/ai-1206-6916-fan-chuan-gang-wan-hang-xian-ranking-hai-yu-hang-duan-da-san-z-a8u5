"""Contracts for sliding-window sea-sector diversification and quota conservation."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class SectorQuotaSpec:
    """Target weight and optional capacity bounds for one maritime training sector."""

    sector: str
    weight: Decimal
    min_slots: int = 0
    max_slots: int | None = None

    @classmethod
    def from_raw(
        cls, sector: str, weight: Decimal | str | float | int, min_slots: int = 0, max_slots: int | None = None
    ) -> "SectorQuotaSpec":
        dec_weight = weight if isinstance(weight, Decimal) else Decimal(str(weight))
        return cls(sector=sector, weight=dec_weight, min_slots=min_slots, max_slots=max_slots)


@dataclass(frozen=True)
class SectorMixInput:
    """Eligible sea leg candidate entering sector diversification."""

    leg_id: str
    sector: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class QuotaAllocationReport:
    """Exact Decimal Hamilton largest-remainder allocation report."""

    total_slots: int
    allocated_by_sector: dict[str, int]
    exact_shares: dict[str, str]
    remainders: dict[str, str]
    conservation_ok: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_slots": self.total_slots,
            "allocated_by_sector": dict(self.allocated_by_sector),
            "exact_shares": dict(self.exact_shares),
            "remainders": dict(self.remainders),
            "conservation_ok": self.conservation_ok,
        }


@dataclass(frozen=True)
class DiversifiedLegItem:
    """Final diversified route leg with slot position and relaxation flag."""

    leg_id: str
    sector: str
    score: float
    slot_index: int
    window_relaxed: bool = False
    quota_fallback: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "leg_id": self.leg_id,
            "sector": self.sector,
            "score": self.score,
            "slot_index": self.slot_index,
            "window_relaxed": self.window_relaxed,
            "quota_fallback": self.quota_fallback,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class VacantSlotRecord:
    """A deliberately empty slot on the departure order decided by the diversity planner."""

    slot_index: int
    reason_code: str
    detail: str
    planned_sector: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_index": self.slot_index,
            "reason_code": self.reason_code,
            "detail": self.detail,
            "planned_sector": self.planned_sector,
        }


@dataclass(frozen=True)
class SectorMixResult:
    """Output of sector quota allocation and sliding-window non-clustering."""

    items: tuple[DiversifiedLegItem, ...]
    quota_report: QuotaAllocationReport
    actual_counts: dict[str, int]
    consecutive_violations: int
    diagnostics: tuple[str, ...] = field(default_factory=tuple)
    requested_slots: int = 0
    vacant_slots: tuple[VacantSlotRecord, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "quota_report": self.quota_report.to_dict(),
            "actual_counts": dict(self.actual_counts),
            "consecutive_violations": self.consecutive_violations,
            "diagnostics": list(self.diagnostics),
            "requested_slots": self.requested_slots,
            "filled_slots": len(self.items),
            "vacant_slots": [slot.to_dict() for slot in self.vacant_slots],
            "vacant_slot_count": len(self.vacant_slots),
        }
