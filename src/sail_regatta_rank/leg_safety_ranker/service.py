"""Numerically stable sea-leg safety ranker with OOD rejection and batch invariance."""

from __future__ import annotations

from decimal import Decimal, localcontext
import hashlib
import json
import math
from typing import Sequence

from .contracts import (
    BatchRankResult,
    CalibrationAudit,
    LegCandidateInput,
    OodAssessment,
    RankedLegScore,
    RankerCalibrationConfig,
    SafetyRankResult,
)


def stable_logsumexp(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute T * log(sum(exp(x / T))) using max-shift to prevent exp overflow/underflow."""
    if temperature <= 0.0 or not math.isfinite(temperature):
        raise ValueError(f"temperature must be positive finite, got {temperature!r}")
    if not logits:
        return 0.0
    scaled = [float(x) / temperature for x in logits]
    m = max(scaled)
    if not math.isfinite(m):
        raise ValueError("Non-finite logit encountered in stable_logsumexp")
    acc = sum(math.exp(v - m) for v in scaled)
    return temperature * (m + math.log(acc))


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute temperature-scaled Softmax probabilities via max-shifted exponentials."""
    if temperature <= 0.0 or not math.isfinite(temperature):
        raise ValueError(f"temperature must be positive finite, got {temperature!r}")
    if not logits:
        return []
    scaled = [float(x) / temperature for x in logits]
    m = max(scaled)
    exps = [math.exp(v - m) for v in scaled]
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / len(logits)
        return [uniform] * len(logits)
    return [val / denom for val in exps]


def decimal_logsumexp_softmax_oracle(
    logits: Sequence[float], temperature: float = 1.0, precision: int = 60
) -> tuple[float, list[float]]:
    """High-precision Decimal reference oracle for numerical verification."""
    if not logits:
        return 0.0, []
    with localcontext() as ctx:
        ctx.prec = precision
        t_dec = Decimal(str(temperature))
        scaled = [Decimal(str(x)) / t_dec for x in logits]
        m = max(scaled)
        exps = [(v - m).exp() for v in scaled]
        denom = sum(exps)
        lse = float(t_dec * (m + denom.ln()))
        probs = [float(e / denom) for e in exps]
    return lse, probs


class LegSafetyRankerService:
    """Ranks candidate sea legs with calibrated safety probabilities and OOD gating."""

    def __init__(self, config: RankerCalibrationConfig | None = None) -> None:
        self._config = config or RankerCalibrationConfig()
        self._cache: dict[str, SafetyRankResult] = {}
        self._invalidation_count = 0

    @property
    def config(self) -> RankerCalibrationConfig:
        return self._config

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    def update_config(self, new_config: RankerCalibrationConfig) -> None:
        if new_config.config_hash != self._config.config_hash:
            self._cache.clear()
            self._invalidation_count += 1
        self._config = new_config

    def invalidate_cache(self, new_config_hash: str, new_policy_version: int) -> int:
        """Broadcast hook invoked by regatta_policy_vault upon policy publish or rollback."""
        cleared = len(self._cache)
        self._cache.clear()
        self._invalidation_count += 1
        self._config = RankerCalibrationConfig(
            config_hash=new_config_hash,
            policy_version=new_policy_version,
            temperature=self._config.temperature,
            ood_energy_threshold=self._config.ood_energy_threshold,
            max_safe_gust_knots=self._config.max_safe_gust_knots,
            max_safe_swell_m=self._config.max_safe_swell_m,
            known_vessel_classes=self._config.known_vessel_classes,
            sea_state_weight=self._config.sea_state_weight,
        )
        return cleared

    def _compute_raw_logit(self, leg: LegCandidateInput, config: RankerCalibrationConfig | None = None) -> float:
        cfg = config or self._config
        keel_clearance = leg.min_depth_m - leg.vessel_draft_m
        clearance_term = 0.45 * min(keel_clearance, 2.5) if keel_clearance >= 0.4 else -6.0
        cert_term = 0.25 if leg.cert_rank >= leg.min_cert_rank else -3.5
        visibility_term = 0.35 * max(0.0, min(1.0, leg.buoy_visibility))
        return (
            leg.base_logit
            + cfg.sea_state_weight * leg.sea_state_index
            + clearance_term
            + cert_term
            + visibility_term
        )

    def _assess_ood(
        self,
        valid_legs: Sequence[LegCandidateInput],
        logits: Sequence[float],
        lse: float,
        config: RankerCalibrationConfig | None = None,
    ) -> OodAssessment:
        cfg = config or self._config
        reasons: list[str] = []
        free_energy = -lse if valid_legs else 0.0

        if not valid_legs:
            reasons.append("OOD_EMPTY_CANDIDATE_POOL")
        else:
            if free_energy > cfg.ood_energy_threshold:
                reasons.append("OOD_FREE_ENERGY_EXCEEDED")
            unknown_vessels = sorted(
                {
                    leg.vessel_class
                    for leg in valid_legs
                    if leg.vessel_class not in cfg.known_vessel_classes
                }
            )
            if unknown_vessels:
                reasons.append("OOD_UNKNOWN_VESSEL")
            max_gust = max(leg.gust_knots for leg in valid_legs)
            max_swell = max(leg.swell_height_m for leg in valid_legs)
            if max_gust > cfg.max_safe_gust_knots or max_swell > cfg.max_safe_swell_m:
                reasons.append("OOD_EXTREME_METEO")
            if all((leg.min_depth_m - leg.vessel_draft_m) < 0.3 for leg in valid_legs):
                reasons.append("OOD_INSUFFICIENT_UNDERKEEL_CLEARANCE")

        return OodAssessment(
            ood_rejected=bool(reasons),
            free_energy=round(free_energy, 8),
            energy_threshold=cfg.ood_energy_threshold,
            reasons=tuple(reasons),
        )

    def _request_cache_key(
        self,
        request_id: str,
        valid_legs: Sequence[LegCandidateInput],
        config: RankerCalibrationConfig | None = None,
    ) -> str:
        effective = config or self._config
        payload = {
            "config_hash": effective.config_hash,
            "request_id": request_id,
            "legs": [
                (
                    leg.leg_id,
                    leg.sector,
                    round(leg.base_logit, 6),
                    round(leg.sea_state_index, 6),
                    round(leg.gust_knots, 4),
                    round(leg.swell_height_m, 4),
                    round(leg.vessel_draft_m, 4),
                    leg.vessel_class,
                    leg.cert_rank,
                )
                for leg in valid_legs
            ],
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        return f"{effective.config_hash}:{digest[:24]}"

    def score_request(
        self,
        request_id: str,
        candidates: Sequence[LegCandidateInput],
        use_cache: bool = True,
        config: RankerCalibrationConfig | None = None,
    ) -> SafetyRankResult:
        """Score a single skipper request while masking out any padding slots beforehand.

        A request-scoped ``config`` pins the policy version for this order so a
        concurrent publish/rollback broadcast cannot swap calibration mid-request;
        when omitted the service's current broadcast config is used.
        """
        effective_config = config or self._config
        valid_legs = [leg for leg in candidates if not leg.is_padding]
        cache_key = self._request_cache_key(request_id, valid_legs, effective_config)
        if use_cache and cache_key in self._cache:
            cached = self._cache[cache_key]
            return SafetyRankResult(
                request_id=cached.request_id,
                config_hash=cached.config_hash,
                policy_version=cached.policy_version,
                logsumexp=cached.logsumexp,
                ood=cached.ood,
                ranked_legs=cached.ranked_legs,
                cache_hit=True,
            )

        if not valid_legs:
            ood = self._assess_ood(valid_legs, (), 0.0, effective_config)
            result = SafetyRankResult(
                request_id=request_id,
                config_hash=effective_config.config_hash,
                policy_version=effective_config.policy_version,
                logsumexp=0.0,
                ood=ood,
                ranked_legs=(),
                cache_hit=False,
            )
            if use_cache:
                self._cache[cache_key] = result
            return result

        # Each request computes logits, max-shift, logsumexp, and softmax in strict isolation.
        raw_logits = [self._compute_raw_logit(leg, effective_config) for leg in valid_legs]
        lse = stable_logsumexp(raw_logits, temperature=effective_config.temperature)
        probs = stable_softmax(raw_logits, temperature=effective_config.temperature)
        ood = self._assess_ood(valid_legs, raw_logits, lse, effective_config)

        scored_pairs: list[tuple[LegCandidateInput, float, float, float]] = []
        for leg, logit, prob in zip(valid_legs, raw_logits, probs):
            # Combine calibrated probability with margin-adjusted safety tie-breaker.
            safety_score = round(0.75 * prob + 0.25 * (1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, logit))))), 8)
            scored_pairs.append((leg, logit, prob, safety_score))

        scored_pairs.sort(key=lambda item: (-item[3], -item[1], item[0].leg_id))
        ranked = tuple(
            RankedLegScore(
                leg_id=leg.leg_id,
                sector=leg.sector,
                raw_logit=round(logit, 8),
                calibrated_prob=round(prob, 8),
                safety_score=score,
                rank_pos=idx,
            )
            for idx, (leg, logit, prob, score) in enumerate(scored_pairs, start=1)
        )

        result = SafetyRankResult(
            request_id=request_id,
            config_hash=effective_config.config_hash,
            policy_version=effective_config.policy_version,
            logsumexp=round(lse, 8),
            ood=ood,
            ranked_legs=ranked,
            cache_hit=False,
        )
        if use_cache:
            self._cache[cache_key] = result
        return result

    def score_batch(
        self,
        batch_requests: Sequence[tuple[str, Sequence[LegCandidateInput]]],
        use_cache: bool = False,
    ) -> BatchRankResult:
        """Evaluate mixed-length padded requests with guaranteed batch invariance."""
        results = tuple(
            self.score_request(request_id=req_id, candidates=cands, use_cache=use_cache)
            for req_id, cands in batch_requests
        )
        return BatchRankResult(config_hash=self._config.config_hash, results=results)

    @staticmethod
    def compute_ece(
        probs: Sequence[float], labels: Sequence[int], num_bins: int = 10
    ) -> float:
        """Compute Expected Calibration Error across uniform confidence bins."""
        if not probs or len(probs) != len(labels):
            return 0.0
        n = len(probs)
        ece = 0.0
        for b in range(num_bins):
            lo = b / num_bins
            hi = (b + 1) / num_bins
            indices = [
                i
                for i, p in enumerate(probs)
                if (lo <= p <= hi if b == num_bins - 1 else lo <= p < hi)
            ]
            if not indices:
                continue
            avg_conf = sum(probs[i] for i in indices) / len(indices)
            avg_acc = sum(1.0 if labels[i] > 0 else 0.0 for i in indices) / len(indices)
            ece += (len(indices) / n) * abs(avg_acc - avg_conf)
        return round(ece, 8)

    def fit_temperature_grid(
        self,
        logit_groups: Sequence[Sequence[float]],
        label_groups: Sequence[Sequence[int]],
        temp_grid: Sequence[float] | None = None,
    ) -> CalibrationAudit:
        """Find temperature minimizing NLL/ECE over validation regatta candidate groups."""
        if temp_grid is None:
            temp_grid = [round(0.4 + 0.1 * i, 2) for i in range(1, 31)]

        raw_probs: list[float] = []
        flat_labels: list[int] = []
        for logits, labels in zip(logit_groups, label_groups):
            raw_probs.extend(stable_softmax(logits, temperature=1.0))
            flat_labels.extend(labels)

        raw_ece = self.compute_ece(raw_probs, flat_labels)
        best_temp = 1.0
        best_nll = float("inf")
        best_ece = raw_ece

        for temp in temp_grid:
            cal_probs: list[float] = []
            nll = 0.0
            for logits, labels in zip(logit_groups, label_groups):
                probs = stable_softmax(logits, temperature=temp)
                cal_probs.extend(probs)
                for p, lbl in zip(probs, labels):
                    if lbl > 0:
                        nll -= math.log(max(1e-12, p))
            ece = self.compute_ece(cal_probs, flat_labels)
            if nll < best_nll - 1e-12 or (abs(nll - best_nll) <= 1e-12 and ece < best_ece):
                best_nll = nll
                best_temp = temp
                best_ece = ece

        return CalibrationAudit(
            raw_ece=raw_ece,
            calibrated_ece=best_ece,
            optimal_temperature=best_temp,
            num_samples=len(flat_labels),
            num_bins=10,
        )
