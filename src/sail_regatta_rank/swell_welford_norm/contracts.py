"""Data contracts for single-pass Welford sea-leg telemetry normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


TELEMETRY_CHANNELS: tuple[str, ...] = (
    "swell_height_m",
    "gust_knots",
    "distance_nm",
    "tidal_drift_knots",
    "depth_margin_m",
)

DEFAULT_EPSILON: float = 1e-9
ZERO_VARIANCE_CUTOFF: float = 1e-12


@dataclass(frozen=True)
class SeaLegTelemetry:
    """Physical hydrographic and wind telemetry observed for a candidate sea leg."""

    leg_id: str
    sector: str
    swell_height_m: float
    gust_knots: float
    distance_nm: float
    tidal_drift_knots: float = 0.5
    depth_margin_m: float = 1.5
    buoy_visibility: float = 0.9

    def channel_value(self, channel: str) -> float:
        return float(getattr(self, channel))

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SeaLegTelemetry":
        return cls(
            leg_id=str(payload["leg_id"]),
            sector=str(payload.get("sector", "INNER_BAY")),
            swell_height_m=float(payload.get("swell_height_m", 0.0)),
            gust_knots=float(payload.get("gust_knots", 0.0)),
            distance_nm=float(payload.get("distance_nm", 0.0)),
            tidal_drift_knots=float(payload.get("tidal_drift_knots", 0.5)),
            depth_margin_m=float(payload.get("depth_margin_m", 1.5)),
            buoy_visibility=float(payload.get("buoy_visibility", 0.9)),
        )


@dataclass(frozen=True)
class WelfordChannelStats:
    """Running or frozen single-pass Welford summary statistics for one telemetry channel."""

    channel: str
    count: int
    mean: float
    m2: float
    variance: float
    std_eff: float
    zero_variance: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "count": self.count,
            "mean": self.mean,
            "m2": self.m2,
            "variance": self.variance,
            "std_eff": self.std_eff,
            "zero_variance": self.zero_variance,
        }


@dataclass(frozen=True)
class NormalizedLegFeatures:
    """Standardized telemetry features and composite physical calm index for a leg."""

    leg_id: str
    sector: str
    raw_values: dict[str, float]
    z_scores: dict[str, float]
    sea_state_index: float
    channel_flags: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "leg_id": self.leg_id,
            "sector": self.sector,
            "raw_values": dict(self.raw_values),
            "z_scores": dict(self.z_scores),
            "sea_state_index": self.sea_state_index,
            "channel_flags": list(self.channel_flags),
        }


@dataclass(frozen=True)
class WelfordNormReport:
    """Batch normalization output carrying per-channel Welford diagnostics."""

    stats_by_channel: dict[str, WelfordChannelStats]
    normalized_legs: tuple[NormalizedLegFeatures, ...]
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stats_by_channel": {k: v.to_dict() for k, v in self.stats_by_channel.items()},
            "normalized_legs": [item.to_dict() for item in self.normalized_legs],
            "diagnostics": list(self.diagnostics),
        }
