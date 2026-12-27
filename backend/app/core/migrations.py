"""Idempotent, advisory-locked SQL schema migration runner."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import psycopg

from app.core.config import get_settings

logger = logging.getLogger(__name__)
MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_MIGRATION_LOCK_ID = 773501001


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


def migrations_ready(dsn: str | None = None, *, directory: Path = MIGRATIONS_DIR) -> bool:
    """Return True iff every SQL migration file is recorded in schema_migrations with matching SHA-256."""
    settings = get_settings()
    target = settings.database_url if dsn is None else dsn
    if not target:
        return False
    files = _migration_files(directory)
    expected = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    try:
        with psycopg.connect(target, connect_timeout=3) as connection:
            rows = connection.execute("SELECT version, sha256 FROM schema_migrations").fetchall()
        applied = {
            (row["version"] if isinstance(row, dict) else row[0]): (row["sha256"] if isinstance(row, dict) else row[1])
            for row in rows
        }
        return all(applied.get(name) == checksum for name, checksum in expected.items())
    except Exception:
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
