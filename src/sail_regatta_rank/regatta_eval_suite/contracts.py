"""Contracts for NDCG@K, MRR, sector diversity entropy, and empty-safe evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class EvalQueryCase:
    """Single evaluation case comparing ranked leg ids against relevance and sector targets."""

    query_id: str
    ranked_leg_ids: tuple[str, ...]
    relevance_by_leg: dict[str, int]
    sector_by_leg: dict[str, str]
    expected_sector_weights: dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "EvalQueryCase":
        return cls(
            query_id=str(payload["query_id"]),
            ranked_leg_ids=tuple(str(x) for x in payload.get("ranked_leg_ids", ())),
            relevance_by_leg={str(k): int(v) for k, v in (payload.get("relevance_by_leg") or {}).items()},
            sector_by_leg={str(k): str(v) for k, v in (payload.get("sector_by_leg") or {}).items()},
            expected_sector_weights={
                str(k): float(v) for k, v in (payload.get("expected_sector_weights") or {}).items()
            },
        )


@dataclass(frozen=True)
class QueryEvalMetrics:
    """Per-query ranking, diversity entropy, and empty/zero-relevant safety status."""

    query_id: str
    status_code: str
    ndcg_at_k: float
    mrr: float
    diversity_entropy: float
    quota_l1_deviation: float
    distinct_sectors: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "status_code": self.status_code,
            "ndcg_at_k": self.ndcg_at_k,
            "mrr": self.mrr,
            "diversity_entropy": self.diversity_entropy,
            "quota_l1_deviation": self.quota_l1_deviation,
            "distinct_sectors": self.distinct_sectors,
        }


@dataclass(frozen=True)
class RegattaEvalSummary:
    """Aggregate offline evaluation summary with explicit empty and zero-relevant buckets."""

    k: int
    total_queries: int
    evaluable_queries: int
    empty_candidate_queries: int
    zero_relevant_queries: int
    mean_ndcg: float
    mean_mrr: float
    mean_entropy: float
    mean_quota_deviation: float
    per_query: tuple[QueryEvalMetrics, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "total_queries": self.total_queries,
            "evaluable_queries": self.evaluable_queries,
            "empty_candidate_queries": self.empty_candidate_queries,
            "zero_relevant_queries": self.zero_relevant_queries,
            "mean_ndcg": self.mean_ndcg,
            "mean_mrr": self.mean_mrr,
            "mean_entropy": self.mean_entropy,
            "mean_quota_deviation": self.mean_quota_deviation,
            "per_query": [item.to_dict() for item in self.per_query],
        }
