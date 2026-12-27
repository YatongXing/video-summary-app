"""Operator CLI for Video Summary App administration.

Usage:
    python -m app.cli promote-admin user@example.com
    python -m app.cli demote-admin user@example.com
    python -m app.cli list-admins
"""

from __future__ import annotations

import argparse
import sys

from app.core import database, security
from app.core.config import get_settings


def _normalize_cli_email(raw: str) -> str:
    try:
        return security.normalize_email(raw)
    except ValueError:
        print(f"Error: invalid email address: {raw!r}", file=sys.stderr)
        raise SystemExit(2) from None


def _cmd_promote_admin(email: str) -> int:
    normalized = _normalize_cli_email(email)
    with database.connect(bounded=True) as connection:
        row = connection.execute(
            """UPDATE users
               SET role = 'ADMIN', updated_at = now()
               WHERE email_normalized = %s AND disabled_at IS NULL
               RETURNING id, email_normalized, role""",
            (normalized,),
        ).fetchone()
    if row is None:
        print(f"Error: active user not found for email {normalized}", file=sys.stderr)
        return 1
    print(f"Promoted {row['email_normalized']} (id={row['id']}) to ADMIN.")
    return 0


def _cmd_demote_admin(email: str) -> int:
    normalized = _normalize_cli_email(email)
    with database.connect(bounded=True) as connection:
        admins = connection.execute(
            "SELECT id, email_normalized FROM users WHERE role = 'ADMIN' AND disabled_at IS NULL FOR UPDATE"
        ).fetchall()
        target = next((a for a in admins if a["email_normalized"] == normalized), None)
        if target is None:
            print(f"Error: active ADMIN not found for email {normalized}", file=sys.stderr)
            return 1
        if len(admins) <= 1:
            print("Error: cannot demote the last active ADMIN account.", file=sys.stderr)
            return 1
        connection.execute(
            "UPDATE users SET role = 'USER', updated_at = now() WHERE id = %s",
            (target["id"],),
        )
    print(f"Demoted {normalized} (id={target['id']}) to USER.")
    return 0


def _cmd_list_admins() -> int:
    with database.connect(bounded=True) as connection:
        rows = connection.execute(
            """SELECT id, email_normalized, username, created_at
               FROM users
               WHERE role = 'ADMIN' AND disabled_at IS NULL
               ORDER BY created_at ASC"""
        ).fetchall()
    if not rows:
        print("No active ADMIN accounts found.")
        return 0
    for row in rows:
        print(f"{row['email_normalized']}  id={row['id']}  username={row['username']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Video Summary App operator CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    promote_p = sub.add_parser("promote-admin", help="Promote an active user to ADMIN")
    promote_p.add_argument("email", help="User email address")

    demote_p = sub.add_parser("demote-admin", help="Demote an active ADMIN to USER (protects last admin)")
    demote_p.add_argument("email", help="Admin email address")

    sub.add_parser("list-admins", help="List active ADMIN accounts")

    args = parser.parse_args(argv)
    if not get_settings().database_url:
        print("Error: DATABASE_URL is required.", file=sys.stderr)
        return 1
    try:
        if args.command == "promote-admin":
            return _cmd_promote_admin(args.email)
        if args.command == "demote-admin":
            return _cmd_demote_admin(args.email)
        if args.command == "list-admins":
            return _cmd_list_admins()
    finally:
        database.close_pool()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
