"""grade levels and numbered terms

Replaces the three fixed bands (nursery, primary, secondary) with each school's own ordered list
of levels (Creche, Nursery 1, ... SS 3), each in one section, and replaces the fixed term codes
(first, second, third) with terms numbered by date inside their session.

- ``grade_levels``: per school, code, name, ordinal (unique, deferrable for re-ordering), ISCED
  stage and section. RLS; the app may read, add and change, never delete (a level is retired by
  ``active = false``).
- Every table that held a band now holds a grade level code with a foreign key to the school's
  list, and the column is renamed ``grade_level``. Array columns (calendar events, tutor
  profiles) are checked by the app.
- ``academic_section_levels`` and ``tenants.school_levels`` go: the grade level row says which
  section it belongs to.
- ``academic_terms.code`` becomes ``number`` (1-6, unique per session, deferrable).
- ``finance_fee_items.terms`` becomes ``term_numbers``.

Existing rows keep their band as a grade level of the same code, so nothing is lost on a dev
database. Nothing is deployed, so there is no production data to carry.

Revision ID: 0033
Revises: 0032
Create Date: 2026-11-30 15:10:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: (table, nullable) for tables whose band column becomes a grade level reference.
LEVEL_TABLES: tuple[tuple[str, bool], ...] = (
    ("academic_classes", False),
    ("academic_subjects", False),
    ("assessment_components", False),
    ("assessment_grade_bands", False),
    ("cbt_questions", False),
    ("cbt_exams", False),
    ("consent_slips", False),
    ("finance_fee_items", True),
    ("library_books", True),
)
#: Tables whose band column only records the learner's level at the time (no foreign key).
SNAPSHOT_TABLES = ("tutor_sessions",)
OLD_CHECKS = {
    "assessment_components": "ck_assessment_components_level_known",
    "assessment_grade_bands": "ck_assessment_grade_bands_level_known",
    "cbt_questions": "ck_cbt_questions_level_known",
    "cbt_exams": "ck_cbt_exams_level_known",
    "consent_slips": "ck_consent_slips_level_known",
    "library_books": "ck_library_books_level_known",
    "calendar_events": "ck_calendar_events_levels_known",
    "tutor_profiles": "ck_tutor_profiles_levels_known",
}


def _fk_name(table: str) -> str:
    return f"fk_{table}_grade_level_grade_levels"[:63]


def upgrade() -> None:
    op.create_table(
        "grade_levels",
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("ordinal", sa.SmallInteger(), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("section_id", sa.UUID(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "stage IN ('early_childhood', 'primary', 'lower_secondary', 'upper_secondary')",
            name=op.f("ck_grade_levels_stage_known"),
        ),
        sa.CheckConstraint("ordinal BETWEEN 1 AND 99", name=op.f("ck_grade_levels_ordinal_range")),
        sa.CheckConstraint(
            "code ~ '^[a-z0-9][a-z0-9_-]{0,15}$'", name=op.f("ck_grade_levels_code_format")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_grade_levels_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "section_id"],
            ["academic_sections.tenant_id", "academic_sections.id"],
            name="fk_grade_levels_section",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "code", name=op.f("pk_grade_levels")),
        sa.UniqueConstraint(
            "tenant_id",
            "ordinal",
            name="uq_grade_levels_ordinal",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index("ix_grade_levels_section", "grade_levels", ["tenant_id", "section_id"])
    # Each band a school used becomes a grade level of the same code, in its section.
    op.execute(
        """
        INSERT INTO grade_levels (tenant_id, code, name, ordinal, stage, section_id, created_at)
        SELECT sl.tenant_id, sl.school_level, initcap(sl.school_level),
               CASE sl.school_level WHEN 'nursery' THEN 1 WHEN 'primary' THEN 2 ELSE 3 END,
               CASE sl.school_level WHEN 'nursery' THEN 'early_childhood'
                    WHEN 'primary' THEN 'primary' ELSE 'lower_secondary' END,
               sl.section_id, now()
        FROM academic_section_levels sl
        """
    )
    for table, name in OLD_CHECKS.items():
        op.drop_constraint(op.f(name), table, type_="check")
    for table, _ in LEVEL_TABLES:
        op.alter_column(
            table, "school_level", new_column_name="grade_level", type_=sa.String(length=16)
        )
        op.create_foreign_key(
            _fk_name(table),
            table,
            "grade_levels",
            ["tenant_id", "grade_level"],
            ["tenant_id", "code"],
            ondelete="RESTRICT",
        )
    for table in SNAPSHOT_TABLES:
        op.alter_column(table, "school_level", new_column_name="grade_level")
    op.create_check_constraint(
        op.f("ck_tutor_profiles_levels_present"),
        "tutor_profiles",
        "cardinality(levels) BETWEEN 1 AND 30",
    )
    op.drop_table("academic_section_levels")
    op.drop_column("tenants", "school_levels")

    # Terms: numbered by date within their session.
    op.add_column("academic_terms", sa.Column("number", sa.SmallInteger(), nullable=True))
    op.execute(
        """
        UPDATE academic_terms t SET number = n.rn
        FROM (SELECT tenant_id, id,
                     row_number() OVER (PARTITION BY tenant_id, session_id ORDER BY starts_on) AS rn
              FROM academic_terms) n
        WHERE n.tenant_id = t.tenant_id AND n.id = t.id
        """
    )
    op.alter_column("academic_terms", "number", nullable=False)
    op.drop_index("uq_academic_terms_session_code", table_name="academic_terms")
    op.drop_column("academic_terms", "code")
    op.create_unique_constraint(
        "uq_academic_terms_session_number",
        "academic_terms",
        ["tenant_id", "session_id", "number"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_check_constraint(
        op.f("ck_academic_terms_term_number_range"), "academic_terms", "number BETWEEN 1 AND 6"
    )

    # Fee items name terms by number.
    op.add_column(
        "finance_fee_items",
        sa.Column(
            "term_numbers",
            sa.ARRAY(sa.SmallInteger()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.execute(
        """
        UPDATE finance_fee_items SET term_numbers = ARRAY(
          SELECT CASE x WHEN 'first' THEN 1 WHEN 'second' THEN 2 ELSE 3 END::smallint
          FROM unnest(terms) AS x)
        """
    )
    op.drop_column("finance_fee_items", "terms")

    op.execute("ALTER TABLE grade_levels ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE grade_levels FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON grade_levels
        USING (tenant_id = masms_current_tenant() OR masms_rls_bypass())
        WITH CHECK (tenant_id = masms_current_tenant() OR masms_rls_bypass())
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
            EXECUTE 'REVOKE ALL ON grade_levels FROM masms_app';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE ON grade_levels TO masms_app';
          END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.add_column(
        "finance_fee_items",
        sa.Column(
            "terms", sa.ARRAY(sa.String(length=16)), server_default=sa.text("'{}'"), nullable=False
        ),
    )
    op.execute(
        """
        UPDATE finance_fee_items SET terms = ARRAY(
          SELECT (ARRAY['first', 'second', 'third'])[least(x, 3)]
          FROM unnest(term_numbers) AS x)
        """
    )
    op.drop_column("finance_fee_items", "term_numbers")

    op.drop_constraint(op.f("ck_academic_terms_term_number_range"), "academic_terms", type_="check")
    op.drop_constraint("uq_academic_terms_session_number", "academic_terms", type_="unique")
    op.add_column("academic_terms", sa.Column("code", sa.String(length=16), nullable=True))
    op.execute(
        "UPDATE academic_terms SET code = (ARRAY['first', 'second', 'third'])[least(number, 3)]"
    )
    op.alter_column("academic_terms", "code", nullable=False)
    op.drop_column("academic_terms", "number")
    op.create_index(
        "uq_academic_terms_session_code",
        "academic_terms",
        ["tenant_id", "session_id", "code"],
        unique=True,
    )

    # Back to bands: each grade level maps to the band of its stage.
    band = (
        "CASE g.stage WHEN 'early_childhood' THEN 'nursery' WHEN 'primary' THEN 'primary' "
        "ELSE 'secondary' END"
    )
    op.add_column(
        "tenants",
        sa.Column(
            "school_levels",
            sa.ARRAY(sa.String(length=16)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.execute(
        f"""
        UPDATE tenants t SET school_levels = ARRAY(
          SELECT DISTINCT {band} FROM grade_levels g WHERE g.tenant_id = t.id)
        """
    )
    op.create_table(
        "academic_section_levels",
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("school_level", sa.String(length=16), nullable=False),
        sa.Column("section_id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "school_level IN ('nursery', 'primary', 'secondary')",
            name=op.f("ck_academic_section_levels_level_known"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "section_id"],
            ["academic_sections.tenant_id", "academic_sections.id"],
            name="fk_academic_section_levels_section",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "school_level", name=op.f("pk_academic_section_levels")
        ),
    )
    op.create_index(
        "ix_academic_section_levels_section",
        "academic_section_levels",
        ["tenant_id", "section_id"],
    )
    op.execute(
        f"""
        INSERT INTO academic_section_levels (tenant_id, school_level, section_id)
        SELECT DISTINCT ON (g.tenant_id, {band}) g.tenant_id, {band}, g.section_id
        FROM grade_levels g ORDER BY g.tenant_id, {band}, g.ordinal
        """
    )
    for table in SNAPSHOT_TABLES:
        op.alter_column(table, "grade_level", new_column_name="school_level")
    op.drop_constraint(op.f("ck_tutor_profiles_levels_present"), "tutor_profiles", type_="check")
    for table in ("calendar_events", "tutor_profiles"):
        op.execute(
            f"""
            UPDATE {table} x SET levels = ARRAY(
              SELECT DISTINCT {band} FROM grade_levels g
              WHERE g.tenant_id = x.tenant_id AND g.code = ANY (x.levels))
            """
        )
    for table, _ in LEVEL_TABLES:
        op.drop_constraint(_fk_name(table), table, type_="foreignkey")
        op.execute(
            f"""
            UPDATE {table} x SET grade_level = {band}
            FROM grade_levels g WHERE g.tenant_id = x.tenant_id AND g.code = x.grade_level
            """
        )
        op.alter_column(table, "grade_level", new_column_name="school_level")
    for table in ("assessment_components", "assessment_grade_bands"):
        op.alter_column(table, "school_level", type_=sa.String(length=12))
    for table, name in OLD_CHECKS.items():
        column = "levels" if name.endswith("levels_known") else "school_level"
        if column == "levels":
            expr = "levels <@ ARRAY['nursery', 'primary', 'secondary']::varchar[]"
            if table == "tutor_profiles":
                expr += " AND cardinality(levels) >= 1"
        elif table == "library_books":
            expr = "school_level IS NULL OR school_level IN ('nursery', 'primary', 'secondary')"
        else:
            expr = "school_level IN ('nursery', 'primary', 'secondary')"
        op.create_check_constraint(name.removeprefix(f"ck_{table}_"), table, expr)
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON grade_levels")
    op.drop_table("grade_levels")
