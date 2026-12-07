"""SQLite WAL BEGIN IMMEDIATE policy vault with optimistic locking and broadcast invalidation."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import functools
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any

from .contracts import (
    CacheInvalidationListener,
    PolicyMutationReceipt,
    PolicyPublishRequest,
    PolicyRollbackRequest,
    RegattaPolicySnapshot,
    StalePolicyVersionError,
)


DEFAULT_SECTOR_WEIGHTS: dict[str, str] = {
    "INNER_BAY": "0.30",
    "OUTER_CHANNEL": "0.25",
    "HEADLAND_PASS": "0.20",
    "REEF_CORRIDOR": "0.15",
    "OPEN_SOUND": "0.10",
}


def compute_policy_hash(
    version: int,
    sector_weights: dict[str, str],
    temperature: float,
    ood_energy_threshold: float,
    max_safe_gust_knots: float,
    max_safe_swell_m: float,
    half_life_hours: float,
    prime_breeze_boost: float,
) -> str:
    """Compute a deterministic SHA-256 config_hash over canonical policy parameters."""
    canonical = {
        "version": version,
        "sector_weights": {k: str(Decimal(str(v))) for k, v in sorted(sector_weights.items())},
        "temperature": round(float(temperature), 6),
        "ood_energy_threshold": round(float(ood_energy_threshold), 6),
        "max_safe_gust_knots": round(float(max_safe_gust_knots), 4),
        "max_safe_swell_m": round(float(max_safe_swell_m), 4),
        "half_life_hours": round(float(half_life_hours), 4),
        "prime_breeze_boost": round(float(prime_breeze_boost), 6),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def _vault_locked(method):
    """Serialize shared-connection access across threads (RLock, reentrant)."""

    @functools.wraps(method)
    def wrapper(self: "RegattaPolicyVaultService", *args: Any, **kwargs: Any) -> Any:
        with self._conn_lock:
            return method(self, *args, **kwargs)

    return wrapper


class RegattaPolicyVaultService:
    """Manages versioned sea-sector and gust policies with WAL optimistic concurrency control."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        self._conn = sqlite3.connect(self._db_path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        # Serializes use of the shared connection across ThreadingHTTPServer and
        # orchestrator worker threads; the RLock stays reentrant because mutation
        # methods call get_active_policy() internally.
        self._conn_lock = threading.RLock()
        self._subscribers: dict[str, CacheInvalidationListener] = {}
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn_lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS policy_versions (
                    version INTEGER PRIMARY KEY,
                    config_hash TEXT NOT NULL UNIQUE,
                    sector_weights_json TEXT NOT NULL,
                    temperature REAL NOT NULL,
                    ood_energy_threshold REAL NOT NULL,
                    max_safe_gust_knots REAL NOT NULL,
                    max_safe_swell_m REAL NOT NULL,
                    half_life_hours REAL NOT NULL,
                    prime_breeze_boost REAL NOT NULL,
                    effective_from TEXT NOT NULL,
                    status TEXT NOT NULL,
                    author TEXT NOT NULL,
                    note TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def close(self) -> None:
        with self._conn_lock:
            self._conn.close()

    def register_subscriber(self, name: str, listener: CacheInvalidationListener) -> None:
        """Subscribe a downstream module cache to config_hash change broadcasts."""
        self._subscribers[name] = listener

    def _broadcast_invalidation(self, new_config_hash: str, new_version: int) -> dict[str, int]:
        counts: dict[str, int] = {}
        for name, subscriber in self._subscribers.items():
            counts[name] = subscriber.invalidate_cache(new_config_hash, new_version)
        return counts

    @staticmethod
    def _row_to_snapshot(row: sqlite3.Row) -> RegattaPolicySnapshot:
        return RegattaPolicySnapshot(
            version=int(row["version"]),
            config_hash=str(row["config_hash"]),
            sector_weights=json.loads(row["sector_weights_json"]),
            temperature=float(row["temperature"]),
            ood_energy_threshold=float(row["ood_energy_threshold"]),
            max_safe_gust_knots=float(row["max_safe_gust_knots"]),
            max_safe_swell_m=float(row["max_safe_swell_m"]),
            half_life_hours=float(row["half_life_hours"]),
            prime_breeze_boost=float(row["prime_breeze_boost"]),
            effective_from=str(row["effective_from"]),
            status=str(row["status"]),
            author=str(row["author"]),
            note=str(row["note"]),
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _validate_policy_values(
        sector_weights: dict[str, str],
        temperature: float,
        max_safe_gust_knots: float,
        max_safe_swell_m: float,
        half_life_hours: float,
    ) -> dict[str, str]:
        if not sector_weights:
            raise ValueError("sector_weights cannot be empty")
        normalized: dict[str, str] = {}
        total_w = Decimal("0")
        for sec, raw_w in sector_weights.items():
            w = Decimal(str(raw_w))
            if w < Decimal("0"):
                raise ValueError(f"Negative weight for sector {sec}: {w}")
            normalized[str(sec).strip().upper()] = str(w)
            total_w += w
        if total_w <= Decimal("0"):
            raise ValueError("Sum of sector_weights must be positive")
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        if max_safe_gust_knots <= 5.0:
            raise ValueError("max_safe_gust_knots must exceed 5.0 knots")
        if max_safe_swell_m <= 0.2:
            raise ValueError("max_safe_swell_m must exceed 0.2 meters")
        if half_life_hours <= 0.0:
            raise ValueError("half_life_hours must be positive")
        return normalized

    @_vault_locked
    def seed_if_empty(self, seed_payload: dict[str, Any] | None = None) -> RegattaPolicySnapshot:
        """Ensure version 1 exists inside an immediate transaction."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT * FROM policy_versions WHERE status = 'ACTIVE' ORDER BY version DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                self._conn.execute("COMMIT")
                return self._row_to_snapshot(row)

            data = seed_payload or {}
            weights = self._validate_policy_values(
                data.get("sector_weights") or DEFAULT_SECTOR_WEIGHTS,
                float(data.get("temperature", 1.15)),
                float(data.get("max_safe_gust_knots", 30.0)),
                float(data.get("max_safe_swell_m", 2.6)),
                float(data.get("half_life_hours", 4.0)),
            )
            temperature = float(data.get("temperature", 1.15))
            ood_thresh = float(data.get("ood_energy_threshold", -1.25))
            max_gust = float(data.get("max_safe_gust_knots", 30.0))
            max_swell = float(data.get("max_safe_swell_m", 2.6))
            half_life = float(data.get("half_life_hours", 4.0))
            boost = float(data.get("prime_breeze_boost", 0.18))
            eff = str(data.get("effective_from", "2026-12-06T00:00:00Z"))
            author = str(data.get("author", "harbor_ops_lead"))
            note = str(data.get("note", "Initial harbor regatta policy"))
            now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            cfg_hash = compute_policy_hash(1, weights, temperature, ood_thresh, max_gust, max_swell, half_life, boost)

            self._conn.execute(
                """
                INSERT INTO policy_versions (
                    version, config_hash, sector_weights_json, temperature, ood_energy_threshold,
                    max_safe_gust_knots, max_safe_swell_m, half_life_hours, prime_breeze_boost,
                    effective_from, status, author, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
                """,
                (
                    1,
                    cfg_hash,
                    json.dumps(weights, sort_keys=True),
                    temperature,
                    ood_thresh,
                    max_gust,
                    max_swell,
                    half_life,
                    boost,
                    eff,
                    author,
                    note,
                    now_iso,
                ),
            )
            created = self._conn.execute("SELECT * FROM policy_versions WHERE version = 1").fetchone()
            self._conn.execute("COMMIT")
            snap = self._row_to_snapshot(created)
            self._broadcast_invalidation(snap.config_hash, snap.version)
            return snap
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    @_vault_locked
    def get_active_policy(self) -> RegattaPolicySnapshot:
        row = self._conn.execute(
            "SELECT * FROM policy_versions WHERE status = 'ACTIVE' ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return self.seed_if_empty()
        return self._row_to_snapshot(row)

    @_vault_locked
    def list_versions(self) -> list[RegattaPolicySnapshot]:
        rows = self._conn.execute("SELECT * FROM policy_versions ORDER BY version ASC").fetchall()
        return [self._row_to_snapshot(row) for row in rows]

    @_vault_locked
    def publish_policy(self, req: PolicyPublishRequest) -> PolicyMutationReceipt:
        """Atomically validate expected_version under BEGIN IMMEDIATE and publish next version."""
        weights = self._validate_policy_values(
            req.sector_weights,
            req.temperature,
            req.max_safe_gust_knots,
            req.max_safe_swell_m,
            req.half_life_hours,
        )
        self.get_active_policy()

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            active_row = self._conn.execute(
                "SELECT * FROM policy_versions WHERE status = 'ACTIVE' ORDER BY version DESC LIMIT 1"
            ).fetchone()
            if active_row is None:
                raise RuntimeError("Policy vault has no active baseline version")

            actual_ver = int(active_row["version"])
            prev_hash = str(active_row["config_hash"])
            if req.expected_version != actual_ver:
                raise StalePolicyVersionError(req.expected_version, actual_ver)

            next_ver = actual_ver + 1
            now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            cfg_hash = compute_policy_hash(
                next_ver,
                weights,
                req.temperature,
                req.ood_energy_threshold,
                req.max_safe_gust_knots,
                req.max_safe_swell_m,
                req.half_life_hours,
                req.prime_breeze_boost,
            )

            self._conn.execute(
                "UPDATE policy_versions SET status = 'SUPERSEDED' WHERE version = ?",
                (actual_ver,),
            )
            self._conn.execute(
                """
                INSERT INTO policy_versions (
                    version, config_hash, sector_weights_json, temperature, ood_energy_threshold,
                    max_safe_gust_knots, max_safe_swell_m, half_life_hours, prime_breeze_boost,
                    effective_from, status, author, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
                """,
                (
                    next_ver,
                    cfg_hash,
                    json.dumps(weights, sort_keys=True),
                    req.temperature,
                    req.ood_energy_threshold,
                    req.max_safe_gust_knots,
                    req.max_safe_swell_m,
                    req.half_life_hours,
                    req.prime_breeze_boost,
                    req.effective_from,
                    req.author,
                    req.note,
                    now_iso,
                ),
            )
            inserted = self._conn.execute("SELECT * FROM policy_versions WHERE version = ?", (next_ver,)).fetchone()
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

        snap = self._row_to_snapshot(inserted)
        invalidated = self._broadcast_invalidation(snap.config_hash, snap.version)
        return PolicyMutationReceipt(
            snapshot=snap,
            previous_version=actual_ver,
            previous_config_hash=prev_hash,
            invalidated_modules=invalidated,
        )

    @_vault_locked
    def rollback_to(self, req: PolicyRollbackRequest) -> PolicyMutationReceipt:
        """Roll back to a prior target_version by issuing a monotonic new ACTIVE snapshot."""
        self.get_active_policy()

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            active_row = self._conn.execute(
                "SELECT * FROM policy_versions WHERE status = 'ACTIVE' ORDER BY version DESC LIMIT 1"
            ).fetchone()
            if active_row is None:
                raise RuntimeError("Policy vault has no active baseline version")

            actual_ver = int(active_row["version"])
            prev_hash = str(active_row["config_hash"])
            if req.expected_version != actual_ver:
                raise StalePolicyVersionError(req.expected_version, actual_ver)

            target_row = self._conn.execute(
                "SELECT * FROM policy_versions WHERE version = ?", (req.target_version,)
            ).fetchone()
            if target_row is None:
                raise ValueError(f"Target policy version {req.target_version} does not exist")

            target_snap = self._row_to_snapshot(target_row)
            next_ver = actual_ver + 1
            now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            cfg_hash = compute_policy_hash(
                next_ver,
                target_snap.sector_weights,
                target_snap.temperature,
                target_snap.ood_energy_threshold,
                target_snap.max_safe_gust_knots,
                target_snap.max_safe_swell_m,
                target_snap.half_life_hours,
                target_snap.prime_breeze_boost,
            )

            self._conn.execute(
                "UPDATE policy_versions SET status = 'ROLLED_BACK' WHERE version = ?",
                (actual_ver,),
            )
            self._conn.execute(
                """
                INSERT INTO policy_versions (
                    version, config_hash, sector_weights_json, temperature, ood_energy_threshold,
                    max_safe_gust_knots, max_safe_swell_m, half_life_hours, prime_breeze_boost,
                    effective_from, status, author, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
                """,
                (
                    next_ver,
                    cfg_hash,
                    json.dumps(target_snap.sector_weights, sort_keys=True),
                    target_snap.temperature,
                    target_snap.ood_energy_threshold,
                    target_snap.max_safe_gust_knots,
                    target_snap.max_safe_swell_m,
                    target_snap.half_life_hours,
                    target_snap.prime_breeze_boost,
                    now_iso,
                    req.author,
                    f"Rollback to v{req.target_version}: {req.note}",
                    now_iso,
                ),
            )
            inserted = self._conn.execute("SELECT * FROM policy_versions WHERE version = ?", (next_ver,)).fetchone()
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

        snap = self._row_to_snapshot(inserted)
        invalidated = self._broadcast_invalidation(snap.config_hash, snap.version)
        return PolicyMutationReceipt(
            snapshot=snap,
            previous_version=actual_ver,
            previous_config_hash=prev_hash,
            invalidated_modules=invalidated,
        )
