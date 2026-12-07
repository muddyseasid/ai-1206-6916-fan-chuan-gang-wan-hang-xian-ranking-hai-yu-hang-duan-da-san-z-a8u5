"""Departure-order issuance service: eligibility gate, UKC annotation, and order assembly."""

from __future__ import annotations

from typing import Any, Sequence

from ..gust_window_rerank.contracts import GustRerankResult
from ..leg_safety_ranker.contracts import SafetyRankResult
from ..regatta_policy_vault.contracts import RegattaPolicySnapshot
from ..sector_div_mixer.contracts import SectorMixResult
from ..skipper_ctx_prep.contracts import PreparedSkipperContext
from .contracts import (
    CREW_QUOTA_INSUFFICIENT,
    DEFAULT_MIN_UNDER_KEEL_CLEARANCE_M,
    CERT_QUALIFICATION_INSUFFICIENT,
    CrewQuotaAssessment,
    DepartureOrder,
    DepartureOrderLine,
    EligibilityReport,
    LegEligibility,
    NO_ELIGIBLE_LEGS,
    ORDER_ISSUED,
    ORDER_OOD_REJECTED,
    ORDER_REJECTED,
    UNDERKEEL_CLEARANCE_INSUFFICIENT,
    VacancyDecision,
    VACANCY_MODE_SPACING,
    crew_assessment_for,
)


class DepartureOrderService:
    """Builds the marked 出航单 after all safety gates and quota planning."""

    def __init__(
        self,
        min_under_keel_clearance_m: float = DEFAULT_MIN_UNDER_KEEL_CLEARANCE_M,
        vacancy_mode: str = VACANCY_MODE_SPACING,
    ) -> None:
        if min_under_keel_clearance_m < 0:
            raise ValueError("min_under_keel_clearance_m cannot be negative")
        self._default_ukc_standard = float(min_under_keel_clearance_m)
        self._vacancy_mode = vacancy_mode

    @property
    def default_ukc_standard_m(self) -> float:
        return self._default_ukc_standard

    @property
    def vacancy_mode(self) -> str:
        return self._vacancy_mode

    def resolve_ukc_standard(self, raw_request: dict[str, Any] | None) -> float:
        """Resolve the UKC standard from a request override or the configured default."""
        payload = raw_request or {}
        for key in (
            "min_under_keel_clearance_m",
            "min_ukc_m",
            "required_under_keel_clearance_m",
            "required_clearance_m",
        ):
            if payload.get(key) is not None:
                value = float(payload[key])
                if value < 0 or value != value:  # NaN guard
                    raise ValueError(f"{key} must be a non-negative finite number")
                return value
        return self._default_ukc_standard

    @staticmethod
    def resolve_vacancy_mode(raw_request: dict[str, Any] | None, default: str = VACANCY_MODE_SPACING) -> str:
        payload = raw_request or {}
        policy = payload.get("vacancy_policy")
        if isinstance(policy, dict) and policy.get("mode"):
            return str(policy["mode"])
        if payload.get("vacancy_mode"):
            return str(payload["vacancy_mode"])
        return default

    def crew_assessment(self, prepared: PreparedSkipperContext) -> CrewQuotaAssessment:
        return crew_assessment_for(prepared)

    def assess_eligibility(
        self,
        prepared: PreparedSkipperContext,
        gust_result: GustRerankResult,
        raw_by_id: dict[str, dict[str, Any]],
        standard_ukc_m: float | None = None,
    ) -> EligibilityReport:
        """Apply hard cert + under-keel-clearance gates to gust-surviving legs.

        This runs BEFORE sector quota allocation so that no ineligible segment can
        occupy a quota slot and later be crossed off the departure order.
        """
        standard = self._default_ukc_standard if standard_ukc_m is None else float(standard_ukc_m)
        records: list[LegEligibility] = []
        for gl in gust_result.reranked_legs:
            raw = raw_by_id.get(gl.leg_id, {})
            min_depth = float(raw.get("min_depth_m", 3.0))
            draft = float(prepared.draft_m)
            ukc = min_depth - draft

            leg_required = raw.get(
                "required_clearance_m",
                raw.get("min_under_keel_clearance_m", raw.get("min_ukc_m")),
            )
            required = standard if leg_required is None else max(standard, float(leg_required))

            min_cert_rank = int(raw.get("min_cert_rank", 1))
            cert_ok = bool(prepared.cert_known and prepared.cert_rank >= min_cert_rank)
            clearance_ok = ukc + 1e-9 >= required

            reasons: list[str] = []
            if not cert_ok:
                reasons.append(CERT_QUALIFICATION_INSUFFICIENT)
            if not clearance_ok:
                reasons.append(UNDERKEEL_CLEARANCE_INSUFFICIENT)

            if reasons:
                detail_parts: list[str] = []
                if not cert_ok:
                    detail_parts.append(
                        f"certificate rank {prepared.cert_rank} ({prepared.cert_level!r}) "
                        f"below leg requirement rank {min_cert_rank}"
                    )
                if not clearance_ok:
                    detail_parts.append(
                        f"under-keel clearance {ukc:.3f}m ({min_depth:.2f}m depth - {draft:.2f}m draft) "
                        f"below required {required:.2f}m"
                    )
                detail = "; ".join(detail_parts)
            else:
                detail = (
                    f"cert rank {prepared.cert_rank}>={min_cert_rank}; "
                    f"UKC {ukc:.3f}m >= required {required:.2f}m"
                )

            catalog_margin = raw.get("depth_margin_m")
            records.append(
                LegEligibility(
                    leg_id=gl.leg_id,
                    name=str(raw.get("name", gl.metadata.get("name", gl.leg_id))),
                    sector=gl.sector,
                    cert_rank=prepared.cert_rank,
                    min_cert_rank=min_cert_rank,
                    cert_known=prepared.cert_known,
                    cert_ok=cert_ok,
                    min_depth_m=min_depth,
                    vessel_draft_m=draft,
                    under_keel_clearance_m=ukc,
                    required_clearance_m=required,
                    clearance_ok=clearance_ok,
                    eligible=not reasons,
                    reasons=tuple(reasons),
                    detail=detail,
                    catalog_depth_margin_m=float(catalog_margin) if catalog_margin is not None else None,
                )
            )

        ineligible = tuple(item for item in records if not item.eligible)
        return EligibilityReport(
            standard_ukc_m=standard,
            assessed_count=len(records),
            eligible_count=len(records) - len(ineligible),
            ineligible=ineligible,
            assessments=tuple(records),
        )

    @staticmethod
    def order_id_for(request_id: str) -> str:
        return f"DO-{request_id}"

    def build_issued_order(
        self,
        *,
        prepared: PreparedSkipperContext,
        crew: CrewQuotaAssessment,
        snapshot: RegattaPolicySnapshot,
        safety_result: SafetyRankResult,
        gust_result: GustRerankResult,
        mix_result: SectorMixResult,
        eligibility: EligibilityReport,
        vacancy_mode: str,
        window_size: int = 3,
        max_in_window: int = 1,
    ) -> DepartureOrder:
        """Assemble the marked departure order from the vacancy-planned mix result."""
        rank_by_id = {rl.leg_id: rl for rl in safety_result.ranked_legs}

        lines: list[DepartureOrderLine] = []
        for sequence, item in enumerate(mix_result.items, start=1):
            meta = dict(item.metadata)
            ukc = float(meta.get("under_keel_clearance_m", meta.get("ukc_m", 0.0)))
            required = float(meta.get("required_clearance_m", eligibility.standard_ukc_m))
            min_depth = float(meta.get("min_depth_m", 0.0))
            draft = float(meta.get("vessel_draft_m", prepared.draft_m))
            min_cert = int(meta.get("min_cert_rank", 1))
            cert_ok = bool(prepared.cert_known and prepared.cert_rank >= min_cert)
            clearance_ok = ukc + 1e-9 >= required
            ranked = rank_by_id.get(item.leg_id)
            lines.append(
                DepartureOrderLine(
                    slot_index=item.slot_index,
                    sequence=sequence,
                    leg_id=item.leg_id,
                    name=str(meta.get("name", item.leg_id)),
                    sector=item.sector,
                    score=float(item.score),
                    safety_score=float(ranked.safety_score) if ranked is not None else meta.get("safety_score"),
                    rank_pos=ranked.rank_pos if ranked is not None else None,
                    min_depth_m=min_depth,
                    vessel_draft_m=draft,
                    under_keel_clearance_m=ukc,
                    required_clearance_m=required,
                    cert_rank=prepared.cert_rank,
                    min_cert_rank=min_cert,
                    cert_ok=cert_ok,
                    clearance_ok=clearance_ok,
                    window_relaxed=item.window_relaxed,
                    quota_fallback=item.quota_fallback,
                    metadata=meta,
                )
            )

        vacancy_reason_codes = tuple(
            sorted({slot.reason_code for slot in mix_result.vacant_slots})
        )
        vacancy_decision = VacancyDecision(
            requested_slots=mix_result.requested_slots,
            filled_slots=len(lines),
            vacant_slots=len(mix_result.vacant_slots),
            mode=vacancy_mode,
            window_size=window_size,
            max_in_window=max_in_window,
            reason_codes=vacancy_reason_codes,
            rule=(
                "Slot-by-slot greedy under Decimal quota and sliding-window "
                "non-clustering; a slot with no diversity-safe qualified pick is "
                "left vacant and later slots may use the sliding gap."
            ),
        )

        version_consistent = (
            safety_result.policy_version == snapshot.version
            and safety_result.config_hash == snapshot.config_hash
            and gust_result.policy_version == snapshot.version
            and gust_result.config_hash == snapshot.config_hash
        )

        diagnostics = tuple(mix_result.diagnostics)
        if eligibility.ineligible and "ELIGIBILITY_GATE_APPLIED" not in diagnostics:
            diagnostics = ("ELIGIBILITY_GATE_APPLIED",) + diagnostics

        return DepartureOrder(
            order_id=self.order_id_for(prepared.request_id),
            request_id=prepared.request_id,
            skipper_id=prepared.skipper_id,
            status=ORDER_ISSUED,
            policy_version=snapshot.version,
            config_hash=snapshot.config_hash,
            version_consistent=version_consistent,
            vessel_class=prepared.vessel_class,
            draft_m=prepared.draft_m,
            cert_level=prepared.cert_level,
            cert_rank=prepared.cert_rank,
            crew=crew,
            requested_top_k=mix_result.requested_slots,
            lines=tuple(lines),
            vacant_slots=tuple(mix_result.vacant_slots),
            eligibility=eligibility,
            vacancy_decision=vacancy_decision,
            sector_weights=dict(snapshot.sector_weights),
            quota_report=mix_result.quota_report.to_dict(),
            actual_counts=dict(mix_result.actual_counts),
            diagnostics=diagnostics,
        )

    def build_rejected_order(
        self,
        *,
        prepared: PreparedSkipperContext,
        crew: CrewQuotaAssessment,
        snapshot: RegattaPolicySnapshot | None,
        status: str,
        rejection_code: str,
        rejection_detail: str,
        requested_top_k: int,
        eligibility: EligibilityReport | None = None,
        diagnostics: Sequence[str] = (),
    ) -> DepartureOrder:
        """Build a refusal sheet (crew shortage, no eligible legs, or OOD)."""
        version = snapshot.version if snapshot is not None else 1
        config_hash = snapshot.config_hash if snapshot is not None else "policy-v1-seed"
        weights = dict(snapshot.sector_weights) if snapshot is not None else {}
        return DepartureOrder(
            order_id=self.order_id_for(prepared.request_id),
            request_id=prepared.request_id,
            skipper_id=prepared.skipper_id,
            status=status,
            policy_version=version,
            config_hash=config_hash,
            version_consistent=True,
            vessel_class=prepared.vessel_class,
            draft_m=prepared.draft_m,
            cert_level=prepared.cert_level,
            cert_rank=prepared.cert_rank,
            crew=crew,
            requested_top_k=requested_top_k,
            lines=(),
            vacant_slots=(),
            eligibility=eligibility,
            vacancy_decision=None,
            sector_weights=weights,
            quota_report=None,
            actual_counts={},
            rejection_code=rejection_code,
            rejection_detail=rejection_detail,
            diagnostics=tuple(diagnostics),
        )

    @staticmethod
    def crew_rejection(prepared: PreparedSkipperContext, crew: CrewQuotaAssessment) -> tuple[str, str]:
        return CREW_QUOTA_INSUFFICIENT, crew.detail

    @staticmethod
    def no_eligible_rejection(eligibility: EligibilityReport) -> tuple[str, str]:
        codes = sorted({code for item in eligibility.ineligible for code in item.reasons})
        return (
            NO_ELIGIBLE_LEGS,
            "No sea leg satisfies both the skipper certification and the minimum "
            f"under-keel clearance standard (gate reasons: {', '.join(codes) or 'none'}); "
            "the departure order cannot be issued with a qualified segment.",
        )

    @staticmethod
    def ood_rejection(reasons: Sequence[str]) -> tuple[str, str]:
        return (
            ORDER_OOD_REJECTED,
            "Safety ranker OOD guard rejected the request: " + ", ".join(reasons),
        )


# Re-exported for callers that prefer the gate constants from the service module.
__all__ = [
    "DepartureOrderService",
    "CREW_QUOTA_INSUFFICIENT",
    "CERT_QUALIFICATION_INSUFFICIENT",
    "UNDERKEEL_CLEARANCE_INSUFFICIENT",
    "NO_ELIGIBLE_LEGS",
    "ORDER_ISSUED",
    "ORDER_REJECTED",
    "ORDER_OOD_REJECTED",
]
