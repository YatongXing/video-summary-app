"""Operator CLI for Video Summary App administration.

Usage:
    python -m app.cli promote-admin user@example.com
    python -m app.cli demote-admin user@example.com
    python -m app.cli list-admins
    python -m app.cli generate-codes --count 5 --credits 10 --max-uses 1 --expires-days 90 --note "batch"
    python -m app.cli list-codes --limit 50 --offset 0
    python -m app.cli grant-credits user@example.com --credits 10 --bucket PAID --note "manual"
"""

from __future__ import annotations

import argparse
import sys

from app.core import database, security
from app.core.config import get_settings
from app.core.errors import AppError
from app.services import account_service, redemption_service


def _normalize_cli_email(raw: str) -> str:
    try:
        return security.normalize_email(raw)
    except ValueError:
        print(f"Error: invalid email address: {raw!r}", file=sys.stderr)
        raise SystemExit(2) from None


def _cmd_promote_admin(email: str) -> int:
    normalized = _normalize_cli_email(email)
    with database.connect(bounded=True) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (account_service.ADMIN_MUTATION_LOCK_ID,))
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
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (account_service.ADMIN_MUTATION_LOCK_ID,))
        admins = connection.execute(
            "SELECT id, email_normalized FROM users WHERE role = 'ADMIN' AND disabled_at IS NULL ORDER BY id FOR UPDATE"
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


def _cmd_generate_codes(count: int, credits: int, max_uses: int, expires_days: int | None, note: str) -> int:
    try:
        codes = redemption_service.generate_codes(
            count=count,
            credits=credits,
            max_uses=max_uses,
            expires_in_days=expires_days,
            note=note,
        )
    except AppError as exc:
        print(f"Error: {exc.detail}", file=sys.stderr)
        return 1
    for item in codes:
        exp = item["expires_at"] or "never"
        print(f"{item['code']}  id={item['id']}  credits={item['credits']}  max_uses={item['max_uses']}  expires={exp}")
    return 0


def _cmd_list_codes(limit: int, offset: int) -> int:
    try:
        result = redemption_service.list_codes(limit=limit, offset=offset)
    except AppError as exc:
        print(f"Error: {exc.detail}", file=sys.stderr)
        return 1
    rows = result["codes"]
    if not rows:
        print("No redemption codes found.")
        return 0
    for item in rows:
        status = "DISABLED" if item["disabled_at"] else "ACTIVE"
        exp = item["expires_at"] or "never"
        print(
            f"{item['code_prefix']}...  id={item['id']}  status={status}  "
            f"credits={item['credits']}  uses={item['used_count']}/{item['max_uses']}  expires={exp}"
        )
    return 0


def _cmd_grant_credits(email: str, credits: int, bucket: str, note: str, idempotency_key: str) -> int:
    normalized = _normalize_cli_email(email)
    with database.connect(bounded=True) as connection:
        row = connection.execute(
            "SELECT id, email_normalized FROM users WHERE email_normalized = %s",
            (normalized,),
        ).fetchone()
    if row is None:
        print(f"Error: user not found for email {normalized}", file=sys.stderr)
        return 1
    try:
        result = redemption_service.admin_grant_credits(
            user_id=row["id"],
            bucket=bucket,
            delta=credits,
            note=note,
            idempotency_key=idempotency_key or None,
        )
    except AppError as exc:
        print(f"Error: {exc.detail}", file=sys.stderr)
        return 1
    state = "applied" if result["applied"] else "already-applied"
    print(
        f"{result['email']}  bucket={result['bucket']}  delta={result['delta']}  "
        f"trial={result['trial_credits']}  paid={result['paid_credits']}  ({state})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Video Summary App operator CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    promote_p = sub.add_parser("promote-admin", help="Promote an active user to ADMIN")
    promote_p.add_argument("email", help="User email address")

    demote_p = sub.add_parser("demote-admin", help="Demote an active ADMIN to USER (protects last admin)")
    demote_p.add_argument("email", help="Admin email address")

    sub.add_parser("list-admins", help="List active ADMIN accounts")

    gen_p = sub.add_parser("generate-codes", help="Generate redemption codes (prints plaintext codes once)")
    gen_p.add_argument("--count", type=int, default=1, help="Number of codes to generate (1-100)")
    gen_p.add_argument("--credits", type=int, required=True, help="Credits granted per redemption")
    gen_p.add_argument("--max-uses", type=int, default=1, help="Maximum uses per code")
    gen_p.add_argument("--expires-days", type=int, default=None, help="Expiration window in days")
    gen_p.add_argument("--note", default="", help="Optional operator note")

    list_c_p = sub.add_parser("list-codes", help="List redemption codes")
    list_c_p.add_argument("--limit", type=int, default=50)
    list_c_p.add_argument("--offset", type=int, default=0)

    grant_p = sub.add_parser("grant-credits", help="Grant or deduct credits for a user")
    grant_p.add_argument("email", help="User email address")
    grant_p.add_argument("--credits", type=int, required=True, help="Credit delta (positive or negative)")
    grant_p.add_argument("--bucket", choices=("PAID", "TRIAL"), default="PAID")
    grant_p.add_argument("--note", default="", help="Optional operator note")
    grant_p.add_argument("--idempotency-key", default="", help="Optional idempotency key")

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
        if args.command == "generate-codes":
            return _cmd_generate_codes(args.count, args.credits, args.max_uses, args.expires_days, args.note)
        if args.command == "list-codes":
            return _cmd_list_codes(args.limit, args.offset)
        if args.command == "grant-credits":
            return _cmd_grant_credits(args.email, args.credits, args.bucket, args.note, args.idempotency_key)
    finally:
        database.close_pool()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
