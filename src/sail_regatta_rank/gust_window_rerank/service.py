"""Half-open gale warning exclusion and time-decay breeze reranking service."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Sequence

from .contracts import (
    ExcludedLegRecord,
    GaleWarningWindow,
    GustRerankCandidate,
    GustRerankResult,
    GustRerankedLeg,
    RegattaTimeDecayConfig,
)


def parse_utc_instant(raw: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp string or datetime into canonical UTC."""
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=timezone.utc) if raw.tzinfo is None else raw.astimezone(timezone.utc)
    text = str(raw).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def half_open_intervals_overlap(
    start_a: datetime, end_a: datetime, start_b: datetime, end_b: datetime
) -> bool:
    """Strict half-open overlap test for [start_a, end_a) and [start_b, end_b)."""
    return start_a < end_b and start_b < end_a


class GustWindowRerankService:
    """Filters gale-window overlaps strictly and applies time-decay breeze weighting."""

    def __init__(self, config: RegattaTimeDecayConfig | None = None) -> None:
        self._config = config or RegattaTimeDecayConfig()
        self._cache: dict[str, GustRerankResult] = {}
        self._invalidation_count = 0

    @property
    def config(self) -> RegattaTimeDecayConfig:
        return self._config

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    def update_config(self, new_config: RegattaTimeDecayConfig) -> None:
        if new_config.config_hash != self._config.config_hash:
            self._cache.clear()
            self._invalidation_count += 1
        self._config = new_config

    def invalidate_cache(self, new_config_hash: str, new_policy_version: int) -> int:
        """Broadcast hook invoked by regatta_policy_vault when active policy changes."""
        cleared = len(self._cache)
        self._cache.clear()
        self._invalidation_count += 1
        self._config = RegattaTimeDecayConfig(
            config_hash=new_config_hash,
            policy_version=new_policy_version,
            half_life_hours=self._config.half_life_hours,
            prime_breeze_boost=self._config.prime_breeze_boost,
            min_clearance_knots=self._config.min_clearance_knots,
            max_safe_gust_knots=self._config.max_safe_gust_knots,
            ideal_breeze_low_knots=self._config.ideal_breeze_low_knots,
            ideal_breeze_high_knots=self._config.ideal_breeze_high_knots,
        )
        return cleared

    def _normalize_warnings(
        self, warnings: Sequence[GaleWarningWindow]
    ) -> tuple[list[tuple[GaleWarningWindow, datetime, datetime]], list[str]]:
        valid: list[tuple[GaleWarningWindow, datetime, datetime]] = []
        conflicts: list[str] = []
        seen_by_scope: dict[tuple[str, str | None], list[tuple[str, datetime, datetime]]] = {}

        for win in warnings:
            try:
                g_start = parse_utc_instant(win.gale_start)
                g_end = parse_utc_instant(win.gale_end)
            except ValueError:
                conflicts.append(f"MALFORMED_WARNING_TIMESTAMP:{win.warning_id}")
                continue
            if g_end <= g_start:
                conflicts.append(f"INVERTED_WARNING_WINDOW:{win.warning_id}")
                continue

            scope_key = (win.sector.upper(), win.leg_id)
            for prev_id, prev_s, prev_e in seen_by_scope.get(scope_key, ()):
                if half_open_intervals_overlap(g_start, g_end, prev_s, prev_e):
                    conflicts.append(f"OVERLAPPING_WARNINGS:{prev_id}+{win.warning_id}")
            seen_by_scope.setdefault(scope_key, []).append((win.warning_id, g_start, g_end))
            valid.append((win, g_start, g_end))
        return valid, conflicts

    def _cache_key(
        self,
        candidates: Sequence[GustRerankCandidate],
        warnings: Sequence[GaleWarningWindow],
        slot_start_utc: datetime,
        slot_end_utc: datetime,
        skipper_max_gust: float,
        config: RegattaTimeDecayConfig | None = None,
    ) -> str:
        effective = config or self._config
        payload = {
            "config_hash": effective.config_hash,
            "slot_start": slot_start_utc.isoformat(),
            "slot_end": slot_end_utc.isoformat(),
            "skipper_max_gust": round(skipper_max_gust, 4),
            "candidates": [
                (c.leg_id, c.sector, round(c.safety_score, 6), round(c.gust_knots, 4), c.forecast_updated_at)
                for c in candidates
            ],
            "warnings": [
                (w.warning_id, w.sector, w.leg_id, w.gale_start, w.gale_end, round(w.peak_gust_knots, 4))
                for w in warnings
            ],
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        return f"{effective.config_hash}:{digest[:24]}"

    def rerank(
        self,
        candidates: Sequence[GustRerankCandidate],
        warnings: Sequence[GaleWarningWindow],
        slot_start: str | datetime,
        slot_end: str | datetime,
        skipper_max_gust_knots: float = 28.0,
        use_cache: bool = True,
        config: RegattaTimeDecayConfig | None = None,
    ) -> GustRerankResult:
        """Exclude legs overlapping [gale_start, gale_end) and apply breeze decay weights.

        A request-scoped ``config`` pins the policy version for this order so a
        concurrent rollback cannot change gust caps/decay mid-order.
        """
        effective_config = config or self._config
        slot_start_utc = parse_utc_instant(slot_start)
        slot_end_utc = parse_utc_instant(slot_end)
        if slot_end_utc <= slot_start_utc:
            raise ValueError("slot_end must be strictly after slot_start")

        cache_key = self._cache_key(
            candidates,
            warnings,
            slot_start_utc,
            slot_end_utc,
            skipper_max_gust_knots,
            effective_config,
        )
        if use_cache and cache_key in self._cache:
            cached = self._cache[cache_key]
            return GustRerankResult(
                config_hash=cached.config_hash,
                policy_version=cached.policy_version,
                slot_start_utc=cached.slot_start_utc,
                slot_end_utc=cached.slot_end_utc,
                reranked_legs=cached.reranked_legs,
                excluded_legs=cached.excluded_legs,
                warning_conflicts=cached.warning_conflicts,
                cache_hit=True,
            )

        norm_warnings, warning_conflicts = self._normalize_warnings(warnings)
        effective_gust_cap = min(skipper_max_gust_knots, effective_config.max_safe_gust_knots)

        surviving: list[GustRerankedLeg] = []
        excluded: list[ExcludedLegRecord] = []

        for cand in candidates:
            hitting_ids: list[str] = []
            max_warning_gust = 0.0
            for win, g_start, g_end in norm_warnings:
                scope_match = (win.leg_id is not None and win.leg_id == cand.leg_id) or (
                    win.leg_id is None and (win.sector == "*" or win.sector.upper() == cand.sector.upper())
                )
                if not scope_match:
                    continue
                if half_open_intervals_overlap(slot_start_utc, slot_end_utc, g_start, g_end):
                    hitting_ids.append(win.warning_id)
                    max_warning_gust = max(max_warning_gust, win.peak_gust_knots)

            if hitting_ids:
                excluded.append(
                    ExcludedLegRecord(
                        leg_id=cand.leg_id,
                        sector=cand.sector,
                        reason_code="GALE_WINDOW_OVERLAP",
                        warning_ids=tuple(sorted(hitting_ids)),
                        detail=f"Sailing window overlaps active gale warning(s) up to {max_warning_gust:.1f} kt.",
                    )
                )
                continue

            if cand.gust_knots > effective_gust_cap:
                excluded.append(
                    ExcludedLegRecord(
                        leg_id=cand.leg_id,
                        sector=cand.sector,
                        reason_code="GUST_CEILING_EXCEEDED",
                        warning_ids=(),
                        detail=(
                            f"Observed gust {cand.gust_knots:.1f} kt exceeds effective cap "
                            f"{effective_gust_cap:.1f} kt."
                        ),
                    )
                )
                continue

            try:
                updated_utc = parse_utc_instant(cand.forecast_updated_at)
                age_hours = max(0.0, (slot_start_utc - updated_utc).total_seconds() / 3600.0)
            except ValueError:
                age_hours = 12.0

            half_life = max(0.25, effective_config.half_life_hours)
            decay_weight = math.exp(-math.log(2.0) * (age_hours / half_life))

            # Ideal training breeze window provides a modest stability uplift.
            if effective_config.ideal_breeze_low_knots <= cand.gust_knots <= effective_config.ideal_breeze_high_knots:
                breeze_bonus = effective_config.prime_breeze_boost
            else:
                clearance = effective_gust_cap - cand.gust_knots
                if clearance < effective_config.min_clearance_knots:
                    breeze_bonus = -0.15
                else:
                    breeze_bonus = 0.04

            reranked_score = round(cand.safety_score * (0.55 + 0.45 * decay_weight) + breeze_bonus * decay_weight, 8)
            surviving.append(
                GustRerankedLeg(
                    leg_id=cand.leg_id,
                    sector=cand.sector,
                    base_safety_score=cand.safety_score,
                    decay_weight=round(decay_weight, 8),
                    breeze_bonus=round(breeze_bonus, 6),
                    reranked_score=reranked_score,
                    forecast_age_hours=round(age_hours, 4),
                    metadata=cand.metadata,
                )
            )

        surviving.sort(key=lambda item: (-item.reranked_score, -item.base_safety_score, item.leg_id))
        result = GustRerankResult(
            config_hash=effective_config.config_hash,
            policy_version=effective_config.policy_version,
            slot_start_utc=slot_start_utc,
            slot_end_utc=slot_end_utc,
            reranked_legs=tuple(surviving),
            excluded_legs=tuple(excluded),
            warning_conflicts=tuple(warning_conflicts),
            cache_hit=False,
        )
        if use_cache:
            self._cache[cache_key] = result
        return result
