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


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True)
