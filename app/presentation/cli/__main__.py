"""Admin CLI: ``python -m app.presentation.cli <command>``.

Commands:
  create-platform-user --email E --name N --role owner [--role ...]
      Password is read from MASMS_NEW_USER_PASSWORD or prompted (never passed as an argument).
  reset-platform-mfa --email E
      Break-glass for a lost authenticator: removes the factor and signs the person out
      everywhere. They set up two-step verification again at next sign-in. Audited.
  reconcile-payments
      Check every pending online payment with its provider now (the worker also does this
      every five minutes).
  run-billing
      Run platform billing now: issue invoices, send reminders, suspend schools whose invoice
      is past its grace period, and confirm online payments (the worker does this every 15
      minutes).
  generate-jwt-key
      Print a new Ed25519 signing key as one MASMS_JWT_PRIVATE_KEY_PEM=... line, ready to paste
      into .env or a secret store. Needs no database.
  legacy-import --school SLUG [--commit]
      Bring one school over from the old system: people (keeping their old passwords),
      sessions and terms, classes, subjects, teachers, enrolments, parent links,
      attendance, approved report cards and each student's fee balance (brought forward;
      scholarships and refunds are listed for the bursar). The old database's connection
      string is read from MASMS_LEGACY_DSN or prompted (never passed as an argument).
      Without --commit it is a dry run: everything is checked and the report printed, then
      rolled back. Safe to run again; what was already brought over is skipped. Prints a
      JSON report; exits 1 if any row was rejected.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import getpass
import json
import os
import sys

import asyncpg

from app.domain.shared.errors import DomainError
from app.infrastructure.config.settings import get_settings
from app.infrastructure.container import build_container, new_jwt_signing_key_pem
from app.infrastructure.legacy.source import PostgresLegacySource, redact
from app.infrastructure.observability.logging import configure_logging
from app.use_cases.identity.create_platform_user import CreatePlatformUserCommand


async def _create_platform_user(args: argparse.Namespace) -> int:
    password = os.environ.get("MASMS_NEW_USER_PASSWORD") or getpass.getpass("Password: ")
    settings = get_settings()
    configure_logging(settings.log_level, json=False)
    container = build_container(settings, role="cli")
    try:
        user_id = await container.use_cases.create_platform_user(
            CreatePlatformUserCommand(
                email=args.email, full_name=args.name, password=password, roles=args.role
            ),
            actor=None,
        )
    except DomainError as exc:
        print(f"error: {exc.message} {exc.details or ''}", file=sys.stderr)
        return 1
    finally:
        await container.aclose()
    print(f"created platform user {user_id}")
    return 0


async def _reset_platform_mfa(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings.log_level, json=False)
    container = build_container(settings, role="cli")
    try:
        user_id = await container.use_cases.find_platform_user_id(args.email)
        await container.use_cases.reset_platform_mfa(None, user_id)
    except DomainError as exc:
        print(f"error: {exc.message} {exc.details or ''}", file=sys.stderr)
        return 1
    finally:
        await container.aclose()
    print(f"two-step verification reset for {args.email}; they were signed out everywhere")
    return 0


async def _reconcile_payments() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, json=False)
    container = build_container(settings, role="cli")
    try:
        report = await container.use_cases.online_payments.reconcile()
    finally:
        await container.aclose()
    print(
        f"checked {report.checked}: {report.succeeded} paid, {report.failed} failed, "
        f"{report.abandoned} closed unpaid, {report.errors} errors"
    )
    return 1 if report.errors else 0


async def _run_billing() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, json=False)
    container = build_container(settings, role="cli")
    try:
        report = await container.use_cases.platform_billing.run_cycle()
    finally:
        await container.aclose()
    print(
        f"{report.invoices_issued} invoices issued, {report.periods_renewed} free periods "
        f"renewed, {report.reminders_sent} reminders, {report.schools_suspended} suspended, "
        f"{report.payments_confirmed} payments confirmed, {report.errors} errors"
    )
    return 1 if report.errors else 0


async def _legacy_import(args: argparse.Namespace) -> int:
    dsn = os.environ.get("MASMS_LEGACY_DSN") or getpass.getpass("Old school database URL: ")
    settings = get_settings()
    configure_logging(settings.log_level, json=False)
    container = build_container(settings, role="cli")
    try:
        async with PostgresLegacySource.open(dsn) as source:
            report = await container.use_cases.legacy_importer.run(
                school_slug=args.school, source=source, commit=args.commit
            )
    except DomainError as exc:
        print(f"error: {exc.message} {exc.details or ''}", file=sys.stderr)
        return 1
    except (OSError, asyncpg.PostgresError) as exc:
        print(f"error: couldn't read {redact(dsn)}: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        await container.aclose()
    print(json.dumps(dataclasses.asdict(report), indent=2, default=str))
    if not args.commit:
        print("dry run: nothing was saved. Run again with --commit to save.", file=sys.stderr)
    rejected = sum(k.rejected_count for k in report.kinds.values())
    return 1 if rejected else 0


def _generate_jwt_key() -> int:
    pem = new_jwt_signing_key_pem()
    escaped = pem.strip().replace("\n", "\\n")
    print(f'MASMS_JWT_PRIVATE_KEY_PEM="{escaped}\\n"')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="masms")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-platform-user", help="Create an owner-console account")
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--role", action="append", required=True, help="Repeat for several roles")
    reset = sub.add_parser("reset-platform-mfa", help="Reset a console user's two-step login")
    reset.add_argument("--email", required=True)
    sub.add_parser("reconcile-payments", help="Check pending online payments with the provider")
    sub.add_parser("run-billing", help="Run platform billing now")
    sub.add_parser("generate-jwt-key", help="Print a new MASMS_JWT_PRIVATE_KEY_PEM line for .env")
    legacy = sub.add_parser("legacy-import", help="Bring a school over from the old system")
    legacy.add_argument("--school", required=True, help="The school's link name here")
    legacy.add_argument("--commit", action="store_true", help="Save (default: dry run)")
    args = parser.parse_args(argv)
    if args.command == "create-platform-user":
        return asyncio.run(_create_platform_user(args))
    if args.command == "reset-platform-mfa":
        return asyncio.run(_reset_platform_mfa(args))
    if args.command == "reconcile-payments":
        return asyncio.run(_reconcile_payments())
    if args.command == "run-billing":
        return asyncio.run(_run_billing())
    if args.command == "generate-jwt-key":
        return _generate_jwt_key()
    if args.command == "legacy-import":
        return asyncio.run(_legacy_import(args))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
