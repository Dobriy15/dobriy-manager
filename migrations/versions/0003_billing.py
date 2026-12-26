"""billing

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-26 01:08:23.432513
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRIAL_SECONDS = 7 * 86400

ANALYTICS_UPGRADE = """
ALTER TABLE analytics.tenant_overview
    ADD COLUMN access TEXT NOT NULL DEFAULT 'trial',
    ADD COLUMN access_until timestamptz,
    ADD COLUMN auto_renew boolean NOT NULL DEFAULT false,
    ADD COLUMN stars_total integer NOT NULL DEFAULT 0;
ALTER TABLE analytics.platform_daily
    ADD COLUMN revenue_stars integer NOT NULL DEFAULT 0,
    ADD COLUMN payments integer NOT NULL DEFAULT 0,
    ADD COLUMN paying_clients integer NOT NULL DEFAULT 0,
    ADD COLUMN trial_clients integer NOT NULL DEFAULT 0
"""

ANALYTICS_DOWNGRADE = """
ALTER TABLE analytics.platform_daily
    DROP COLUMN trial_clients,
    DROP COLUMN paying_clients,
    DROP COLUMN payments,
    DROP COLUMN revenue_stars;
ALTER TABLE analytics.tenant_overview
    DROP COLUMN stars_total,
    DROP COLUMN auto_renew,
    DROP COLUMN access_until,
    DROP COLUMN access
"""


def run(script: str) -> None:
    if op.get_context().dialect.name != "postgresql":
        return
    for statement in script.split(";"):
        if statement.strip():
            op.execute(statement)


def upgrade() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("charge_id", sa.Text(), nullable=False),
        sa.Column("plan", sa.String(length=16), nullable=False),
        sa.Column("stars", sa.Integer(), nullable=False),
        sa.Column("days", sa.Integer(), nullable=False),
        sa.Column("recurring", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("refunded_at", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("charge_id"),
    )
    op.create_index(op.f("ix_payments_created_at"), "payments", ["created_at"], unique=False)
    op.create_index(op.f("ix_payments_tenant_id"), "payments", ["tenant_id"], unique=False)
    op.add_column("tenants", sa.Column("trial_until", sa.Float(), server_default="0", nullable=False))
    op.add_column("tenants", sa.Column("paid_until", sa.Float(), server_default="0", nullable=False))
    op.add_column("tenants", sa.Column("sub_user_id", sa.BigInteger(), nullable=True))
    op.add_column("tenants", sa.Column("sub_charge_id", sa.Text(), nullable=True))
    op.add_column("tenants", sa.Column("sub_canceled", sa.Integer(), server_default="0", nullable=False))
    op.add_column("tenants", sa.Column("notice", sa.String(length=32), server_default="", nullable=False))
    op.execute(sa.text(f"UPDATE tenants SET trial_until = created_at + {TRIAL_SECONDS}"))
    run(ANALYTICS_UPGRADE)


def downgrade() -> None:
    run(ANALYTICS_DOWNGRADE)
    with op.batch_alter_table("tenants") as batch:
        for column in ("notice", "sub_canceled", "sub_charge_id", "sub_user_id", "paid_until", "trial_until"):
            batch.drop_column(column)
    op.drop_index(op.f("ix_payments_tenant_id"), table_name="payments")
    op.drop_index(op.f("ix_payments_created_at"), table_name="payments")
    op.drop_table("payments")
