"""Contracts and domain tables for skipper qualification and sailing request cleaning."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


NULL_SENTINELS: frozenset[str] = frozenset(
    {"", "-", "--", "n/a", "na", "null", "none", "nil", "未知", "暂无", "待定"}
)

CERT_RANK_ORDER: dict[str, int] = {
    "RYA_DAY_SKIPPER": 1,
    "ASA_104": 2,
    "CYA_INTERMEDIATE": 2,
    "RYA_COASTAL": 3,
    "ASA_106": 3,
    "OFFSHORE_MASTER": 4,
}

CERT_ALIAS_TABLE: dict[str, str] = {
    "rya day skipper": "RYA_DAY_SKIPPER",
    "day skipper": "RYA_DAY_SKIPPER",
    "日间船长": "RYA_DAY_SKIPPER",
    "初级日间": "RYA_DAY_SKIPPER",
    "rya coastal": "RYA_COASTAL",
    "coastal skipper": "RYA_COASTAL",
    "沿岸船长": "RYA_COASTAL",
    "asa104": "ASA_104",
    "asa 104": "ASA_104",
    "bareboat": "ASA_104",
    "龙骨中级": "ASA_104",
    "asa106": "ASA_106",
    "asa 106": "ASA_106",
    "coastal navigation": "ASA_106",
    "cya intermediate": "CYA_INTERMEDIATE",
    "offshore master": "OFFSHORE_MASTER",
    "yachtmaster offshore": "OFFSHORE_MASTER",
    "离岸大师": "OFFSHORE_MASTER",
    "远洋船长": "OFFSHORE_MASTER",
}

KNOWN_VESSEL_DEFAULTS: dict[str, dict[str, float]] = {
    "J70_KEELBOAT": {"draft_m": 1.45, "max_gust_knots": 26.0, "min_crew": 3.0},
    "BENETEAU_34": {"draft_m": 1.95, "max_gust_knots": 28.0, "min_crew": 4.0},
    "FAREAST_28R": {"draft_m": 1.75, "max_gust_knots": 25.0, "min_crew": 4.0},
    "CATAMARAN_40": {"draft_m": 1.20, "max_gust_knots": 27.0, "min_crew": 4.0},
    "LASER_DINGHY": {"draft_m": 0.78, "max_gust_knots": 20.0, "min_crew": 1.0},
    "OPTIMIST_YOUTH": {"draft_m": 0.62, "max_gust_knots": 15.0, "min_crew": 1.0},
}

VESSEL_ALIAS_TABLE: dict[str, str] = {
    "j70": "J70_KEELBOAT",
    "j/70": "J70_KEELBOAT",
    "j70龙骨": "J70_KEELBOAT",
    "beneteau34": "BENETEAU_34",
    "beneteau 34": "BENETEAU_34",
    "博纳多34": "BENETEAU_34",
    "fareast 28r": "FAREAST_28R",
    "fareast28r": "FAREAST_28R",
    "fe28r": "FAREAST_28R",
    "珐伊28r": "FAREAST_28R",
    "catamaran 40": "CATAMARAN_40",
    "cat40": "CATAMARAN_40",
    "双体40": "CATAMARAN_40",
    "laser": "LASER_DINGHY",
    "ilca": "LASER_DINGHY",
    "激光稳向板": "LASER_DINGHY",
    "op": "OPTIMIST_YOUTH",
    "optimist": "OPTIMIST_YOUTH",
    "op青少年": "OPTIMIST_YOUTH",
}


class SkipperRequestError(ValueError):
    """Raised when a sailing request fails mandatory structural validation."""

    def __init__(self, code: str, message: str, prepared_context: "PreparedSkipperContext | None" = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        # Resolved context attached for domain layers (e.g. departure-order
        # issuance) that prefer to render a rejection sheet instead of raising.
        self.prepared_context = prepared_context


@dataclass(frozen=True)
class PrepDiagnostic:
    """Structured normalization or fallback audit item."""

    field_name: str
    code: str
    detail: str
    original_value: Any = None
    resolved_value: Any = None


@dataclass(frozen=True)
class SkipperRouteRequest:
    """Raw or partially dirty skipper request payload."""

    request_id: str
    skipper_id: str
    cert_raw: Any = None
    vessel_raw: Any = None
    draft_m: Any = None
    max_gust_knots: Any = None
    crew_count: Any = None
    slot_start: Any = None
    slot_end: Any = None
    preferred_sectors: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SkipperRouteRequest":
        sectors = payload.get("preferred_sectors") or ()
        if isinstance(sectors, str):
            sectors = tuple(s.strip() for s in sectors.split(",") if s.strip())
        else:
            sectors = tuple(str(s) for s in sectors)
        return cls(
            request_id=str(payload.get("request_id") or "REQ-AUTO"),
            skipper_id=str(payload.get("skipper_id") or ""),
            cert_raw=payload.get("cert_level", payload.get("cert_raw")),
            vessel_raw=payload.get("vessel_class", payload.get("vessel_raw")),
            draft_m=payload.get("draft_m"),
            max_gust_knots=payload.get("max_gust_knots"),
            crew_count=payload.get("crew_count"),
            slot_start=payload.get("slot_start"),
            slot_end=payload.get("slot_end"),
            preferred_sectors=sectors,
        )


@dataclass(frozen=True)
class PreparedSkipperContext:
    """Validated, normalized skipper context ready for downstream ranking."""

    request_id: str
    skipper_id: str
    cert_level: str
    cert_rank: int
    cert_known: bool
    vessel_class: str
    vessel_known: bool
    draft_m: float
    max_gust_knots: float
    crew_count: int
    slot_start_utc: datetime
    slot_end_utc: datetime
    preferred_sectors: tuple[str, ...]
    diagnostics: tuple[PrepDiagnostic, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "skipper_id": self.skipper_id,
            "cert_level": self.cert_level,
            "cert_rank": self.cert_rank,
            "cert_known": self.cert_known,
            "vessel_class": self.vessel_class,
            "vessel_known": self.vessel_known,
            "draft_m": self.draft_m,
            "max_gust_knots": self.max_gust_knots,
            "crew_count": self.crew_count,
            "slot_start_utc": self.slot_start_utc.isoformat().replace("+00:00", "Z"),
            "slot_end_utc": self.slot_end_utc.isoformat().replace("+00:00", "Z"),
            "preferred_sectors": list(self.preferred_sectors),
            "diagnostics": [
                {
                    "field_name": d.field_name,
                    "code": d.code,
                    "detail": d.detail,
                    "original_value": d.original_value,
                    "resolved_value": d.resolved_value,
                }
                for d in self.diagnostics
            ],
        }
