"""analytics marts

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-25 14:20:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = """
CREATE SCHEMA IF NOT EXISTS analytics;

CREATE TABLE analytics.daily_tenant_metrics (
    tenant_id integer NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    day date NOT NULL,
    join_requests integer NOT NULL DEFAULT 0,
    approved integer NOT NULL DEFAULT 0,
    approve_failed integer NOT NULL DEFAULT 0,
    welcome_failed integer NOT NULL DEFAULT 0,
    left_channel integer NOT NULL DEFAULT 0,
    net_growth integer NOT NULL DEFAULT 0,
    messages integer NOT NULL DEFAULT 0,
    active_users integer NOT NULL DEFAULT 0,
    chat_joins integer NOT NULL DEFAULT 0,
    chat_left integer NOT NULL DEFAULT 0,
    moderation_actions integer NOT NULL DEFAULT 0,
    mutes integer NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, day)
);
CREATE INDEX ix_daily_tenant_metrics_day ON analytics.daily_tenant_metrics (day);

CREATE TABLE analytics.platform_daily (
    day date PRIMARY KEY,
    tenants_total integer NOT NULL DEFAULT 0,
    tenants_active integer NOT NULL DEFAULT 0,
    join_requests integer NOT NULL DEFAULT 0,
    approved integer NOT NULL DEFAULT 0,
    left_channel integer NOT NULL DEFAULT 0,
    messages integer NOT NULL DEFAULT 0,
    moderation_actions integer NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE analytics.tenant_overview (
    tenant_id integer PRIMARY KEY REFERENCES tenants (id) ON DELETE CASCADE,
    owner_id bigint NOT NULL,
    channel_title text,
    group_title text,
    created_at timestamptz NOT NULL,
    lang text NOT NULL,
    bot_enabled boolean NOT NULL,
    join_requests_30d integer NOT NULL DEFAULT 0,
    approved_30d integer NOT NULL DEFAULT 0,
    left_channel_30d integer NOT NULL DEFAULT 0,
    messages_30d integer NOT NULL DEFAULT 0,
    moderation_actions_30d integer NOT NULL DEFAULT 0,
    last_activity_day date,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE analytics.hourly_activity (
    tenant_id integer NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    hour smallint NOT NULL,
    messages_30d integer NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, hour)
);
"""

DOWNGRADE = """
DROP TABLE IF EXISTS analytics.hourly_activity;
DROP TABLE IF EXISTS analytics.tenant_overview;
DROP TABLE IF EXISTS analytics.platform_daily;
DROP TABLE IF EXISTS analytics.daily_tenant_metrics;
"""


def run(script: str) -> None:
    if op.get_context().dialect.name != "postgresql":
        return
    for statement in script.split(";"):
        if statement.strip():
            op.execute(statement)


def upgrade() -> None:
    run(UPGRADE)


def downgrade() -> None:
    run(DOWNGRADE)
