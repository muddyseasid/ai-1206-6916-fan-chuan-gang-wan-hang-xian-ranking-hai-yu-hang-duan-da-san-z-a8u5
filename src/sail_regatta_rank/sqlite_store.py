"""SQLite WAL connection helper and offline evaluation persistence store."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator


class SqliteWalStore:
    """Manages SQLite WAL journal configuration and evaluation run persistence."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._configure_wal()
        self._init_schema()

    def _configure_wal(self) -> None:
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS eval_runs (
                run_id TEXT PRIMARY KEY,
                config_hash TEXT NOT NULL,
                k INTEGER NOT NULL,
                total_queries INTEGER NOT NULL,
                evaluable_queries INTEGER NOT NULL,
                empty_candidate_queries INTEGER NOT NULL,
                zero_relevant_queries INTEGER NOT NULL,
                mean_ndcg REAL NOT NULL,
                mean_mrr REAL NOT NULL,
                mean_entropy REAL NOT NULL,
                summary_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

    @property
    def db_path(self) -> str:
        return self._db_path

    def journal_mode(self) -> str:
        row = self._conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0]).lower() if row is not None else ""

    @contextmanager
    def begin_immediate(self) -> Iterator[sqlite3.Connection]:
        """Acquire an immediate write lock inside SQLite WAL."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def save_eval_run(self, run_id: str, config_hash: str, summary: dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self.begin_immediate() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO eval_runs (
                    run_id, config_hash, k, total_queries, evaluable_queries,
                    empty_candidate_queries, zero_relevant_queries,
                    mean_ndcg, mean_mrr, mean_entropy, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    config_hash,
                    int(summary.get("k", 5)),
                    int(summary.get("total_queries", 0)),
                    int(summary.get("evaluable_queries", 0)),
                    int(summary.get("empty_candidate_queries", 0)),
                    int(summary.get("zero_relevant_queries", 0)),
                    float(summary.get("mean_ndcg", 0.0)),
                    float(summary.get("mean_mrr", 0.0)),
                    float(summary.get("mean_entropy", 0.0)),
                    json.dumps(summary, ensure_ascii=False),
                    now_iso,
                ),
            )

    def list_eval_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM eval_runs ORDER BY created_at DESC LIMIT ?", (max(1, limit),)
        ).fetchall()
        return [
            {
                "run_id": str(r["run_id"]),
                "config_hash": str(r["config_hash"]),
                "k": int(r["k"]),
                "total_queries": int(r["total_queries"]),
                "mean_ndcg": float(r["mean_ndcg"]),
                "mean_mrr": float(r["mean_mrr"]),
                "mean_entropy": float(r["mean_entropy"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def health_snapshot(self) -> dict[str, Any]:
        eval_cnt = self._conn.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0]
        return {
            "db_path": self._db_path,
            "journal_mode": self.journal_mode(),
            "eval_runs_count": int(eval_cnt),
        }

    def close(self) -> None:
        self._conn.close()
