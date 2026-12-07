"""Data contracts for sea-leg safety ranking, calibration, and OOD assessment."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


DEFAULT_KNOWN_VESSELS: frozenset[str] = frozenset(
    {
        "J70_KEELBOAT",
        "BENETEAU_34",
        "FAREAST_28R",
        "CATAMARAN_40",
        "LASER_DINGHY",
        "OPTIMIST_YOUTH",
    }
)


@dataclass(frozen=True)
class RankerCalibrationConfig:
    """Versioned calibration and OOD gating configuration."""

    config_hash: str = "policy-v1-seed"
    policy_version: int = 1
    temperature: float = 1.15
    ood_energy_threshold: float = -1.25
    max_safe_gust_knots: float = 30.0
    max_safe_swell_m: float = 2.6
    known_vessel_classes: frozenset[str] = DEFAULT_KNOWN_VESSELS
    sea_state_weight: float = 0.55

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "temperature": self.temperature,
            "ood_energy_threshold": self.ood_energy_threshold,
            "max_safe_gust_knots": self.max_safe_gust_knots,
            "max_safe_swell_m": self.max_safe_swell_m,
            "known_vessel_classes": sorted(self.known_vessel_classes),
            "sea_state_weight": self.sea_state_weight,
        }


@dataclass(frozen=True)
class LegCandidateInput:
    """Candidate sea leg passed into the safety ranker (supports padding slots in batches)."""

    leg_id: str
    sector: str
    base_logit: float
    sea_state_index: float = 0.0
    gust_knots: float = 14.0
    swell_height_m: float = 0.8
    min_depth_m: float = 3.0
    vessel_draft_m: float = 1.45
    vessel_class: str = "J70_KEELBOAT"
    cert_rank: int = 2
    min_cert_rank: int = 1
    buoy_visibility: float = 0.9
    is_padding: bool = False

    @classmethod
    def padding_slot(cls, slot_idx: int, sentinel_logit: float = 9999.0) -> "LegCandidateInput":
        return cls(
            leg_id=f"__PAD_{slot_idx}__",
            sector="__PAD__",
            base_logit=sentinel_logit,
            sea_state_index=sentinel_logit,
            gust_knots=0.0,
            swell_height_m=0.0,
            min_depth_m=0.0,
            vessel_draft_m=0.0,
            vessel_class="__PAD__",
            is_padding=True,
        )


@dataclass(frozen=True)
class OodAssessment:
    """Helmholtz free-energy and domain guardrail assessment for a request."""

    ood_rejected: bool
    free_energy: float
    energy_threshold: float
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ood_rejected": self.ood_rejected,
            "free_energy": self.free_energy,
            "energy_threshold": self.energy_threshold,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class RankedLegScore:
    """Calibrated probability and composite safety score for a single valid sea leg."""

    leg_id: str
    sector: str
    raw_logit: float
    calibrated_prob: float
    safety_score: float
    rank_pos: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "leg_id": self.leg_id,
            "sector": self.sector,
            "raw_logit": self.raw_logit,
            "calibrated_prob": self.calibrated_prob,
            "safety_score": self.safety_score,
            "rank_pos": self.rank_pos,
        }


@dataclass(frozen=True)
class SafetyRankResult:
    """Single-request safety ranking output with OOD status and config provenance."""

    request_id: str
    config_hash: str
    policy_version: int
    logsumexp: float
    ood: OodAssessment
    ranked_legs: tuple[RankedLegScore, ...]
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "logsumexp": self.logsumexp,
            "ood": self.ood.to_dict(),
            "ranked_legs": [item.to_dict() for item in self.ranked_legs],
            "cache_hit": self.cache_hit,
        }


@dataclass(frozen=True)
class BatchRankResult:
    """Batch-invariant ranking result across multiple padded requests."""

    config_hash: str
    results: tuple[SafetyRankResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "results": [r.to_dict() for r in self.results],
        }


@dataclass(frozen=True)
class CalibrationAudit:
    """Expected Calibration Error audit before and after temperature scaling."""

    raw_ece: float
    calibrated_ece: float
    optimal_temperature: float
    num_samples: int
    num_bins: int
