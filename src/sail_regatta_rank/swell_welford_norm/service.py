"""Single-pass Welford standardization service for swell, gust, and leg distance."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from .contracts import (
    DEFAULT_EPSILON,
    NormalizedLegFeatures,
    SeaLegTelemetry,
    TELEMETRY_CHANNELS,
    WelfordChannelStats,
    WelfordNormReport,
    ZERO_VARIANCE_CUTOFF,
)


class _OnlineAccumulator:
    """Mutable Welford accumulator keeping running mean and sum of squared deviations."""

    __slots__ = ("channel", "count", "mean", "m2")

    def __init__(self, channel: str) -> None:
        self.channel = channel
        self.count = 0
        self.mean = 0.0
        self.m2 = 0.0

    def update(self, value: float) -> None:
        if not math.isfinite(value):
            raise ValueError(f"Non-finite telemetry value in channel {self.channel}: {value!r}")
        self.count += 1
        delta = value - self.mean
        self.mean += delta / self.count
        delta2 = value - self.mean
        self.m2 += delta * delta2

    def freeze(self, eps: float) -> WelfordChannelStats:
        if self.count == 0:
            return WelfordChannelStats(
                channel=self.channel,
                count=0,
                mean=0.0,
                m2=0.0,
                variance=0.0,
                std_eff=math.sqrt(eps),
                zero_variance=True,
            )
        variance = max(0.0, self.m2 / self.count)
        zero_var = self.count < 2 or variance <= ZERO_VARIANCE_CUTOFF
        std_eff = math.sqrt(variance + eps)
        return WelfordChannelStats(
            channel=self.channel,
            count=self.count,
            mean=self.mean,
            m2=max(0.0, self.m2),
            variance=variance,
            std_eff=std_eff,
            zero_variance=zero_var,
        )


class SwellWelfordNormService:
    """Computes numerically stable Welford feature normalization with zero-variance protection."""

    def __init__(self, eps: float = DEFAULT_EPSILON) -> None:
        if eps <= 0.0 or not math.isfinite(eps):
            raise ValueError(f"eps must be a positive finite float, got {eps!r}")
        self._eps = eps

    @property
    def eps(self) -> float:
        return self._eps

    def fit_stats(self, legs: Iterable[SeaLegTelemetry]) -> dict[str, WelfordChannelStats]:
        """Fit single-pass Welford channel statistics across a collection of sea legs."""
        accumulators = {ch: _OnlineAccumulator(ch) for ch in TELEMETRY_CHANNELS}
        for leg in legs:
            for ch in TELEMETRY_CHANNELS:
                accumulators[ch].update(leg.channel_value(ch))
        return {ch: acc.freeze(self._eps) for ch, acc in accumulators.items()}

    def transform_leg(
        self, leg: SeaLegTelemetry, stats_by_channel: dict[str, WelfordChannelStats]
    ) -> NormalizedLegFeatures:
        """Normalize a single sea leg using precomputed frozen channel statistics."""
        raw_values: dict[str, float] = {}
        z_scores: dict[str, float] = {}
        flags: list[str] = []

        for ch in TELEMETRY_CHANNELS:
            raw_val = leg.channel_value(ch)
            if not math.isfinite(raw_val):
                raise ValueError(f"Non-finite value for {leg.leg_id}.{ch}: {raw_val!r}")
            raw_values[ch] = raw_val
            st = stats_by_channel.get(ch)
            if st is None or st.count == 0:
                z_scores[ch] = 0.0
                flags.append(f"MISSING_STATS:{ch}")
                continue
            if st.zero_variance:
                # Constant channel across the cohort: short-circuit to 0.0 cleanly instead of dividing by zero.
                z_scores[ch] = 0.0
                flags.append(f"ZERO_VARIANCE_CHANNEL:{ch}")
            else:
                z_scores[ch] = (raw_val - st.mean) / st.std_eff

        sea_state_index = (
            -0.42 * z_scores["swell_height_m"]
            - 0.38 * z_scores["gust_knots"]
            - 0.15 * z_scores["tidal_drift_knots"]
            + 0.25 * z_scores["depth_margin_m"]
            - 0.08 * z_scores["distance_nm"]
        )

        return NormalizedLegFeatures(
            leg_id=leg.leg_id,
            sector=leg.sector,
            raw_values=raw_values,
            z_scores=z_scores,
            sea_state_index=round(sea_state_index, 8),
            channel_flags=tuple(flags),
        )

    def normalize_batch(
        self,
        legs: Sequence[SeaLegTelemetry],
        reference_stats: dict[str, WelfordChannelStats] | None = None,
    ) -> WelfordNormReport:
        """Fit (if no reference stats given) and transform a cohort of sea-leg telemetry records."""
        if not legs:
            empty_stats = {
                ch: WelfordChannelStats(
                    channel=ch,
                    count=0,
                    mean=0.0,
                    m2=0.0,
                    variance=0.0,
                    std_eff=math.sqrt(self._eps),
                    zero_variance=True,
                )
                for ch in TELEMETRY_CHANNELS
            }
            return WelfordNormReport(
                stats_by_channel=empty_stats,
                normalized_legs=(),
                diagnostics=("EMPTY_TELEMETRY_BATCH",),
            )

        stats = reference_stats if reference_stats is not None else self.fit_stats(legs)
        normalized = tuple(self.transform_leg(leg, stats) for leg in legs)
        diagnostics: list[str] = []
        for ch in TELEMETRY_CHANNELS:
            if stats[ch].zero_variance:
                diagnostics.append(f"ZERO_VARIANCE_CHANNEL:{ch}")
        return WelfordNormReport(
            stats_by_channel=stats,
            normalized_legs=normalized,
            diagnostics=tuple(diagnostics),
        )
