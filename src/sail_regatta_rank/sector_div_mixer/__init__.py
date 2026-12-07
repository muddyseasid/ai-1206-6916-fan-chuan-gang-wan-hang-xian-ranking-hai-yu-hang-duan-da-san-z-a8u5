"""Sea-sector sliding-window diversification and Decimal quota conservation subpackage."""

from .contracts import (
    DiversifiedLegItem,
    QuotaAllocationReport,
    SectorMixInput,
    SectorMixResult,
    SectorQuotaSpec,
    VacantSlotRecord,
)
from .service import (
    DIVERSITY_VACANCY_DECIDED,
    VACANCY_NO_ELIGIBLE_SUPPLY,
    VACANCY_WINDOW_CLUSTER_RISK,
    SectorDivMixerService,
)

__all__ = [
    "DIVERSITY_VACANCY_DECIDED",
    "DiversifiedLegItem",
    "QuotaAllocationReport",
    "SectorMixInput",
    "SectorMixResult",
    "SectorQuotaSpec",
    "SectorDivMixerService",
    "VacantSlotRecord",
    "VACANCY_NO_ELIGIBLE_SUPPLY",
    "VACANCY_WINDOW_CLUSTER_RISK",
]
