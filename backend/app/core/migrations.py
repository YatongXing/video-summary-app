"""Idempotent, advisory-locked SQL schema migration runner."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
import threading
import time

import psycopg

from app.core.config import get_settings

logger = logging.getLogger(__name__)
MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_MIGRATION_LOCK_ID = 773501001
_migrations_cache_lock = threading.Lock()
_migrations_cache: tuple[str, tuple[tuple[str, str], ...], float] | None = None


def _migration_files(directory: Path = MIGRATIONS_DIR) -> list[Path]:
    return sorted(directory.glob("[0-9][0-9][0-9]_*.sql"))


def run_migrations(connection: psycopg.Connection, *, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending SQL migrations sequentially under a transaction advisory lock."""
    files = _migration_files(directory)
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK_ID,))
    connection.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
            version text PRIMARY KEY,
            sha256 text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    rows = connection.execute("SELECT version, sha256 FROM schema_migrations").fetchall()
    applied_map = {
        (row["version"], row["sha256"]) if isinstance(row, dict) else (row[0], row[1])
        for row in rows
    }
    applied_versions = {version for version, _ in applied_map}
    newly_applied: list[str] = []

    for path in files:
        content = path.read_bytes()
        checksum = hashlib.sha256(content).hexdigest()
        if path.name in applied_versions:
            if (path.name, checksum) not in applied_map:
                raise RuntimeError(f"Checksum mismatch for already-applied migration {path.name}")
            continue
        sql_text = content.decode("utf-8")
        connection.execute(sql_text)
        connection.execute(
            "INSERT INTO schema_migrations (version, sha256) VALUES (%s, %s)",
            (path.name, checksum),
        )
        newly_applied.append(path.name)
        logger.info("Applied migration %s", path.name)

    return newly_applied


def reset_migrations_ready_cache() -> None:
    global _migrations_cache
    with _migrations_cache_lock:
        _migrations_cache = None


def migrations_ready(
    dsn: str | None = None,
    *,
    directory: Path = MIGRATIONS_DIR,
    connection=None,
    cache_ttl_seconds: float = 30.0,
) -> bool:
    """Return True iff every SQL migration file is recorded in schema_migrations with matching SHA-256."""
    global _migrations_cache
    settings = get_settings()
    target = settings.database_url if dsn is None else dsn
    if not target and connection is None:
        return False
    files = _migration_files(directory)
    expected_items = tuple(sorted((path.name, hashlib.sha256(path.read_bytes()).hexdigest()) for path in files))
    cache_key = target or "__conn__"
    now = time.monotonic()
    if cache_ttl_seconds > 0:
        with _migrations_cache_lock:
            if (
                _migrations_cache is not None
                and _migrations_cache[0] == cache_key
                and _migrations_cache[1] == expected_items
                and now < _migrations_cache[2]
            ):
                return True
    try:
        if connection is not None:
            rows = connection.execute("SELECT version, sha256 FROM schema_migrations").fetchall()
        else:
            with psycopg.connect(target, connect_timeout=3) as conn:
                rows = conn.execute("SELECT version, sha256 FROM schema_migrations").fetchall()
        applied = {
            (row["version"] if isinstance(row, dict) else row[0]): (row["sha256"] if isinstance(row, dict) else row[1])
            for row in rows
        }
        ok = all(applied.get(name) == checksum for name, checksum in expected_items)
        with _migrations_cache_lock:
            _migrations_cache = (cache_key, expected_items, now + cache_ttl_seconds) if (ok and cache_ttl_seconds > 0) else None
        return ok
    except Exception:
        with _migrations_cache_lock:
            _migrations_cache = None
        return False


def ensure_migrated(dsn: str | None = None) -> list[str]:
    settings = get_settings()
    target = settings.database_url if dsn is None else dsn
    if not target:
        raise RuntimeError("DATABASE_URL is required")
    with psycopg.connect(target) as connection:
        applied = run_migrations(connection)
        connection.commit()
        return applied


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    applied = ensure_migrated()
    print(f"Migrations complete; newly applied: {len(applied)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
