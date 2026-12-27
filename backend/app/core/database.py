"""PostgreSQL connection pooling and readiness checks."""

from __future__ import annotations

from contextlib import contextmanager
import threading
from typing import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.core.config import get_settings

_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_pool_dsn: str | None = None


def get_pool(dsn: str | None = None) -> ConnectionPool:
    global _pool, _pool_dsn
    settings = get_settings()
    target = settings.database_url if dsn is None else dsn
    if not target:
        raise RuntimeError("DATABASE_URL is required")
    with _pool_lock:
        if _pool is not None and _pool_dsn == target and not _pool.closed:
            return _pool
        if _pool is not None and not _pool.closed:
            _pool.close()
        _pool = ConnectionPool(
            conninfo=target,
            min_size=settings.db_pool_min_size,
            max_size=max(settings.db_pool_min_size, settings.db_pool_max_size),
            check=ConnectionPool.check_connection,
            max_idle=300,
            max_lifetime=1800,
            kwargs={
                "row_factory": dict_row,
                "connect_timeout": 5,
                "keepalives": 1,
                "keepalives_idle": 30,
                "keepalives_interval": 10,
                "keepalives_count": 3,
            },
            open=True,
            timeout=float(settings.task_db_timeout_seconds),
        )
        _pool_dsn = target
        return _pool


def close_pool() -> None:
    global _pool, _pool_dsn
    with _pool_lock:
        if _pool is not None and not _pool.closed:
            _pool.close()
        _pool = None
        _pool_dsn = None


@contextmanager
def connect(*, bounded: bool = False, autocommit: bool = False) -> Iterator[psycopg.Connection]:
    """Borrow a pooled dict_row PostgreSQL connection with transaction semantics."""
    settings = get_settings()
    pool = get_pool()
    with pool.connection() as connection:
        prev_autocommit = connection.autocommit
        try:
            if bounded:
                timeout_ms = str(settings.task_db_timeout_seconds * 1000)
                connection.execute(
                    "SELECT set_config('statement_timeout', %s, false), set_config('lock_timeout', %s, false)",
                    (timeout_ms, timeout_ms),
                )
            if autocommit:
                if not connection.autocommit:
                    connection.commit()
                    connection.autocommit = True
                yield connection
            else:
                if connection.autocommit:
                    connection.autocommit = False
                yield connection
                connection.commit()
        except BaseException:
            if not connection.autocommit and not connection.closed:
                connection.rollback()
            raise
        finally:
            if not connection.closed:
                if bounded:
                    try:
                        if connection.autocommit:
                            connection.execute("RESET statement_timeout; RESET lock_timeout")
                        else:
                            connection.execute("RESET statement_timeout; RESET lock_timeout")
                            connection.commit()
                    except Exception:
                        pass
                if connection.autocommit != prev_autocommit:
                    try:
                        connection.autocommit = prev_autocommit
                    except Exception:
                        pass


def database_ready() -> bool:
    settings = get_settings()
    if not settings.database_url:
        return False
    try:
        with connect(bounded=True) as connection:
            connection.execute("SELECT 1")
        return True
    except Exception:
        return False
