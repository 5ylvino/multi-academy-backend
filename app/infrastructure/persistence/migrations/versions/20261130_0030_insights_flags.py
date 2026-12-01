"""insights flags

School insights need no new tables. This adds their platform flags:

- ``insights.at_risk``: students who need attention, from attendance and released results. On
  by default (no outside service, no extra cost); the owner can turn it off per plan or school.
- ``ai.report_comments``: AI drafts of report card comments. Off by default, like every feature
  that calls a paid model.

Revision ID: 0030
Revises: 0029
Create Date: 2026-11-30 11:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FLAGS = (
    (
        "insights.at_risk",
        "Students who need attention",
        "Class teachers and leaders see students flagged by attendance and results, with reasons.",
        True,
    ),
    (
        "ai.report_comments",
        "AI report card comments",
        "Class teachers and heads get AI drafts of report card comments to edit and save.",
        False,
    ),
)


def upgrade() -> None:
    for key, name, description, enabled in FLAGS:
        op.execute(
            f"""
            INSERT INTO feature_flags (key, name, description, default_enabled, updated_at)
            VALUES ('{key}', '{name}', '{description}', {str(enabled).lower()}, now())
            ON CONFLICT (key) DO NOTHING
            """
        )


def downgrade() -> None:
    op.execute("SELECT set_config('app.rls_bypass', 'on', true)")
    for key, *_ in FLAGS:
        op.execute(f"DELETE FROM tenant_flag_overrides WHERE flag_key = '{key}'")
        op.execute(f"DELETE FROM feature_flags WHERE key = '{key}'")
