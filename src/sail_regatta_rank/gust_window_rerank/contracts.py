"""Contracts for gale-warning half-open window exclusion and breeze time-decay reranking."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class RegattaTimeDecayConfig:
    """Versioned time-decay and gust safety margin configuration."""

    config_hash: str = "policy-v1-seed"
    policy_version: int = 1
    half_life_hours: float = 4.0
    prime_breeze_boost: float = 0.18
    min_clearance_knots: float = 3.0
    max_safe_gust_knots: float = 30.0
    ideal_breeze_low_knots: float = 11.0
    ideal_breeze_high_knots: float = 18.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "half_life_hours": self.half_life_hours,
            "prime_breeze_boost": self.prime_breeze_boost,
            "min_clearance_knots": self.min_clearance_knots,
            "max_safe_gust_knots": self.max_safe_gust_knots,
        }


@dataclass(frozen=True)
class GaleWarningWindow:
    """Strict half-open gale warning interval [gale_start, gale_end)."""

    warning_id: str
    sector: str
    gale_start: str
    gale_end: str
    peak_gust_knots: float
    leg_id: str | None = None
    severity: str = "GALE_ADVISORY"

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "GaleWarningWindow":
        return cls(
            warning_id=str(payload["warning_id"]),
            sector=str(payload.get("sector", "*")),
            gale_start=str(payload["gale_start"]),
            gale_end=str(payload["gale_end"]),
            peak_gust_knots=float(payload.get("peak_gust_knots", 32.0)),
            leg_id=str(payload["leg_id"]) if payload.get("leg_id") else None,
            severity=str(payload.get("severity", "GALE_ADVISORY")),
        )


@dataclass(frozen=True)
class GustRerankCandidate:
    """Candidate sea leg with safety score and forecast freshness metadata."""

    leg_id: str
    sector: str
    safety_score: float
    gust_knots: float
    forecast_updated_at: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExcludedLegRecord:
    """Audit record for a candidate sea leg excluded by gale window or gust ceiling."""

    leg_id: str
    sector: str
    reason_code: str
    warning_ids: tuple[str, ...]
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "leg_id": self.leg_id,
            "sector": self.sector,
            "reason_code": self.reason_code,
            "warning_ids": list(self.warning_ids),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class GustRerankedLeg:
    """Surviving candidate leg with time-decay factor and adjusted score."""

    leg_id: str
    sector: str
    base_safety_score: float
    decay_weight: float
    breeze_bonus: float
    reranked_score: float
    forecast_age_hours: float
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "leg_id": self.leg_id,
            "sector": self.sector,
            "base_safety_score": self.base_safety_score,
            "decay_weight": self.decay_weight,
            "breeze_bonus": self.breeze_bonus,
            "reranked_score": self.reranked_score,
            "forecast_age_hours": self.forecast_age_hours,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class GustRerankResult:
    """Result of half-open gale window filtering and time-decay reranking."""

    config_hash: str
    policy_version: int
    slot_start_utc: datetime
    slot_end_utc: datetime
    reranked_legs: tuple[GustRerankedLeg, ...]
    excluded_legs: tuple[ExcludedLegRecord, ...]
    warning_conflicts: tuple[str, ...] = field(default_factory=tuple)
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "slot_start_utc": self.slot_start_utc.isoformat().replace("+00:00", "Z"),
            "slot_end_utc": self.slot_end_utc.isoformat().replace("+00:00", "Z"),
            "reranked_legs": [item.to_dict() for item in self.reranked_legs],
            "excluded_legs": [item.to_dict() for item in self.excluded_legs],
            "warning_conflicts": list(self.warning_conflicts),
            "cache_hit": self.cache_hit,
        }
