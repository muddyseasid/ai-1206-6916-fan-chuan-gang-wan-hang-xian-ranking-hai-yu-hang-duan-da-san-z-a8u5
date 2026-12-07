"""Contracts for versioned regatta quota/gust policy and optimistic concurrency control."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class CacheInvalidationListener(Protocol):
    """Protocol implemented by downstream modules subscribing to config_hash changes."""

    def invalidate_cache(self, new_config_hash: str, new_policy_version: int) -> int:
        ...


class StalePolicyVersionError(RuntimeError):
    """Raised when a policy publish or rollback carries an outdated expected_version."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        self.code = "STALE_VERSION_CONFLICT"
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"{self.code}: expected active version {expected_version}, actual active version {actual_version}"
        )


@dataclass(frozen=True)
class RegattaPolicySnapshot:
    """Immutable persisted snapshot of sector quotas, calibration temperature, and gust thresholds."""

    version: int
    config_hash: str
    sector_weights: dict[str, str]
    temperature: float
    ood_energy_threshold: float
    max_safe_gust_knots: float
    max_safe_swell_m: float
    half_life_hours: float
    prime_breeze_boost: float
    effective_from: str
    status: str
    author: str
    note: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "config_hash": self.config_hash,
            "sector_weights": dict(self.sector_weights),
            "temperature": self.temperature,
            "ood_energy_threshold": self.ood_energy_threshold,
            "max_safe_gust_knots": self.max_safe_gust_knots,
            "max_safe_swell_m": self.max_safe_swell_m,
            "half_life_hours": self.half_life_hours,
            "prime_breeze_boost": self.prime_breeze_boost,
            "effective_from": self.effective_from,
            "status": self.status,
            "author": self.author,
            "note": self.note,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class PolicyPublishRequest:
    """Request to publish a new regatta policy version under optimistic locking."""

    expected_version: int
    sector_weights: dict[str, str]
    temperature: float
    ood_energy_threshold: float
    max_safe_gust_knots: float
    max_safe_swell_m: float = 2.6
    half_life_hours: float = 4.0
    prime_breeze_boost: float = 0.18
    effective_from: str = "2026-12-06T00:00:00Z"
    author: str = "ops_admin"
    note: str = ""


@dataclass(frozen=True)
class PolicyRollbackRequest:
    """Request to roll back active policy parameters to an earlier historical version."""

    expected_version: int
    target_version: int
    author: str = "ops_admin"
    note: str = "rollback"


@dataclass(frozen=True)
class PolicyMutationReceipt:
    """Audit receipt returned after a successful publish or rollback."""

    snapshot: RegattaPolicySnapshot
    previous_version: int
    previous_config_hash: str
    invalidated_modules: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot": self.snapshot.to_dict(),
            "previous_version": self.previous_version,
            "previous_config_hash": self.previous_config_hash,
            "invalidated_modules": dict(self.invalidated_modules),
        }
