"""Whether the database has every migration this code expects.

An API started against a database that is behind its code fails on whichever request first
touches the missing change, with nothing pointing at the cause. Readiness and startup use this to
say so plainly instead. A database that is *ahead* (migrated before the old code is replaced) is
fine: migrations here are written to be backward compatible for one release.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

_MIGRATIONS = Path(__file__).parent / "migrations"


@cache
def _scripts() -> ScriptDirectory:
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    return ScriptDirectory.from_config(config)


def expected_revision() -> str:
    """The newest migration shipped with this code."""
    head = _scripts().get_current_head()
    if head is None:  # pragma: no cover - the repository always has migrations
        raise RuntimeError("no migrations found")
    return head


async def applied_revision(conn: AsyncConnection) -> str | None:
    """The database's revision, or ``None`` when it predates ``schema_revision()`` (0045)."""
    try:
        return (await conn.execute(text("SELECT schema_revision()"))).scalar_one_or_none()
    except DBAPIError:
        return None


def schema_status(applied: str | None) -> str:
    """``ok``, or what an operator needs to read: how far behind the database is."""
    expected = expected_revision()
    if applied == expected:
        return "ok"
    if applied is not None:
        try:
            _scripts().get_revision(applied)
        except Exception:
            return "ok"  # a revision this code doesn't know: the database is ahead of it
    at = applied or "a revision before 0045"
    return f"behind: database at {at}, code expects {expected}; run `alembic upgrade head`"
