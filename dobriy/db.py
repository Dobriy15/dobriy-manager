from sqlalchemy import (
    BigInteger,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

metadata = MetaData()

tenants = Table(
    "tenants",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("owner_id", BigInteger, nullable=False, index=True),
    Column("created_at", Float, nullable=False),
    Column("trial_until", Float, nullable=False, server_default="0"),
    Column("paid_until", Float, nullable=False, server_default="0"),
    Column("sub_user_id", BigInteger),
    Column("sub_charge_id", Text),
    Column("sub_canceled", Integer, nullable=False, server_default="0"),
    Column("notice", String(32), nullable=False, server_default=""),
)

chats = Table(
    "chats",
    metadata,
    Column("chat_id", BigInteger, primary_key=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("kind", String(16), nullable=False),
    Column("title", Text, nullable=False, default=""),
)

users = Table(
    "users",
    metadata,
    Column("user_id", BigInteger, primary_key=True),
    Column("lang", String(8), nullable=False),
)

settings = Table(
    "settings",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
)

stats = Table(
    "stats",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("kind", String(32), primary_key=True),
    Column("count", Integer, nullable=False, default=0),
)

pending = Table(
    "pending",
    metadata,
    Column("channel_id", BigInteger, primary_key=True),
    Column("user_id", BigInteger, primary_key=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("username", Text),
    Column("approve_at", Float, nullable=False),
)

waiting = Table(
    "waiting",
    metadata,
    Column("channel_id", BigInteger, primary_key=True),
    Column("user_id", BigInteger, primary_key=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("username", Text),
    Column("requested_at", Float, nullable=False),
)

stopwords = Table(
    "stopwords",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("word", Text, primary_key=True),
)

strikes = Table(
    "strikes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
    Column("user_id", BigInteger, nullable=False),
    Column("at", Float, nullable=False, index=True),
    Index("ix_strikes_tenant_user", "tenant_id", "user_id"),
)

activity = Table(
    "activity",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("user_id", BigInteger, primary_key=True),
    Column("name", Text, nullable=False),
    Column("messages", Integer, nullable=False, default=0),
)

hours = Table(
    "hours",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("hour", Integer, primary_key=True),
    Column("count", Integer, nullable=False, default=0),
)

violators = Table(
    "violators",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("user_id", BigInteger, primary_key=True),
    Column("name", Text, nullable=False),
    Column("count", Integer, nullable=False, default=0),
)

cleanup = Table(
    "cleanup",
    metadata,
    Column("chat_id", BigInteger, primary_key=True),
    Column("message_id", BigInteger, primary_key=True),
    Column("delete_at", Float, nullable=False),
)

payments = Table(
    "payments",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("user_id", BigInteger, nullable=False),
    Column("charge_id", Text, nullable=False, unique=True),
    Column("plan", String(16), nullable=False),
    Column("stars", Integer, nullable=False),
    Column("days", Integer, nullable=False),
    Column("recurring", Integer, nullable=False, server_default="0"),
    Column("created_at", Float, nullable=False, index=True),
    Column("refunded_at", Float),
)

captcha = Table(
    "captcha",
    metadata,
    Column("chat_id", BigInteger, primary_key=True, autoincrement=False),
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
    Column("message_id", BigInteger),
    Column("deadline", Float, nullable=False),
)

posts = Table(
    "posts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("kind", String(16), nullable=False, server_default="post"),
    Column("status", String(16), nullable=False, server_default="draft"),
    Column("source_chat_id", BigInteger, nullable=False),
    Column("source_message_id", BigInteger, nullable=False),
    Column("button_text", Text),
    Column("button_url", Text),
    Column("targets", String(16), nullable=False, server_default="channel"),
    Column("pin", Integer, nullable=False, server_default="0"),
    Column("send_at", Float, index=True),
    Column("sent_at", Float),
    Column("error", Text),
    Column("created_by", BigInteger, nullable=False),
    Column("created_at", Float, nullable=False),
    Column("repeat", String(8), nullable=False, server_default=""),
    Column("delete_after", Integer, nullable=False, server_default="0"),
)

member_log = Table(
    "member_log",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("kind", String(8), primary_key=True),
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("joined_at", Float, nullable=False, index=True),
    Column("left_at", Float),
)

join_hours = Table(
    "join_hours",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("hour", Integer, primary_key=True, autoincrement=False),
    Column("count", Integer, nullable=False, default=0),
)

referrals = Table(
    "referrals",
    metadata,
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("referrer_id", BigInteger, nullable=False, index=True),
    Column("created_at", Float, nullable=False),
    Column("rewarded_at", Float),
)

platform_accounts = Table(
    "platform_accounts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("platform", String(16), nullable=False),
    Column("external_id", Text, nullable=False),
    Column("handle", Text, nullable=False),
    Column("url", Text, nullable=False),
    Column("live", Integer, nullable=False, server_default="0"),
    Column("stream_id", Text),
    Column("title", Text),
    Column("game", Text),
    Column("viewers", Integer, nullable=False, server_default="0"),
    Column("started_at", Float),
    Column("offline_checks", Integer, nullable=False, server_default="0"),
    Column("seen", Text, nullable=False, server_default="[]"),
    Column("updated_at", Float),
    UniqueConstraint("tenant_id", "platform", name="uq_platform_accounts_tenant_platform"),
)

stream_sessions = Table(
    "stream_sessions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("started_at", Float, nullable=False, index=True),
    Column("ended_at", Float),
    Column("platforms", Text, nullable=False, server_default=""),
    Column("title", Text),
    Column("game", Text),
    Column("peak_viewers", Integer, nullable=False, server_default="0"),
    Column("channel_message_id", BigInteger),
    Column("group_message_id", BigInteger),
    Column("photo", Integer, nullable=False, server_default="0"),
    Column("vod_url", Text),
)

schedule = Table(
    "schedule",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("weekday", Integer, nullable=False),
    Column("time", String(5), nullable=False),
    Column("title", Text, nullable=False, server_default=""),
    Column("source", String(16), nullable=False, server_default="manual"),
)

vip_members = Table(
    "vip_members",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("twitch_id", Text),
    Column("twitch_login", Text),
    Column("access_token", Text),
    Column("refresh_token", Text),
    Column("expires_at", Float, nullable=False, server_default="0"),
    Column("status", String(16), nullable=False, server_default="pending"),
    Column("checked_at", Float, nullable=False, server_default="0"),
    Column("failures", Integer, nullable=False, server_default="0"),
)

giveaways = Table(
    "giveaways",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("prize", Text, nullable=False),
    Column("winners", Integer, nullable=False, server_default="1"),
    Column("ends_at", Float, index=True),
    Column("require_member", Integer, nullable=False, server_default="1"),
    Column("require_active", Integer, nullable=False, server_default="0"),
    Column("status", String(16), nullable=False, server_default="draft"),
    Column("chat_id", BigInteger),
    Column("message_id", BigInteger),
    Column("shown_count", Integer, nullable=False, server_default="0"),
    Column("result", Text),
    Column("created_by", BigInteger, nullable=False),
    Column("created_at", Float, nullable=False),
)

giveaway_entries = Table(
    "giveaway_entries",
    metadata,
    Column("giveaway_id", Integer, ForeignKey("giveaways.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("name", Text, nullable=False),
    Column("created_at", Float, nullable=False),
)

invite_links = Table(
    "invite_links",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("chat_id", BigInteger, nullable=False),
    Column("kind", String(8), nullable=False, server_default="track"),
    Column("link", Text, nullable=False, unique=True),
    Column("name", Text, nullable=False),
    Column("cost", Float, nullable=False, server_default="0"),
    Column("price", Integer, nullable=False, server_default="0"),
    Column("revoked", Integer, nullable=False, server_default="0"),
    Column("created_at", Float, nullable=False),
)

link_members = Table(
    "link_members",
    metadata,
    Column("link_id", Integer, ForeignKey("invite_links.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("requested_at", Float),
    Column("joined_at", Float, index=True),
    Column("left_at", Float),
)

audience = Table(
    "audience",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("name", Text, nullable=False, server_default=""),
    Column("link_id", Integer),
    Column("subscribed_at", Float, nullable=False, index=True),
    Column("status", String(8), nullable=False, server_default="active"),
    Column("last_delay", Integer, nullable=False, server_default="-1"),
)

funnel_steps = Table(
    "funnel_steps",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("delay", Integer, nullable=False),
    Column("source_chat_id", BigInteger, nullable=False),
    Column("source_message_id", BigInteger, nullable=False),
    Column("button_text", Text),
    Column("button_url", Text),
    Column("created_at", Float, nullable=False),
)

broadcasts = Table(
    "broadcasts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("source_chat_id", BigInteger, nullable=False),
    Column("source_message_id", BigInteger, nullable=False),
    Column("button_text", Text),
    Column("button_url", Text),
    Column("audience", String(16), nullable=False, server_default="all"),
    Column("status", String(16), nullable=False, server_default="draft"),
    Column("send_at", Float, index=True),
    Column("total", Integer, nullable=False, server_default="0"),
    Column("sent", Integer, nullable=False, server_default="0"),
    Column("failed", Integer, nullable=False, server_default="0"),
    Column("cursor", BigInteger, nullable=False, server_default="0"),
    Column("created_by", BigInteger, nullable=False),
    Column("created_at", Float, nullable=False),
    Column("finished_at", Float),
)

suggestions = Table(
    "suggestions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("user_id", BigInteger, nullable=False),
    Column("name", Text, nullable=False, server_default=""),
    Column("chat_id", BigInteger, nullable=False),
    Column("message_id", BigInteger, nullable=False),
    Column("status", String(16), nullable=False, server_default="pending"),
    Column("created_at", Float, nullable=False),
    Column("decided_by", BigInteger),
    Column("decided_at", Float),
)

suggest_bans = Table(
    "suggest_bans",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
)

feeds = Table(
    "feeds",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("url", Text, nullable=False),
    Column("title", Text, nullable=False, server_default=""),
    Column("seen", Text, nullable=False, server_default="[]"),
    Column("failures", Integer, nullable=False, server_default="0"),
    Column("checked_at", Float, nullable=False, server_default="0"),
    Column("posted", Integer, nullable=False, server_default="0"),
    Column("created_at", Float, nullable=False),
)

team = Table(
    "team",
    metadata,
    Column("tenant_id", Integer, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", BigInteger, primary_key=True, autoincrement=False, index=True),
    Column("role", String(16), nullable=False),
    Column("name", Text, nullable=False, server_default=""),
    Column("added_at", Float, nullable=False),
)

free_users = Table(
    "free_users",
    metadata,
    Column("user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("note", Text, nullable=False, server_default=""),
    Column("added_by", BigInteger, nullable=False),
    Column("added_at", Float, nullable=False),
)


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True)
