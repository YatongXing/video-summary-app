"""Database connections and readiness checks for PostgreSQL."""

import os

import psycopg
from psycopg.rows import dict_row


def connect(*, bounded: bool = False, dsn: str | None = None, autocommit: bool = False):
    """Open a dict_row PostgreSQL connection, optionally bounded by task timeouts."""
    target = os.environ["DATABASE_URL"] if dsn is None else dsn
    if bounded:
        timeout = int(os.getenv("TASK_DB_TIMEOUT_SECONDS", "5"))
        if timeout <= 0:
            raise ValueError("Task database timeout must be positive")
        connection = psycopg.connect(target, row_factory=dict_row, connect_timeout=timeout)
        try:
            connection.execute(
                "SELECT set_config('statement_timeout',%s,false),set_config('lock_timeout',%s,false)",
                (str(timeout * 1000), str(timeout * 1000)),
            )
            if autocommit:
                connection.commit()
                connection.autocommit = True
        except BaseException:
            connection.close()
            raise
        return connection
    return psycopg.connect(target, row_factory=dict_row, autocommit=autocommit)


def connect_maintenance():
    """Connect using MAINTENANCE_DATABASE_URL when explicitly provided."""
    dsn = os.environ.get("MAINTENANCE_DATABASE_URL")
    if not dsn:
        return None
    return psycopg.connect(dsn, row_factory=dict_row)


def database_ready() -> bool:
    """Return whether PostgreSQL accepts a simple query, without exposing details."""
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        return False

    try:
        with psycopg.connect(database_url, connect_timeout=2) as connection:
            connection.execute("SELECT 1")
    except (psycopg.Error, ValueError):
        return False
    return True
