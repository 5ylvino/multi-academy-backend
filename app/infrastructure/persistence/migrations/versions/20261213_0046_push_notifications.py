"""push notifications for the mobile app

- ``communication_push_devices``: a phone's Expo push token, registered by the signed-in person
  for the sign-in (session family) that registered it. A token is unique within a school. RLS.
- ``communication_push_tickets``: Expo's receipt ids for messages it accepted, kept until the
  worker has checked them (about 15 minutes) so phones that no longer exist are dropped. RLS.
- ``communication_announcements.pushed_at``: set once when the worker queues the push for an
  announcement that went live. Announcements that exist already count as pushed, so deploying
  this never sends old notices.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-13 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEVICES = "communication_push_devices"
TICKETS = "communication_push_tickets"
ANNOUNCEMENTS = "communication_announcements"


def _isolate(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {table}
        USING (tenant_id = masms_current_tenant() OR masms_rls_bypass())
        WITH CHECK (tenant_id = masms_current_tenant() OR masms_rls_bypass())
        """
    )
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
            EXECUTE 'REVOKE ALL ON {table} FROM masms_app';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO masms_app';
          END IF;
        END
        $$;
        """
    )


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        DEVICES,
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("id", uuid, nullable=False),
        sa.Column("user_id", uuid, nullable=False),
        sa.Column("session_family", uuid, nullable=False),
        sa.Column("token", sa.String(length=255), nullable=False),
        sa.Column("platform", sa.String(length=8), nullable=False),
        sa.Column("app_version", sa.String(length=32), nullable=True),
        sa.Column("locale", sa.String(length=35), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "platform IN ('ios', 'android')",
            name=op.f("ck_communication_push_devices_platform_known"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["school_users.tenant_id", "school_users.id"],
            name=op.f("fk_communication_push_devices_tenant_id_school_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_communication_push_devices")),
    )
    op.create_index(
        "uq_communication_push_devices_token", DEVICES, ["tenant_id", "token"], unique=True
    )
    op.create_index("ix_communication_push_devices_user", DEVICES, ["tenant_id", "user_id"])
    op.create_index("ix_communication_push_devices_seen", DEVICES, ["last_seen_at"])
    _isolate(DEVICES)

    op.create_table(
        TICKETS,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("device_id", uuid, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "device_id"],
            [f"{DEVICES}.tenant_id", f"{DEVICES}.id"],
            name=op.f("fk_communication_push_tickets_tenant_id_communication_push_devices"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_communication_push_tickets")),
    )
    op.create_index("ix_communication_push_tickets_created", TICKETS, ["created_at"])
    _isolate(TICKETS)

    op.add_column(ANNOUNCEMENTS, sa.Column("pushed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(f"UPDATE {ANNOUNCEMENTS} SET pushed_at = now()")
    op.create_index(
        "ix_communication_announcements_unpushed",
        ANNOUNCEMENTS,
        ["publish_at"],
        postgresql_where=sa.text("pushed_at IS NULL AND withdrawn_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_communication_announcements_unpushed",
        table_name=ANNOUNCEMENTS,
        postgresql_where=sa.text("pushed_at IS NULL AND withdrawn_at IS NULL"),
    )
    op.drop_column(ANNOUNCEMENTS, "pushed_at")
    for table in (TICKETS, DEVICES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.drop_index("ix_communication_push_tickets_created", table_name=TICKETS)
    op.drop_table(TICKETS)
    op.drop_index("ix_communication_push_devices_seen", table_name=DEVICES)
    op.drop_index("ix_communication_push_devices_user", table_name=DEVICES)
    op.drop_index("uq_communication_push_devices_token", table_name=DEVICES)
    op.drop_table(DEVICES)
