"""Alembic environment. Migrations run with the migration role (MASMS_MIGRATION_DATABASE_URL),
which owns the tables; the app role only gets DML grants."""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.infrastructure.config.settings import get_settings, normalize_database_url
from app.infrastructure.persistence import models  # noqa: F401  (registers tables)
from app.infrastructure.persistence.sqlalchemy.base import Base

target_metadata = Base.metadata


def _url() -> str:
    settings = get_settings()
    configured = settings.migration_database_url or settings.database_url
    override = os.environ.get("MASMS_MIGRATION_DATABASE_URL")
    return normalize_database_url(override) if override else configured.get_secret_value()


def run_migrations_offline() -> None:
    context.configure(
        url=_url(), target_metadata=target_metadata, literal_binds=True, compare_type=True
    )
    with context.begin_transaction():
        context.run_migrations()


#: Schemas the models live in. Others (extensions, the provider's own) are left alone.
SCHEMAS = {"console"}


def _include_name(name, type_, parent_names) -> bool:  # type: ignore[no-untyped-def]
    if type_ == "schema":
        return name is None or name in SCHEMAS
    return True


def _run(connection) -> None:  # type: ignore[no-untyped-def]
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_schemas=True,
        include_name=_include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
