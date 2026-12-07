"""Sea-sector diversification service with Decimal Hamilton largest remainder quotas."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, ROUND_FLOOR
from typing import Sequence

from .contracts import (
    DiversifiedLegItem,
    QuotaAllocationReport,
    SectorMixInput,
    SectorMixResult,
    SectorQuotaSpec,
)


class SectorDivMixerService:
    """Enforces Decimal quota conservation and sliding-window non-clustering across sectors."""

    def __init__(self, window_size: int = 3, max_in_window: int = 1) -> None:
        if window_size < 2:
            raise ValueError("window_size must be at least 2")
        if max_in_window < 1:
            raise ValueError("max_in_window must be at least 1")
        self._window_size = window_size
        self._max_in_window = max_in_window

    def allocate_sector_quotas(
        self,
        total_slots: int,
        specs: Sequence[SectorQuotaSpec],
        available_counts: dict[str, int] | None = None,
    ) -> QuotaAllocationReport:
        """Allocate integer slot quotas via Decimal Hamilton largest-remainder method."""
        if total_slots < 0:
            raise ValueError("total_slots cannot be negative")
        if total_slots == 0 or not specs:
            empty = {s.sector: 0 for s in specs}
            return QuotaAllocationReport(
                total_slots=0,
                allocated_by_sector=empty,
                exact_shares={s.sector: "0" for s in specs},
                remainders={s.sector: "0" for s in specs},
                conservation_ok=True,
            )

        clean_specs = list(specs)
        total_weight = sum((s.weight for s in clean_specs), Decimal("0"))
        if total_weight <= Decimal("0"):
            equal_w = Decimal("1")
            clean_specs = [
                SectorQuotaSpec(
                    sector=s.sector,
                    weight=equal_w,
                    min_slots=s.min_slots,
                    max_slots=s.max_slots,
                )
                for s in clean_specs
            ]
            total_weight = Decimal(len(clean_specs))

        total_dec = Decimal(total_slots)
        exact_shares: dict[str, Decimal] = {}
        floors: dict[str, int] = {}
        remainders: dict[str, Decimal] = {}

        for spec in clean_specs:
            cap = self._sector_upper_cap(spec, available_counts, total_slots)
            raw_share = (total_dec * spec.weight) / total_weight
            exact_shares[spec.sector] = raw_share
            base = int(raw_share.to_integral_value(rounding=ROUND_FLOOR))
            base = max(spec.min_slots, base)
            base = min(cap, base)
            floors[spec.sector] = base
            remainders[spec.sector] = raw_share - Decimal(base)

        # If min_slots pushed sum above total_slots, trim from smallest remainders cleanly.
        allocated = dict(floors)
        while sum(allocated.values()) > total_slots:
            reducible = [
                s.sector for s in clean_specs if allocated[s.sector] > s.min_slots and allocated[s.sector] > 0
            ]
            if not reducible:
                reducible = [s.sector for s in clean_specs if allocated[s.sector] > 0]
            reducible.sort(key=lambda sec: (remainders[sec], sec))
            allocated[reducible[0]] -= 1

        # Distribute remaining slots by descending Decimal remainder (Hamilton method).
        remaining = total_slots - sum(allocated.values())
        if remaining > 0:
            ranked_sectors = sorted(
                clean_specs,
                key=lambda s: (-remainders[s.sector], -s.weight, s.sector),
            )
            progress = True
            while remaining > 0 and progress:
                progress = False
                for spec in ranked_sectors:
                    if remaining <= 0:
                        break
                    cap = self._sector_upper_cap(spec, available_counts, total_slots)
                    if allocated[spec.sector] < cap:
                        allocated[spec.sector] += 1
                        remaining -= 1
                        progress = True

        effective_target = total_slots
        if available_counts is not None:
            max_possible = sum(
                self._sector_upper_cap(s, available_counts, total_slots) for s in clean_specs
            )
            effective_target = min(total_slots, max_possible)

        conservation_ok = sum(allocated.values()) == effective_target
        return QuotaAllocationReport(
            total_slots=effective_target,
            allocated_by_sector=allocated,
            exact_shares={k: str(v.quantize(Decimal("0.000001"))) for k, v in exact_shares.items()},
            remainders={k: str(v.quantize(Decimal("0.000001"))) for k, v in remainders.items()},
            conservation_ok=conservation_ok,
        )

    @staticmethod
    def _sector_upper_cap(
        spec: SectorQuotaSpec, available_counts: dict[str, int] | None, total_slots: int
    ) -> int:
        cap = total_slots if spec.max_slots is None else min(total_slots, spec.max_slots)
        if available_counts is not None:
            cap = min(cap, max(0, available_counts.get(spec.sector, 0)))
        return cap

    def _window_allows(self, selected: Sequence[DiversifiedLegItem], candidate_sector: str) -> bool:
        if not selected:
            return True
        if selected[-1].sector == candidate_sector and self._max_in_window == 1:
            return False
        recent = selected[-(self._window_size - 1) :]
        count_in_win = sum(1 for item in recent if item.sector == candidate_sector)
        return count_in_win < self._max_in_window

    def mix_routes(
        self,
        candidates: Sequence[SectorMixInput],
        sector_specs: Sequence[SectorQuotaSpec],
        top_k: int,
    ) -> SectorMixResult:
        """Select top_k legs balancing Decimal sector quotas and sliding-window diversity."""
        if top_k <= 0 or not candidates:
            empty_report = self.allocate_sector_quotas(0, sector_specs, {})
            return SectorMixResult(
                items=(),
                quota_report=empty_report,
                actual_counts={},
                consecutive_violations=0,
                diagnostics=("EMPTY_MIX_INPUT",),
            )

        sorted_pool = sorted(candidates, key=lambda c: (-c.score, c.leg_id))
        avail_counts = Counter(c.sector for c in sorted_pool)

        # Ensure every sector present in candidates has a spec entry if specs omit any.
        spec_map = {s.sector: s for s in sector_specs}
        full_specs = list(sector_specs)
        for sec in sorted(avail_counts):
            if sec not in spec_map:
                full_specs.append(SectorQuotaSpec.from_raw(sec, "0.01"))

        target_k = min(top_k, len(sorted_pool))
        quota_report = self.allocate_sector_quotas(target_k, full_specs, dict(avail_counts))
        remaining_quota = dict(quota_report.allocated_by_sector)

        remaining_pool = list(sorted_pool)
        chosen: list[DiversifiedLegItem] = []
        diags: list[str] = []

        for slot_idx in range(1, target_k + 1):
            pick_idx = -1
            relaxed_window = False
            quota_fallback = False

            # Pass 1: obeys remaining sector quota AND sliding-window non-clustering.
            for idx, cand in enumerate(remaining_pool):
                if remaining_quota.get(cand.sector, 0) > 0 and self._window_allows(chosen, cand.sector):
                    pick_idx = idx
                    break

            # Pass 2: obeys remaining sector quota even if window constraint must relax.
            if pick_idx < 0:
                for idx, cand in enumerate(remaining_pool):
                    if remaining_quota.get(cand.sector, 0) > 0:
                        pick_idx = idx
                        relaxed_window = True
                        break

            # Pass 3: obeys window constraint from any available sector (when quota pool exhausted).
            if pick_idx < 0:
                for idx, cand in enumerate(remaining_pool):
                    if self._window_allows(chosen, cand.sector):
                        pick_idx = idx
                        quota_fallback = True
                        break

            # Pass 4: absolute fallback to highest-scoring remaining item.
            if pick_idx < 0:
                pick_idx = 0
                relaxed_window = True
                quota_fallback = True

            cand = remaining_pool.pop(pick_idx)
            if remaining_quota.get(cand.sector, 0) > 0:
                remaining_quota[cand.sector] -= 1
            if relaxed_window and "DIVERSITY_RELAXED" not in diags:
                diags.append("DIVERSITY_RELAXED")
            if quota_fallback and "QUOTA_FALLBACK_USED" not in diags:
                diags.append("QUOTA_FALLBACK_USED")

            chosen.append(
                DiversifiedLegItem(
                    leg_id=cand.leg_id,
                    sector=cand.sector,
                    score=cand.score,
                    slot_index=slot_idx,
                    window_relaxed=relaxed_window,
                    quota_fallback=quota_fallback,
                    metadata=cand.metadata,
                )
            )

        consecutive_violations = sum(
            1 for i in range(1, len(chosen)) if chosen[i].sector == chosen[i - 1].sector
        )
        actual_counts = dict(Counter(item.sector for item in chosen))
        return SectorMixResult(
            items=tuple(chosen),
            quota_report=quota_report,
            actual_counts=actual_counts,
            consecutive_violations=consecutive_violations,
            diagnostics=tuple(diags),
        )
