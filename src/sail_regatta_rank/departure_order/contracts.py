"""Contracts for the harbor training departure order (出航单).

The departure order is the single artifact handed to the training team: every
issued line carries the computed under-keel clearance (富余水深) for the
requesting vessel, every rejected segment carries a qualification/clearance
reason, and every deliberately empty slot carries the system's vacancy decision.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..skipper_ctx_prep.contracts import KNOWN_VESSEL_DEFAULTS, PreparedSkipperContext


#: Order lifecycle statuses.
ORDER_ISSUED = "ISSUED"
ORDER_REJECTED = "REJECTED"
ORDER_OOD_REJECTED = "OOD_REJECTED"

#: Stable rejection / exclusion reason codes (also mirrored in docs/SPEC.md).
CREW_QUOTA_INSUFFICIENT = "CREW_QUOTA_INSUFFICIENT"
CERT_QUALIFICATION_INSUFFICIENT = "CERT_QUALIFICATION_INSUFFICIENT"
UNDERKEEL_CLEARANCE_INSUFFICIENT = "UNDERKEEL_CLEARANCE_INSUFFICIENT"
NO_ELIGIBLE_LEGS = "NO_ELIGIBLE_LEGS"
DIVERSITY_VACANCY_DECIDED = "DIVERSITY_VACANCY_DECIDED"

#: Default minimum required under-keel clearance for a training leg (meters).
#: The standard is overridable per request (``min_under_keel_clearance_m``),
#: per leg (``required_clearance_m``) and via configs/regatta_policy.json.
DEFAULT_MIN_UNDER_KEEL_CLEARANCE_M = 0.5

#: Vacancy scheduling modes.
VACANCY_MODE_SPACING = "spacing"  # fill diversity-safe spaced positions, gap the rest
VACANCY_MODE_STOP = "stop"  # first clustering block stops all further fills
VACANCY_MODE_RELAX_BUDGET = "relax_budget"  # allow a bounded number of cluster fills


def required_crew_for_vessel(vessel_class: str) -> int | None:
    """Return the registered vessel-type crew quota, or ``None`` for an unregistered class."""
    spec = KNOWN_VESSEL_DEFAULTS.get(vessel_class)
    if spec is None:
        return None
    return int(spec["min_crew"])


@dataclass(frozen=True)
class CrewQuotaAssessment:
    """Crew headcount against the vessel-type minimum crew quota."""

    vessel_class: str
    crew_count: int
    required_crew: int | None
    known_vessel: bool
    quota_met: bool
    code: str | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "vessel_class": self.vessel_class,
            "crew_count": self.crew_count,
            "required_crew": self.required_crew,
            "min_crew": self.required_crew,
            "known_vessel": self.known_vessel,
            "quota_met": self.quota_met,
            "crew_quota_met": self.quota_met,
            "code": self.code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class LegEligibility:
    """Certification and under-keel-clearance gate result for one sea leg."""

    leg_id: str
    name: str
    sector: str
    cert_rank: int
    min_cert_rank: int
    cert_known: bool
    cert_ok: bool
    min_depth_m: float
    vessel_draft_m: float
    under_keel_clearance_m: float
    required_clearance_m: float
    clearance_ok: bool
    eligible: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)
    detail: str = ""
    catalog_depth_margin_m: float | None = None

    def to_dict(self) -> dict[str, Any]:
        ukc = round(self.under_keel_clearance_m, 3)
        return {
            "leg_id": self.leg_id,
            "name": self.name,
            "sector": self.sector,
            "cert_rank": self.cert_rank,
            "min_cert_rank": self.min_cert_rank,
            "cert_known": self.cert_known,
            "cert_ok": self.cert_ok,
            "certification_ok": self.cert_ok,
            "min_depth_m": self.min_depth_m,
            "vessel_draft_m": self.vessel_draft_m,
            "under_keel_clearance_m": ukc,
            # Redundant domain aliases so downstream sheets can pick either name.
            "ukc_m": ukc,
            "clearance_m": ukc,
            "depth_margin_m": ukc,
            "catalog_depth_margin_m": self.catalog_depth_margin_m,
            "required_clearance_m": self.required_clearance_m,
            "min_under_keel_clearance_m": self.required_clearance_m,
            "clearance_ok": self.clearance_ok,
            "under_keel_clearance_ok": self.clearance_ok,
            "eligible": self.eligible,
            "qualification_ok": self.eligible,
            "reasons": list(self.reasons),
            "reason_codes": list(self.reasons),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class EligibilityReport:
    """Aggregate eligibility gate report feeding quota allocation."""

    standard_ukc_m: float
    assessed_count: int
    eligible_count: int
    ineligible: tuple[LegEligibility, ...] = field(default_factory=tuple)
    assessments: tuple[LegEligibility, ...] = field(default_factory=tuple)

    def eligibility_by_id(self) -> dict[str, LegEligibility]:
        return {item.leg_id: item for item in self.assessments}

    def to_dict(self) -> dict[str, Any]:
        by_reason: dict[str, int] = {}
        for item in self.ineligible:
            for code in item.reasons:
                by_reason[code] = by_reason.get(code, 0) + 1
        return {
            "min_under_keel_clearance_m": self.standard_ukc_m,
            "standard_ukc_m": self.standard_ukc_m,
            "assessed_count": self.assessed_count,
            "eligible_count": self.eligible_count,
            "ineligible_count": len(self.ineligible),
            "ineligible": [item.to_dict() for item in self.ineligible],
            "excluded_legs": [item.to_dict() for item in self.ineligible],
            "by_reason": dict(sorted(by_reason.items())),
        }


@dataclass(frozen=True)
class VacancyDecision:
    """The system's deterministic decision on how many order slots stay empty."""

    requested_slots: int
    filled_slots: int
    vacant_slots: int
    mode: str
    window_size: int
    max_in_window: int
    reason_codes: tuple[str, ...] = field(default_factory=tuple)
    rule: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_slots": self.requested_slots,
            "requested_top_k": self.requested_slots,
            "filled_slots": self.filled_slots,
            "filled_count": self.filled_slots,
            "vacant_slots": self.vacant_slots,
            "vacant_count": self.vacant_slots,
            "empty_slots": self.vacant_slots,
            "unfilled_slots": self.vacant_slots,
            "mode": self.mode,
            "window_size": self.window_size,
            "max_in_window": self.max_in_window,
            "reason_codes": list(self.reason_codes),
            "rule": self.rule,
        }


@dataclass(frozen=True)
class DepartureOrderLine:
    """One issued line of the departure order with its marked under-keel clearance."""

    slot_index: int
    sequence: int
    leg_id: str
    name: str
    sector: str
    score: float
    safety_score: float | None
    rank_pos: int | None
    min_depth_m: float
    vessel_draft_m: float
    under_keel_clearance_m: float
    required_clearance_m: float
    cert_rank: int
    min_cert_rank: int
    cert_ok: bool
    clearance_ok: bool
    window_relaxed: bool = False
    quota_fallback: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        ukc = round(self.under_keel_clearance_m, 3)
        return {
            "slot_index": self.slot_index,
            "slot_position": self.slot_index,
            "sequence": self.sequence,
            "line_no": self.sequence,
            "leg_id": self.leg_id,
            "name": self.name,
            "sector": self.sector,
            "score": self.score,
            "reranked_score": self.score,
            "safety_score": self.safety_score,
            "rank_pos": self.rank_pos,
            "min_depth_m": self.min_depth_m,
            "vessel_draft_m": self.vessel_draft_m,
            "under_keel_clearance_m": ukc,
            "ukc_m": ukc,
            "clearance_m": ukc,
            "depth_margin_m": ukc,
            "required_clearance_m": self.required_clearance_m,
            "min_under_keel_clearance_m": self.required_clearance_m,
            "cert_rank": self.cert_rank,
            "min_cert_rank": self.min_cert_rank,
            "cert_ok": self.cert_ok,
            "certification_ok": self.cert_ok,
            "clearance_ok": self.clearance_ok,
            "under_keel_clearance_ok": self.clearance_ok,
            "window_relaxed": self.window_relaxed,
            "quota_fallback": self.quota_fallback,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class DepartureOrder:
    """The training-team departure order (出航单) for one ranking request."""

    order_id: str
    request_id: str
    skipper_id: str
    status: str
    policy_version: int
    config_hash: str
    version_consistent: bool
    vessel_class: str
    draft_m: float
    cert_level: str
    cert_rank: int
    crew: CrewQuotaAssessment
    requested_top_k: int
    lines: tuple[DepartureOrderLine, ...] = field(default_factory=tuple)
    vacant_slots: tuple[Any, ...] = field(default_factory=tuple)
    eligibility: EligibilityReport | None = None
    vacancy_decision: VacancyDecision | None = None
    sector_weights: dict[str, str] = field(default_factory=dict)
    quota_report: dict[str, Any] | None = None
    actual_counts: dict[str, int] = field(default_factory=dict)
    rejection_code: str | None = None
    rejection_detail: str = ""
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    @property
    def issued(self) -> bool:
        return self.status == ORDER_ISSUED

    def to_dict(self) -> dict[str, Any]:
        vacant = [slot.to_dict() if hasattr(slot, "to_dict") else dict(slot) for slot in self.vacant_slots]
        return {
            "order_id": self.order_id,
            "departure_order_id": self.order_id,
            "request_id": self.request_id,
            "skipper_id": self.skipper_id,
            "status": self.status,
            "order_status": self.status,
            "issued": self.issued,
            "order_issued": self.issued,
            "rejection_code": self.rejection_code,
            "reject_reason_code": self.rejection_code,
            "rejection_detail": self.rejection_detail,
            "policy_version": self.policy_version,
            "config_hash": self.config_hash,
            "version_consistent": self.version_consistent,
            "version_pin": {
                "policy_version": self.policy_version,
                "config_hash": self.config_hash,
                "stages": ("safety_rank", "gust_rerank", "sector_quota", "ledger"),
            },
            "vessel_class": self.vessel_class,
            "draft_m": self.draft_m,
            "cert_level": self.cert_level,
            "cert_rank": self.cert_rank,
            "crew": self.crew.to_dict(),
            "crew_quota": self.crew.to_dict(),
            "requested_top_k": self.requested_top_k,
            "requested_slots": self.requested_top_k,
            "filled_slot_count": len(self.lines),
            "filled_count": len(self.lines),
            "issued_line_count": len(self.lines),
            "vacant_slot_count": len(vacant),
            "vacant_count": len(vacant),
            "slots": [line.to_dict() for line in self.lines],
            "lines": [line.to_dict() for line in self.lines],
            "legs": [line.to_dict() for line in self.lines],
            "items": [line.to_dict() for line in self.lines],
            "vacant_slots": vacant,
            "empty_slots": vacant,
            "eligibility": self.eligibility.to_dict() if self.eligibility is not None else None,
            "eligibility_report": self.eligibility.to_dict() if self.eligibility is not None else None,
            "vacancy_decision": self.vacancy_decision.to_dict() if self.vacancy_decision is not None else None,
            "sector_weights": dict(self.sector_weights),
            "quota_report": dict(self.quota_report) if self.quota_report is not None else None,
            "quota_summary": dict(self.actual_counts),
            "actual_counts": dict(self.actual_counts),
            "diagnostics": list(self.diagnostics),
        }


def crew_assessment_for(prepared: PreparedSkipperContext) -> CrewQuotaAssessment:
    """Evaluate the crew quota rule for a prepared skipper context."""
    required = required_crew_for_vessel(prepared.vessel_class)
    if required is None:
        # Unregistered vessels are handled by the ranker OOD guard; there is no
        # registered vessel-type crew quota to enforce.
        return CrewQuotaAssessment(
            vessel_class=prepared.vessel_class,
            crew_count=prepared.crew_count,
            required_crew=None,
            known_vessel=prepared.vessel_known,
            quota_met=True,
            code=None,
            detail=(
                f"Vessel class {prepared.vessel_class!r} is not in the registered fleet "
                "crew-quota table; crew quota is not enforced at order issuance."
            ),
        )
    met = prepared.crew_count >= required
    return CrewQuotaAssessment(
        vessel_class=prepared.vessel_class,
        crew_count=prepared.crew_count,
        required_crew=required,
        known_vessel=True,
        quota_met=met,
        code=None if met else CREW_QUOTA_INSUFFICIENT,
        detail=(
            "Crew count "
            f"{prepared.crew_count} is below the {prepared.vessel_class} vessel-type quota "
            f"of {required} crew; departure order refused."
            if not met
            else f"Crew count {prepared.crew_count} meets the {prepared.vessel_class} quota of {required}."
        ),
    )
