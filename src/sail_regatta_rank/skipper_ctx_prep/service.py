"""Service implementation for skipper qualification, vessel draft, and window cleaning."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import unicodedata
from typing import Any

from .contracts import (
    CERT_ALIAS_TABLE,
    CERT_RANK_ORDER,
    KNOWN_VESSEL_DEFAULTS,
    NULL_SENTINELS,
    PrepDiagnostic,
    PreparedSkipperContext,
    SkipperRequestError,
    SkipperRouteRequest,
    VESSEL_ALIAS_TABLE,
)

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\xa0]")
_SPACE_RE = re.compile(r"\s+")
_UNIT_SUFFIX_RE = re.compile(r"(?:meters?|m|knots?|kts?|kn|节|米|人)$", re.IGNORECASE)

DEFAULT_FALLBACK_CERT = "RYA_DAY_SKIPPER"
DEFAULT_FALLBACK_VESSEL = "J70_KEELBOAT"
DEFAULT_SLOT_DURATION_HOURS = 2


class SkipperContextPrepService:
    """Sanitizes skipper certifications, vessel classes, drafts, and UTC time windows."""

    def __init__(self, reference_now: datetime | None = None) -> None:
        self._reference_now = (
            reference_now.astimezone(timezone.utc)
            if reference_now is not None
            else datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
        )

    @staticmethod
    def clean_text(raw: Any) -> str:
        if raw is None:
            return ""
        text = unicodedata.normalize("NFKC", str(raw))
        text = _ZERO_WIDTH_RE.sub("", text)
        text = _SPACE_RE.sub(" ", text).strip()
        return text

    def _is_sentinel(self, raw: Any) -> bool:
        if raw is None:
            return True
        cleaned = self.clean_text(raw).lower()
        return cleaned in NULL_SENTINELS

    def _resolve_cert(self, raw: Any, diags: list[PrepDiagnostic]) -> tuple[str, int, bool]:
        if self._is_sentinel(raw):
            diags.append(
                PrepDiagnostic(
                    field_name="cert_level",
                    code="NULL_SENTINEL_REPLACED",
                    detail="Missing or sentinel skipper certification replaced with baseline certificate.",
                    original_value=raw,
                    resolved_value=DEFAULT_FALLBACK_CERT,
                )
            )
            return DEFAULT_FALLBACK_CERT, CERT_RANK_ORDER[DEFAULT_FALLBACK_CERT], True

        cleaned = self.clean_text(raw)
        upper_norm = cleaned.upper().replace("-", "_").replace(" ", "_")
        if upper_norm in CERT_RANK_ORDER:
            if upper_norm != cleaned:
                diags.append(
                    PrepDiagnostic(
                        field_name="cert_level",
                        code="ALIAS_MAPPED",
                        detail="Normalized certification casing or separators.",
                        original_value=raw,
                        resolved_value=upper_norm,
                    )
                )
            return upper_norm, CERT_RANK_ORDER[upper_norm], True

        lower_key = cleaned.lower()
        if lower_key in CERT_ALIAS_TABLE:
            canonical = CERT_ALIAS_TABLE[lower_key]
            diags.append(
                PrepDiagnostic(
                    field_name="cert_level",
                    code="ALIAS_MAPPED",
                    detail="Mapped colloquial certification alias to standard tier.",
                    original_value=raw,
                    resolved_value=canonical,
                )
            )
            return canonical, CERT_RANK_ORDER[canonical], True

        diags.append(
            PrepDiagnostic(
                field_name="cert_level",
                code="UNKNOWN_CERT_PRESERVED",
                detail="Unrecognized certification preserved for downstream policy inspection.",
                original_value=raw,
                resolved_value=upper_norm,
            )
        )
        return upper_norm, 0, False

    def _resolve_vessel(self, raw: Any, diags: list[PrepDiagnostic]) -> tuple[str, bool]:
        if self._is_sentinel(raw):
            diags.append(
                PrepDiagnostic(
                    field_name="vessel_class",
                    code="NULL_SENTINEL_REPLACED",
                    detail="Missing vessel class defaulted to standard club keelboat.",
                    original_value=raw,
                    resolved_value=DEFAULT_FALLBACK_VESSEL,
                )
            )
            return DEFAULT_FALLBACK_VESSEL, True

        cleaned = self.clean_text(raw)
        upper_norm = cleaned.upper().replace("-", "_").replace(" ", "_")
        if upper_norm in KNOWN_VESSEL_DEFAULTS:
            if upper_norm != cleaned:
                diags.append(
                    PrepDiagnostic(
                        field_name="vessel_class",
                        code="ALIAS_MAPPED",
                        detail="Normalized vessel identifier formatting.",
                        original_value=raw,
                        resolved_value=upper_norm,
                    )
                )
            return upper_norm, True

        lower_key = cleaned.lower()
        if lower_key in VESSEL_ALIAS_TABLE:
            canonical = VESSEL_ALIAS_TABLE[lower_key]
            diags.append(
                PrepDiagnostic(
                    field_name="vessel_class",
                    code="ALIAS_MAPPED",
                    detail="Mapped colloquial vessel alias to registered fleet class.",
                    original_value=raw,
                    resolved_value=canonical,
                )
            )
            return canonical, True

        diags.append(
            PrepDiagnostic(
                field_name="vessel_class",
                code="UNKNOWN_VESSEL_FLAGGED",
                detail="Unregistered vessel class preserved for safety OOD check.",
                original_value=raw,
                resolved_value=upper_norm,
            )
        )
        return upper_norm, False

    def _parse_numeric(
        self,
        raw: Any,
        field_name: str,
        default_val: float,
        min_bound: float,
        max_bound: float,
        diags: list[PrepDiagnostic],
    ) -> float:
        if self._is_sentinel(raw):
            diags.append(
                PrepDiagnostic(
                    field_name=field_name,
                    code="NULL_SENTINEL_REPLACED",
                    detail=f"Applied vessel baseline default for {field_name}.",
                    original_value=raw,
                    resolved_value=default_val,
                )
            )
            return default_val

        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            val = float(raw)
        else:
            cleaned = self.clean_text(raw).replace(",", "")
            cleaned = _UNIT_SUFFIX_RE.sub("", cleaned).strip()
            try:
                val = float(cleaned)
            except ValueError as exc:
                raise SkipperRequestError(
                    "INVALID_NUMERIC_FIELD",
                    f"Field '{field_name}' contains non-numeric value: {raw!r}",
                ) from exc

        if val < min_bound or val > max_bound:
            raise SkipperRequestError(
                "OUT_OF_RANGE_FIELD",
                f"Field '{field_name}' value {val} outside [{min_bound}, {max_bound}].",
            )
        return round(val, 4)

    def _parse_utc_timestamp(
        self, raw: Any, field_name: str, fallback: datetime, diags: list[PrepDiagnostic]
    ) -> datetime:
        if self._is_sentinel(raw):
            diags.append(
                PrepDiagnostic(
                    field_name=field_name,
                    code="WINDOW_DEFAULT_APPLIED",
                    detail=f"Missing {field_name} filled from harbor dispatch reference clock.",
                    original_value=raw,
                    resolved_value=fallback.isoformat().replace("+00:00", "Z"),
                )
            )
            return fallback

        text = self.clean_text(raw)
        if text.endswith("Z") or text.endswith("z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise SkipperRequestError(
                "INVALID_TIMESTAMP",
                f"Invalid ISO-8601 timestamp for '{field_name}': {raw!r}",
            ) from exc

        if parsed.tzinfo is None:
            diags.append(
                PrepDiagnostic(
                    field_name=field_name,
                    code="NAIVE_TIMESTAMP_ASSUMED_UTC",
                    detail="Timestamp lacked timezone offset; normalized assuming UTC.",
                    original_value=raw,
                    resolved_value=parsed.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
                )
            )
            return parsed.replace(tzinfo=timezone.utc)

        utc_dt = parsed.astimezone(timezone.utc)
        if parsed.utcoffset() != timedelta(0):
            diags.append(
                PrepDiagnostic(
                    field_name=field_name,
                    code="WINDOW_NORMALIZED",
                    detail="Converted local offset timestamp to canonical UTC.",
                    original_value=raw,
                    resolved_value=utc_dt.isoformat().replace("+00:00", "Z"),
                )
            )
        return utc_dt

    def prepare(self, req: SkipperRouteRequest | dict[str, Any]) -> PreparedSkipperContext:
        """Clean and validate a skipper route request into a canonical context."""
        if isinstance(req, dict):
            req = SkipperRouteRequest.from_dict(req)

        diags: list[PrepDiagnostic] = []
        skipper_id = self.clean_text(req.skipper_id)
        if not skipper_id or self._is_sentinel(skipper_id):
            raise SkipperRequestError("MISSING_SKIPPER_ID", "skipper_id must be a non-empty identifier.")

        request_id = self.clean_text(req.request_id) or "REQ-AUTO"
        cert_level, cert_rank, cert_known = self._resolve_cert(req.cert_raw, diags)
        vessel_class, vessel_known = self._resolve_vessel(req.vessel_raw, diags)

        defaults = KNOWN_VESSEL_DEFAULTS.get(vessel_class, KNOWN_VESSEL_DEFAULTS[DEFAULT_FALLBACK_VESSEL])
        draft_m = self._parse_numeric(req.draft_m, "draft_m", defaults["draft_m"], 0.2, 12.0, diags)
        max_gust = self._parse_numeric(
            req.max_gust_knots, "max_gust_knots", defaults["max_gust_knots"], 5.0, 65.0, diags
        )
        crew_float = self._parse_numeric(req.crew_count, "crew_count", defaults["min_crew"], 1.0, 30.0, diags)
        crew_count = max(1, int(round(crew_float)))

        default_start = self._reference_now
        slot_start_utc = self._parse_utc_timestamp(req.slot_start, "slot_start", default_start, diags)
        default_end = slot_start_utc + timedelta(hours=DEFAULT_SLOT_DURATION_HOURS)
        slot_end_utc = self._parse_utc_timestamp(req.slot_end, "slot_end", default_end, diags)

        if slot_end_utc <= slot_start_utc:
            raise SkipperRequestError(
                "INVERTED_SAILING_WINDOW",
                f"slot_end ({slot_end_utc.isoformat()}) must be strictly after slot_start ({slot_start_utc.isoformat()}).",
            )

        sectors: list[str] = []
        for item in req.preferred_sectors:
            cleaned_sector = self.clean_text(item).upper().replace("-", "_").replace(" ", "_")
            if cleaned_sector and cleaned_sector not in sectors:
                sectors.append(cleaned_sector)

        context = PreparedSkipperContext(
            request_id=request_id,
            skipper_id=skipper_id,
            cert_level=cert_level,
            cert_rank=cert_rank,
            cert_known=cert_known,
            vessel_class=vessel_class,
            vessel_known=vessel_known,
            draft_m=draft_m,
            max_gust_knots=max_gust,
            crew_count=crew_count,
            slot_start_utc=slot_start_utc,
            slot_end_utc=slot_end_utc,
            preferred_sectors=tuple(sectors),
            diagnostics=tuple(diags),
        )

        # Mandatory vessel-type crew quota. Only registered fleet classes carry a
        # quota; an unregistered vessel is rejected downstream by the OOD guard.
        if vessel_known:
            required_crew = int(KNOWN_VESSEL_DEFAULTS[vessel_class]["min_crew"])
            if context.crew_count < required_crew:
                raise SkipperRequestError(
                    "CREW_QUOTA_INSUFFICIENT",
                    f"Crew count {context.crew_count} is below the {vessel_class} "
                    f"vessel-type quota of {required_crew} crew; departure order refused.",
                    prepared_context=context,
                )

        return context
