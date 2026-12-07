"""Offline NDCG@K, MRR, sector entropy, and empty-safe regatta ranking evaluation service."""

from __future__ import annotations

from collections import Counter
import math
from typing import Sequence

from .contracts import (
    EvalQueryCase,
    QueryEvalMetrics,
    RegattaEvalSummary,
)


class RegattaEvalSuiteService:
    """Evaluates ranking quality and sector balance safely under degenerate inputs."""

    @staticmethod
    def _dcg_at_k(relevances: Sequence[int], k: int) -> float:
        total = 0.0
        for idx, rel in enumerate(relevances[:k], start=1):
            if rel > 0:
                total += (2.0**rel - 1.0) / math.log2(idx + 1.0)
        return total

    @staticmethod
    def _shannon_entropy(sectors: Sequence[str]) -> float:
        if not sectors:
            return 0.0
        n = len(sectors)
        counts = Counter(sectors)
        entropy = 0.0
        for cnt in counts.values():
            p = cnt / n
            if p > 0.0:
                entropy -= p * math.log2(p)
        return round(entropy, 8)

    @staticmethod
    def _quota_l1_deviation(
        sectors: Sequence[str], expected_weights: dict[str, float]
    ) -> float:
        if not sectors or not expected_weights:
            return 0.0
        total_w = sum(max(0.0, w) for w in expected_weights.values())
        if total_w <= 0.0:
            return 0.0
        n = len(sectors)
        counts = Counter(sectors)
        all_secs = set(expected_weights) | set(counts)
        l1 = 0.0
        for sec in all_secs:
            target_p = max(0.0, expected_weights.get(sec, 0.0)) / total_w
            actual_p = counts.get(sec, 0) / n
            l1 += abs(actual_p - target_p)
        return round(l1, 8)

    def evaluate_case(self, case: EvalQueryCase, k: int = 5) -> QueryEvalMetrics:
        """Score a single query safely without 0/0 division on empty or zero-relevant pools."""
        if k <= 0:
            raise ValueError("k must be a positive integer")

        top_ids = case.ranked_leg_ids[:k]
        if not top_ids:
            return QueryEvalMetrics(
                query_id=case.query_id,
                status_code="EMPTY_CANDIDATES",
                ndcg_at_k=0.0,
                mrr=0.0,
                diversity_entropy=0.0,
                quota_l1_deviation=0.0,
                distinct_sectors=0,
            )

        ranked_rels = [max(0, case.relevance_by_leg.get(lid, 0)) for lid in top_ids]
        ideal_rels = sorted((max(0, v) for v in case.relevance_by_leg.values()), reverse=True)
        idcg = self._dcg_at_k(ideal_rels, k)

        sectors_top = [case.sector_by_leg.get(lid, "UNKNOWN") for lid in top_ids]
        entropy = self._shannon_entropy(sectors_top)
        l1_dev = self._quota_l1_deviation(sectors_top, case.expected_sector_weights)
        distinct_sectors = len(set(sectors_top))

        if idcg <= 0.0:
            # Explicit zero-relevant status avoids 0/0 NaN or artificially reporting 1.0.
            return QueryEvalMetrics(
                query_id=case.query_id,
                status_code="ZERO_RELEVANT_DOCS",
                ndcg_at_k=0.0,
                mrr=0.0,
                diversity_entropy=entropy,
                quota_l1_deviation=l1_dev,
                distinct_sectors=distinct_sectors,
            )

        dcg = self._dcg_at_k(ranked_rels, k)
        ndcg = min(1.0, dcg / idcg)

        mrr = 0.0
        for rank_idx, rel in enumerate(ranked_rels, start=1):
            if rel > 0:
                mrr = 1.0 / rank_idx
                break

        status = "SINGLE_SECTOR_ONLY" if distinct_sectors == 1 and len(top_ids) > 1 else "OK"
        return QueryEvalMetrics(
            query_id=case.query_id,
            status_code=status,
            ndcg_at_k=round(ndcg, 8),
            mrr=round(mrr, 8),
            diversity_entropy=entropy,
            quota_l1_deviation=l1_dev,
            distinct_sectors=distinct_sectors,
        )

    def evaluate_suite(self, cases: Sequence[EvalQueryCase], k: int = 5) -> RegattaEvalSummary:
        """Aggregate offline ranking metrics across queries while isolating degenerate cases."""
        if k <= 0:
            raise ValueError("k must be a positive integer")
        if not cases:
            return RegattaEvalSummary(
                k=k,
                total_queries=0,
                evaluable_queries=0,
                empty_candidate_queries=0,
                zero_relevant_queries=0,
                mean_ndcg=0.0,
                mean_mrr=0.0,
                mean_entropy=0.0,
                mean_quota_deviation=0.0,
                per_query=(),
            )

        per_query = tuple(self.evaluate_case(c, k=k) for c in cases)
        empty_count = sum(1 for item in per_query if item.status_code == "EMPTY_CANDIDATES")
        zero_rel_count = sum(1 for item in per_query if item.status_code == "ZERO_RELEVANT_DOCS")
        evaluable = [item for item in per_query if item.status_code in {"OK", "SINGLE_SECTOR_ONLY"}]
        non_empty = [item for item in per_query if item.status_code != "EMPTY_CANDIDATES"]

        mean_ndcg = (
            round(sum(i.ndcg_at_k for i in evaluable) / len(evaluable), 8) if evaluable else 0.0
        )
        mean_mrr = (
            round(sum(i.mrr for i in evaluable) / len(evaluable), 8) if evaluable else 0.0
        )
        mean_entropy = (
            round(sum(i.diversity_entropy for i in non_empty) / len(non_empty), 8)
            if non_empty
            else 0.0
        )
        mean_dev = (
            round(sum(i.quota_l1_deviation for i in non_empty) / len(non_empty), 8)
            if non_empty
            else 0.0
        )

        return RegattaEvalSummary(
            k=k,
            total_queries=len(cases),
            evaluable_queries=len(evaluable),
            empty_candidate_queries=empty_count,
            zero_relevant_queries=zero_rel_count,
            mean_ndcg=mean_ndcg,
            mean_mrr=mean_mrr,
            mean_entropy=mean_entropy,
            mean_quota_deviation=mean_dev,
            per_query=per_query,
        )
