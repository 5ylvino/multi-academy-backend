from __future__ import annotations

from app.infrastructure.persistence.schema_version import expected_revision, schema_status


def test_expected_revision_is_the_newest_migration() -> None:
    assert expected_revision() >= "0045"


def test_up_to_date_and_ahead_are_ok() -> None:
    assert schema_status(expected_revision()) == "ok"
    # Migrated before this code was replaced: a revision it doesn't know yet.
    assert schema_status("9999") == "ok"


def test_behind_names_both_revisions_and_the_fix() -> None:
    status = schema_status("0043")
    assert status == (
        f"behind: database at 0043, code expects {expected_revision()}; run `alembic upgrade head`"
    )


def test_before_the_revision_function_existed_is_behind() -> None:
    assert schema_status(None).startswith("behind: database at a revision before 0045")
