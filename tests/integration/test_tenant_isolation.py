"""Every tenant-scoped table is isolated by PostgreSQL RLS, and none is forgotten."""

from __future__ import annotations

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from app.infrastructure.persistence.models import academics as _academics  # noqa: F401
from app.infrastructure.persistence.sqlalchemy.base import (
    TENANT_REGISTRY_TABLES,
    TENANT_SCOPED_TABLES,
    Base,
)
from tests.integration.conftest import CONSOLE_URL, Mailbox
from tests.integration.helpers import register_and_verify

pytestmark = pytest.mark.integration


def test_every_tenant_table_is_classified() -> None:
    with_tenant = {t.name for t in Base.metadata.sorted_tables if "tenant_id" in t.c}
    unclassified = with_tenant - set(TENANT_SCOPED_TABLES) - set(TENANT_REGISTRY_TABLES)
    assert not unclassified, f"classify these tables in base.py: {sorted(unclassified)}"


async def test_scoped_tables_force_rls_with_policy(migrated: None, owner_dsn: str) -> None:
    conn = await asyncpg.connect(owner_dsn)
    try:
        rows = await conn.fetch(
            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
            "EXISTS (SELECT 1 FROM pg_policies p WHERE p.tablename = c.relname "
            "AND p.policyname = 'tenant_isolation') AS has_policy "
            "FROM pg_class c WHERE c.relname = ANY($1::text[]) AND c.relkind = 'r'",
            list(TENANT_SCOPED_TABLES),
        )
    finally:
        await conn.close()
    found = {r["relname"]: r for r in rows}
    assert set(found) == set(TENANT_SCOPED_TABLES)
    for name, row in found.items():
        assert row["relrowsecurity"], name
        assert row["relforcerowsecurity"], name
        assert row["has_policy"], name


async def test_only_the_console_role_lifts_isolation(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, app_dsn: str
) -> None:
    """The school-facing role can't lift RLS by setting ``app.rls_bypass`` and can't read the
    console schema; the console role can do both."""
    for slug in ("iso-a", "iso-b"):
        await register_and_verify(client, container, mailbox, slug=slug, email=f"h@{slug}.ng")
    console_dsn = (CONSOLE_URL or "").replace("postgresql+asyncpg://", "postgresql://")

    async def count(dsn: str) -> tuple[bool, int]:
        conn = await asyncpg.connect(dsn)
        try:
            async with conn.transaction():
                await conn.execute("SET LOCAL app.rls_bypass = 'on'")
                lifted = bool(await conn.fetchval("SELECT masms_rls_bypass()"))
                return lifted, int(await conn.fetchval("SELECT count(*) FROM school_users"))
        finally:
            await conn.close()

    assert await count(app_dsn) == (False, 0)
    assert await count(console_dsn) == (True, 2)
    app = await asyncpg.connect(app_dsn)
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.fetchval("SELECT count(*) FROM console.platform_users")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.fetchval("SELECT count(*) FROM console.platform_mfa_factors")
        assert await app.fetchval("SELECT count(*) FROM platform_staff_names") == 0
    finally:
        await app.close()
