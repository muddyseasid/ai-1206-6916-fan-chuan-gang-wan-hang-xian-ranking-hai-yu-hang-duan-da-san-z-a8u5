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
    VacantSlotRecord,
)

#: Diagnostic emitted when the planner deliberately leaves order slots empty
#: instead of force-filling them with a clustered single-sector pool.
DIVERSITY_VACANCY_DECIDED = "DIVERSITY_VACANCY_DECIDED"
#: Vacancy reason: no remaining candidate satisfies the sliding-window rule.
VACANCY_WINDOW_CLUSTER_RISK = "WINDOW_CLUSTER_RISK"
#: Vacancy reason: no eligible supply (or quota) remains for the slot.
VACANCY_NO_ELIGIBLE_SUPPLY = "NO_ELIGIBLE_SUPPLY"


class SectorDivMixerService:
    """Enforces Decimal quota conservation and sliding-window non-clustering across sectors."""

    def __init__(self, window_size: int = 3, max_in_window: int = 1) -> None:
        if window_size < 2:
            raise ValueError("window_size must be at least 2")
        if max_in_window < 1:
            raise ValueError("max_in_window must be at least 1")
        self._window_size = window_size
        self._max_in_window = max_in_window

    @property
    def window_size(self) -> int:
        return self._window_size

    @property
    def max_in_window(self) -> int:
        return self._max_in_window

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

    def window_allows_positions(
        self,
        planned_positions: Sequence[tuple[int, str]],
        slot_index: int,
        candidate_sector: str,
    ) -> bool:
        """Slot-position aware window check.

        Vacant slots occupy their positions but carry no sector, so gaps act as
        spacing between clustered-only sector placements on the departure sheet.
        """
        if self._max_in_window <= 0:
            return False
        window_start = slot_index - (self._window_size - 1)
        count_in_win = sum(
            1
            for pos, sector in planned_positions
            if window_start <= pos < slot_index and sector == candidate_sector
        )
        return count_in_win < self._max_in_window

    @staticmethod
    def _complete_specs(
        candidates: Sequence[SectorMixInput], sector_specs: Sequence[SectorQuotaSpec]
    ) -> tuple[Counter, list[SectorQuotaSpec]]:
        sorted_pool = sorted(candidates, key=lambda c: (-c.score, c.leg_id))
        avail_counts = Counter(c.sector for c in sorted_pool)
        spec_map = {s.sector: s for s in sector_specs}
        full_specs = list(sector_specs)
        for sec in sorted(avail_counts):
            if sec not in spec_map:
                full_specs.append(SectorQuotaSpec.from_raw(sec, "0.01"))
        return avail_counts, full_specs

    def mix_routes_with_vacancies(
        self,
        candidates: Sequence[SectorMixInput],
        sector_specs: Sequence[SectorQuotaSpec],
        top_k: int,
        *,
        allow_cluster_fill: bool = False,
        max_cluster_relaxations: int = 0,
        stop_on_vacancy: bool = False,
    ) -> SectorMixResult:
        """Plan a ``top_k``-slot departure order and let the system leave slots vacant.

        Unlike :meth:`mix_routes` (which conserves every requested slot via
        relaxed fallback passes), this planner only places a leg when it obeys
        both its Decimal quota and the sliding-window non-clustering rule. When
        no diversity-safe placement exists for a slot, the slot is recorded as
        a :class:`VacantSlotRecord`; as the window slides, later slots may still
        receive spaced alternatives. The caller decides whether a bounded number
        of window-relaxed cluster fills is acceptable via
        ``allow_cluster_fill``/``max_cluster_relaxations`` (default: never).
        """
        if top_k <= 0:
            empty_report = self.allocate_sector_quotas(0, sector_specs, {})
            return SectorMixResult(
                items=(),
                quota_report=empty_report,
                actual_counts={},
                consecutive_violations=0,
                diagnostics=("EMPTY_MIX_INPUT",),
                requested_slots=0,
                vacant_slots=(),
            )

        if not candidates:
            empty_report = self.allocate_sector_quotas(0, sector_specs, {})
            return SectorMixResult(
                items=(),
                quota_report=empty_report,
                actual_counts={},
                consecutive_violations=0,
                diagnostics=("EMPTY_MIX_INPUT",),
                requested_slots=top_k,
                vacant_slots=tuple(
                    VacantSlotRecord(
                        slot_index=slot_idx,
                        reason_code=VACANCY_NO_ELIGIBLE_SUPPLY,
                        detail="No eligible sea-leg candidates available for the departure order.",
                    )
                    for slot_idx in range(1, top_k + 1)
                ),
            )

        sorted_pool = sorted(candidates, key=lambda c: (-c.score, c.leg_id))
        avail_counts, full_specs = self._complete_specs(sorted_pool, sector_specs)
        quota_report = self.allocate_sector_quotas(top_k, full_specs, dict(avail_counts))
        remaining_quota = dict(quota_report.allocated_by_sector)

        remaining_pool = list(sorted_pool)
        chosen: list[DiversifiedLegItem] = []
        planned_positions: list[tuple[int, str]] = []
        vacancies: list[VacantSlotRecord] = []
        diags: list[str] = []
        cluster_relaxations = 0

        for slot_idx in range(1, top_k + 1):
            pick_idx = -1
            relaxed_window = False

            # Pass 1: quota-respecting AND sliding-window safe at this sheet position.
            for idx, cand in enumerate(remaining_pool):
                if (
                    remaining_quota.get(cand.sector, 0) > 0
                    and self.window_allows_positions(planned_positions, slot_idx, cand.sector)
                ):
                    pick_idx = idx
                    break

            # Optional bounded relaxation: accept a clustered fill within budget.
            if pick_idx < 0 and allow_cluster_fill and cluster_relaxations < max_cluster_relaxations:
                for idx, cand in enumerate(remaining_pool):
                    if remaining_quota.get(cand.sector, 0) > 0:
                        pick_idx = idx
                        relaxed_window = True
                        cluster_relaxations += 1
                        break

            if pick_idx < 0:
                reason_code, detail, planned_sector = self._vacancy_reason(
                    slot_idx=slot_idx,
                    remaining_pool=remaining_pool,
                    remaining_quota=remaining_quota,
                    planned_positions=planned_positions,
                )
                vacancies.append(
                    VacantSlotRecord(
                        slot_index=slot_idx,
                        reason_code=reason_code,
                        detail=detail,
                        planned_sector=planned_sector,
                    )
                )
                if stop_on_vacancy:
                    for later_idx in range(slot_idx + 1, top_k + 1):
                        vacancies.append(
                            VacantSlotRecord(
                                slot_index=later_idx,
                                reason_code=reason_code,
                                detail=(
                                    f"Slot {later_idx} left vacant by stop-on-clustering policy "
                                    f"after slot {slot_idx} could not be filled without clustering."
                                ),
                                planned_sector=planned_sector,
                            )
                        )
                    break
                continue

            cand = remaining_pool.pop(pick_idx)
            if remaining_quota.get(cand.sector, 0) > 0:
                remaining_quota[cand.sector] -= 1

            if relaxed_window and "DIVERSITY_RELAXED" not in diags:
                diags.append("DIVERSITY_RELAXED")

            chosen.append(
                DiversifiedLegItem(
                    leg_id=cand.leg_id,
                    sector=cand.sector,
                    score=cand.score,
                    slot_index=slot_idx,
                    window_relaxed=relaxed_window,
                    quota_fallback=False,
                    metadata=cand.metadata,
                )
            )
            planned_positions.append((slot_idx, cand.sector))

        if vacancies and DIVERSITY_VACANCY_DECIDED not in diags:
            diags.append(DIVERSITY_VACANCY_DECIDED)

        # Clustering is measured on the sheet's slot positions: two issued lines
        # only count as a consecutive violation when they occupy adjacent slots
        # (vacant gaps between sparse placements break the run).
        consecutive_violations = sum(
            1
            for i in range(1, len(chosen))
            if chosen[i].sector == chosen[i - 1].sector
            and chosen[i].slot_index == chosen[i - 1].slot_index + 1
        )
        actual_counts = dict(Counter(item.sector for item in chosen))
        return SectorMixResult(
            items=tuple(chosen),
            quota_report=quota_report,
            actual_counts=actual_counts,
            consecutive_violations=consecutive_violations,
            diagnostics=tuple(diags),
            requested_slots=top_k,
            vacant_slots=tuple(vacancies),
        )

    def _vacancy_reason(
        self,
        *,
        slot_idx: int,
        remaining_pool: Sequence[SectorMixInput],
        remaining_quota: dict[str, int],
        planned_positions: Sequence[tuple[int, str]],
    ) -> tuple[str, str, str | None]:
        quota_sectors = {
            cand.sector
            for cand in remaining_pool
            if remaining_quota.get(cand.sector, 0) > 0
        }
        if not remaining_pool or not quota_sectors:
            return (
                VACANCY_NO_ELIGIBLE_SUPPLY,
                f"Slot {slot_idx}: no remaining qualified leg holds unconsumed sector quota.",
                None,
            )

        blocked_sectors = sorted(
            sec
            for sec in quota_sectors
            if not self.window_allows_positions(planned_positions, slot_idx, sec)
        )
        if blocked_sectors:
            return (
                VACANCY_WINDOW_CLUSTER_RISK,
                (
                    f"Slot {slot_idx}: sectors {blocked_sectors} would cluster within the "
                    f"sliding window (size={self._window_size}, max_in_window={self._max_in_window}); "
                    "the system leaves this slot vacant instead of forcing a clustered pick."
                ),
                blocked_sectors[0],
            )
        return (
            VACANCY_NO_ELIGIBLE_SUPPLY,
            f"Slot {slot_idx}: no diversity-safe candidate available.",
            None,
        )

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
