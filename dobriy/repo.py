import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, delete, distinct, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from dobriy import db
from dobriy.config import DAY, DEFAULT_SETTINGS, OWNER_IDS, REF_TRIAL_BONUS_DAYS, TRIAL_DAYS, local_now
from dobriy.metrics import EVENTS

STAT_KINDS = (
    "join",
    "approved",
    "approve_failed",
    "welcome_failed",
    "left",
    "grp_msg",
    "grp_join",
    "grp_left",
    "mod_link",
    "mod_forward",
    "mod_stopword",
    "mod_channel",
    "mod_flood",
    "mod_mute",
    "captcha_pass",
    "captcha_kick",
    "welcome_sent",
    "post_sent",
    "raid",
    "giveaway",
    "broadcast_sent",
    "funnel_sent",
    "suggest_in",
    "suggest_pub",
    "rss_post",
)


@dataclass(frozen=True)
class Access:
    kind: str
    until: float
    recurring: bool = False
    sub_user_id: int | None = None
    sub_charge_id: str | None = None

    @property
    def active(self) -> bool:
        return self.kind in ("owner", "free") or self.until > time.time()

    @property
    def days_left(self) -> int:
        return max(0, int((self.until - time.time() + DAY - 1) // DAY))


@dataclass(frozen=True)
class ChatRef:
    chat_id: int
    tenant_id: int
    kind: str
    title: str


def today() -> str:
    return local_now().strftime("%Y-%m-%d")


def since(days: int) -> str:
    return (local_now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")


class Repo:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine
        self._upsert = pg_insert if engine.dialect.name == "postgresql" else sqlite_insert
        self._chats: dict[int, ChatRef | None] = {}
        self._tenant_chats: dict[int, dict[str, ChatRef]] = {}
        self._settings: dict[int, dict[str, str]] = {}
        self._access: dict[int, Access] = {}
        self._free_ids: set[int] | None = None

    async def close(self) -> None:
        await self.engine.dispose()

    async def _all(self, query) -> list:
        async with self.engine.connect() as conn:
            return list((await conn.execute(query)).all())

    async def _one(self, query):
        async with self.engine.connect() as conn:
            return (await conn.execute(query)).first()

    async def _run(self, *queries) -> int:
        async with self.engine.begin() as conn:
            count = 0
            for query in queries:
                result = await conn.execute(query)
                count += max(result.rowcount or 0, 0)
            return count

    async def user_lang(self, user_id: int) -> str | None:
        row = await self._one(select(db.users.c.lang).where(db.users.c.user_id == user_id))
        return row[0] if row else None

    async def set_user_lang(self, user_id: int, lang: str) -> None:
        stmt = self._upsert(db.users).values(user_id=user_id, lang=lang)
        await self._run(stmt.on_conflict_do_update(index_elements=["user_id"], set_={"lang": lang}))

    async def create_tenant(self, owner_id: int, stopwords: list[str]) -> int:
        now = time.time()
        first = not await self.tenants_of(owner_id)
        bonus = REF_TRIAL_BONUS_DAYS if first and await self.referral(owner_id) is not None else 0
        trial_until = now + (TRIAL_DAYS + bonus) * DAY if first else now
        async with self.engine.begin() as conn:
            result = await conn.execute(
                insert(db.tenants).values(owner_id=owner_id, created_at=now, trial_until=trial_until)
            )
            tenant_id = result.inserted_primary_key[0]
            if stopwords:
                await conn.execute(insert(db.stopwords), [{"tenant_id": tenant_id, "word": w} for w in stopwords])
        return tenant_id

    async def tenants_of(self, user_id: int) -> list[int]:
        rows = await self._all(
            select(db.tenants.c.id).where(db.tenants.c.owner_id == user_id).order_by(db.tenants.c.id)
        )
        return [row[0] for row in rows]

    async def owner_of(self, tenant_id: int) -> int | None:
        row = await self._one(select(db.tenants.c.owner_id).where(db.tenants.c.id == tenant_id))
        return row[0] if row else None

    async def tenant(self, tenant_id: int):
        return await self._one(select(db.tenants).where(db.tenants.c.id == tenant_id))

    async def all_tenants(self) -> list:
        return await self._all(select(db.tenants).order_by(db.tenants.c.id.desc()))

    async def access(self, tenant_id: int) -> Access:
        if tenant_id not in self._access:
            row = await self.tenant(tenant_id)
            if row is None:
                return Access("expired", 0.0)
            self._access[tenant_id] = await self.make_access(row)
        return self._access[tenant_id]

    async def free_ids(self) -> set[int]:
        if self._free_ids is None:
            self._free_ids = {row.user_id for row in await self._all(select(db.free_users.c.user_id))}
        return self._free_ids

    async def free_users(self) -> list:
        return await self._all(select(db.free_users).order_by(db.free_users.c.added_at))

    async def add_free(self, user_id: int, note: str, added_by: int) -> None:
        stmt = self._upsert(db.free_users).values(user_id=user_id, note=note, added_by=added_by, added_at=time.time())
        await self._run(stmt.on_conflict_do_update(index_elements=["user_id"], set_={"note": note}))
        self._free_ids = None
        self._access.clear()

    async def remove_free(self, user_id: int) -> bool:
        removed = await self._run(delete(db.free_users).where(db.free_users.c.user_id == user_id))
        self._free_ids = None
        self._access.clear()
        return bool(removed)

    async def make_access(self, row) -> Access:
        if row.owner_id in OWNER_IDS:
            return Access("owner", float("inf"))
        if row.owner_id in await self.free_ids():
            return Access("free", float("inf"))
        recurring = bool(row.sub_charge_id) and not row.sub_canceled
        common = {"recurring": recurring, "sub_user_id": row.sub_user_id, "sub_charge_id": row.sub_charge_id}
        if row.paid_until >= row.trial_until and row.paid_until > 0:
            return Access("paid", row.paid_until, **common)
        return Access("trial", row.trial_until, **common)

    async def running(self, tenant_id: int) -> bool:
        return await self.enabled(tenant_id, "bot_enabled") and (await self.access(tenant_id)).active

    async def update_tenant(self, tenant_id: int, **values) -> None:
        await self._run(update(db.tenants).where(db.tenants.c.id == tenant_id).values(**values))
        self._access.pop(tenant_id, None)

    async def add_payment(self, **values) -> int | None:
        exists = await self._one(select(db.payments.c.id).where(db.payments.c.charge_id == values["charge_id"]))
        if exists:
            return None
        async with self.engine.begin() as conn:
            result = await conn.execute(insert(db.payments).values(created_at=time.time(), **values))
            return result.inserted_primary_key[0]

    async def payment(self, payment_id: int):
        return await self._one(select(db.payments).where(db.payments.c.id == payment_id))

    async def payments(self, tenant_id: int | None = None, limit: int = 20, offset: int = 0) -> list:
        query = select(db.payments).order_by(db.payments.c.id.desc()).limit(limit).offset(offset)
        if tenant_id is not None:
            query = query.where(db.payments.c.tenant_id == tenant_id)
        return await self._all(query)

    async def mark_refunded(self, payment_id: int) -> None:
        await self._run(update(db.payments).where(db.payments.c.id == payment_id).values(refunded_at=time.time()))

    async def revenue(self, days: int | None = None) -> tuple[int, int]:
        query = select(func.coalesce(func.sum(db.payments.c.stars), 0), func.count()).where(
            db.payments.c.refunded_at.is_(None), db.payments.c.stars > 0
        )
        if days is not None:
            query = query.where(db.payments.c.created_at >= time.time() - days * DAY)
        row = await self._one(query)
        return int(row[0]), int(row[1])

    async def chats_of(self, tenant_id: int) -> dict[str, ChatRef]:
        if tenant_id not in self._tenant_chats:
            rows = await self._all(select(db.chats).where(db.chats.c.tenant_id == tenant_id))
            self._tenant_chats[tenant_id] = {
                row.kind: ChatRef(row.chat_id, row.tenant_id, row.kind, row.title) for row in rows
            }
        return self._tenant_chats[tenant_id]

    async def all_chats(self) -> list[ChatRef]:
        rows = await self._all(select(db.chats))
        return [ChatRef(row.chat_id, row.tenant_id, row.kind, row.title) for row in rows]

    async def chat(self, chat_id: int) -> ChatRef | None:
        if chat_id not in self._chats:
            row = await self._one(select(db.chats).where(db.chats.c.chat_id == chat_id))
            self._chats[chat_id] = ChatRef(row.chat_id, row.tenant_id, row.kind, row.title) if row else None
        return self._chats[chat_id]

    async def attach_chat(self, tenant_id: int, chat_id: int, kind: str, title: str) -> None:
        stmt = self._upsert(db.chats).values(chat_id=chat_id, tenant_id=tenant_id, kind=kind, title=title)
        stmt = stmt.on_conflict_do_update(
            index_elements=["chat_id"], set_={"tenant_id": tenant_id, "kind": kind, "title": title}
        )
        await self._run(delete(db.chats).where(db.chats.c.tenant_id == tenant_id, db.chats.c.kind == kind), stmt)
        self._chats = {k: v for k, v in self._chats.items() if v is None or v.tenant_id != tenant_id}
        self._chats[chat_id] = ChatRef(chat_id, tenant_id, kind, title)
        self._tenant_chats.clear()

    async def detach_chat(self, chat_id: int) -> None:
        await self._run(delete(db.chats).where(db.chats.c.chat_id == chat_id))
        self._chats[chat_id] = None
        self._tenant_chats.clear()

    async def _load_settings(self, tenant_id: int) -> dict[str, str]:
        if tenant_id not in self._settings:
            rows = await self._all(
                select(db.settings.c.key, db.settings.c.value).where(db.settings.c.tenant_id == tenant_id)
            )
            self._settings[tenant_id] = {**DEFAULT_SETTINGS, **dict(rows)}
        return self._settings[tenant_id]

    async def setting(self, tenant_id: int, key: str) -> str:
        return (await self._load_settings(tenant_id))[key]

    async def enabled(self, tenant_id: int, key: str) -> bool:
        return await self.setting(tenant_id, key) == "1"

    async def set_setting(self, tenant_id: int, key: str, value: str) -> None:
        stmt = self._upsert(db.settings).values(tenant_id=tenant_id, key=key, value=value)
        await self._run(stmt.on_conflict_do_update(index_elements=["tenant_id", "key"], set_={"value": value}))
        (await self._load_settings(tenant_id))[key] = value

    async def toggle(self, tenant_id: int, key: str) -> bool:
        value = not await self.enabled(tenant_id, key)
        await self.set_setting(tenant_id, key, "1" if value else "0")
        return value

    async def json_setting(self, tenant_id: int, key: str) -> list:
        return json.loads(await self.setting(tenant_id, key))

    async def set_json_setting(self, tenant_id: int, key: str, value: list) -> None:
        await self.set_setting(tenant_id, key, json.dumps(value, ensure_ascii=False))

    async def incr(self, tenant_id: int, kind: str) -> None:
        EVENTS.labels(kind).inc()
        stmt = self._upsert(db.stats).values(tenant_id=tenant_id, day=today(), kind=kind, count=1)
        await self._run(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id", "day", "kind"], set_={"count": db.stats.c.count + 1}
            )
        )

    def _period(self, table, tenant_id: int, days: int | None):
        clauses = [table.c.tenant_id == tenant_id]
        if days is not None:
            clauses.append(table.c.day >= since(days))
        return clauses

    async def period(self, tenant_id: int, days: int | None) -> dict[str, int]:
        query = select(db.stats.c.kind, func.sum(db.stats.c.count)).where(*self._period(db.stats, tenant_id, days))
        rows = await self._all(query.group_by(db.stats.c.kind))
        result = dict.fromkeys(STAT_KINDS, 0)
        result.update({kind: int(total) for kind, total in rows})
        return result

    async def day_count(self, tenant_id: int, day: str, kind: str) -> int:
        row = await self._one(
            select(db.stats.c.count).where(
                db.stats.c.tenant_id == tenant_id, db.stats.c.day == day, db.stats.c.kind == kind
            )
        )
        return row[0] if row else 0

    async def record_message(self, tenant_id: int, user_id: int, name: str) -> None:
        EVENTS.labels("grp_msg").inc()
        now = local_now()
        day = now.strftime("%Y-%m-%d")
        stat = self._upsert(db.stats).values(tenant_id=tenant_id, day=day, kind="grp_msg", count=1)
        act = self._upsert(db.activity).values(tenant_id=tenant_id, day=day, user_id=user_id, name=name, messages=1)
        hour = self._upsert(db.hours).values(tenant_id=tenant_id, day=day, hour=now.hour, count=1)
        await self._run(
            stat.on_conflict_do_update(
                index_elements=["tenant_id", "day", "kind"], set_={"count": db.stats.c.count + 1}
            ),
            act.on_conflict_do_update(
                index_elements=["tenant_id", "day", "user_id"],
                set_={"messages": db.activity.c.messages + 1, "name": name},
            ),
            hour.on_conflict_do_update(
                index_elements=["tenant_id", "day", "hour"], set_={"count": db.hours.c.count + 1}
            ),
        )

    async def active_users(self, tenant_id: int, days: int | None) -> int:
        query = select(func.count(distinct(db.activity.c.user_id))).where(*self._period(db.activity, tenant_id, days))
        return (await self._one(query))[0]

    async def top_users(self, tenant_id: int, days: int | None, limit: int = 5) -> list[tuple[str, int]]:
        return await self._top(db.activity, db.activity.c.messages, tenant_id, days, limit)

    async def record_join(self, tenant_id: int) -> None:
        now = local_now()
        stmt = self._upsert(db.join_hours).values(
            tenant_id=tenant_id, day=now.strftime("%Y-%m-%d"), hour=now.hour, count=1
        )
        await self._run(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id", "day", "hour"], set_={"count": db.join_hours.c.count + 1}
            )
        )

    async def hourly(self, table_name: str, tenant_id: int, days: int | None) -> list[int]:
        table = db.join_hours if table_name == "joins" else db.hours
        query = select(table.c.hour, func.sum(table.c.count)).where(*self._period(table, tenant_id, days))
        result = [0] * 24
        for hour, total in await self._all(query.group_by(table.c.hour)):
            result[int(hour)] = int(total)
        return result

    async def daily(self, tenant_id: int, kinds: tuple[str, ...], days: int) -> dict[str, list[int]]:
        first = local_now() - timedelta(days=days - 1)
        keys = [(first + timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range(days)]
        query = select(db.stats.c.day, db.stats.c.kind, db.stats.c.count).where(
            db.stats.c.tenant_id == tenant_id, db.stats.c.day >= keys[0], db.stats.c.kind.in_(kinds)
        )
        result = {kind: [0] * days for kind in kinds}
        index = {key: number for number, key in enumerate(keys)}
        for day, kind, count in await self._all(query):
            if day in index:
                result[kind][index[day]] += int(count)
        result["_days"] = keys
        return result

    async def daily_active(self, tenant_id: int, days: int) -> list[int]:
        first = local_now() - timedelta(days=days - 1)
        keys = [(first + timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range(days)]
        query = select(db.activity.c.day, func.count()).where(
            db.activity.c.tenant_id == tenant_id, db.activity.c.day >= keys[0]
        )
        counts = dict(await self._all(query.group_by(db.activity.c.day)))
        return [int(counts.get(key, 0)) for key in keys]

    async def weekdays(self, tenant_id: int, kind: str, days: int | None) -> list[int]:
        query = select(db.stats.c.day, db.stats.c.count).where(
            *self._period(db.stats, tenant_id, days), db.stats.c.kind == kind
        )
        result = [0] * 7
        for day, count in await self._all(query):
            result[datetime.strptime(day, "%Y-%m-%d").weekday()] += int(count)
        return result

    async def member_joined(self, tenant_id: int, kind: str, user_id: int) -> None:
        values = {"joined_at": time.time(), "left_at": None}
        stmt = self._upsert(db.member_log).values(tenant_id=tenant_id, kind=kind, user_id=user_id, **values)
        await self._run(stmt.on_conflict_do_update(index_elements=["tenant_id", "kind", "user_id"], set_=values))

    async def member_left(self, tenant_id: int, kind: str, user_id: int) -> None:
        log = db.member_log
        await self._run(
            update(log)
            .where(log.c.tenant_id == tenant_id, log.c.kind == kind, log.c.user_id == user_id, log.c.left_at.is_(None))
            .values(left_at=time.time())
        )

    async def retention(self, tenant_id: int, days: int | None) -> dict[str, int]:
        log = db.member_log
        clauses = [log.c.tenant_id == tenant_id, log.c.kind == "channel"]
        if days is not None:
            clauses.append(log.c.joined_at >= time.time() - days * DAY)
        lifetime = log.c.left_at - log.c.joined_at
        row = await self._one(
            select(
                func.count(),
                func.count(log.c.left_at),
                func.sum(case((lifetime <= DAY, 1), else_=0)),
                func.sum(case((lifetime <= 7 * DAY, 1), else_=0)),
            ).where(*clauses)
        )
        joined, left, day1, week1 = (int(value or 0) for value in row)
        return {"joined": joined, "left": left, "left_1d": day1, "left_7d": week1}

    async def activation(self, tenant_id: int, days: int | None) -> tuple[int, int]:
        log, act = db.member_log, db.activity
        clauses = [log.c.tenant_id == tenant_id, log.c.kind == "group"]
        if days is not None:
            clauses.append(log.c.joined_at >= time.time() - days * DAY)
        wrote = select(act.c.user_id).where(act.c.tenant_id == tenant_id, act.c.user_id == log.c.user_id).exists()
        row = await self._one(select(func.count(), func.sum(case((wrote, 1), else_=0))).where(*clauses))
        return int(row[0] or 0), int(row[1] or 0)

    async def add_post(self, **values) -> int:
        async with self.engine.begin() as conn:
            result = await conn.execute(insert(db.posts).values(created_at=time.time(), **values))
            return result.inserted_primary_key[0]

    async def post(self, post_id: int):
        return await self._one(select(db.posts).where(db.posts.c.id == post_id))

    async def update_post(self, post_id: int, **values) -> None:
        await self._run(update(db.posts).where(db.posts.c.id == post_id).values(**values))

    async def delete_post(self, post_id: int) -> None:
        await self._run(delete(db.posts).where(db.posts.c.id == post_id))

    async def posts_of(self, tenant_id: int, statuses: tuple[str, ...], limit: int = 20) -> list:
        posts = db.posts
        order = posts.c.send_at.asc() if statuses == ("scheduled",) else posts.c.id.desc()
        query = select(posts).where(posts.c.tenant_id == tenant_id, posts.c.status.in_(statuses))
        return await self._all(query.order_by(order).limit(limit))

    async def due_posts(self, now: float) -> list:
        posts = db.posts
        query = select(posts).where(posts.c.status == "scheduled", posts.c.send_at <= now)
        return await self._all(query.order_by(posts.c.send_at))

    async def add_referral(self, user_id: int, referrer_id: int) -> bool:
        if user_id == referrer_id or await self.referral(user_id) is not None:
            return False
        await self._run(insert(db.referrals).values(user_id=user_id, referrer_id=referrer_id, created_at=time.time()))
        return True

    async def referral(self, user_id: int):
        return await self._one(select(db.referrals).where(db.referrals.c.user_id == user_id))

    async def mark_referral_rewarded(self, user_id: int) -> None:
        await self._run(update(db.referrals).where(db.referrals.c.user_id == user_id).values(rewarded_at=time.time()))

    async def referral_totals(self) -> tuple[int, int]:
        refs = db.referrals
        row = await self._one(select(func.count(), func.count(refs.c.rewarded_at)))
        return int(row[0]), int(row[1])

    async def referral_counts(self, referrer_id: int) -> tuple[int, int]:
        refs = db.referrals
        row = await self._one(
            select(func.count(), func.count(refs.c.rewarded_at)).where(refs.c.referrer_id == referrer_id)
        )
        return int(row[0]), int(row[1])

    async def link_platform(self, tenant_id: int, platform: str, external_id: str, handle: str, url: str) -> None:
        values = {
            "external_id": external_id,
            "handle": handle,
            "url": url,
            "live": 0,
            "stream_id": None,
            "offline_checks": 0,
            "seen": "[]",
            "updated_at": time.time(),
        }
        stmt = self._upsert(db.platform_accounts).values(tenant_id=tenant_id, platform=platform, **values)
        await self._run(stmt.on_conflict_do_update(index_elements=["tenant_id", "platform"], set_=values))

    async def unlink_platform(self, tenant_id: int, platform: str) -> None:
        accounts = db.platform_accounts
        await self._run(delete(accounts).where(accounts.c.tenant_id == tenant_id, accounts.c.platform == platform))

    async def platforms_of(self, tenant_id: int) -> list:
        accounts = db.platform_accounts
        return await self._all(select(accounts).where(accounts.c.tenant_id == tenant_id).order_by(accounts.c.platform))

    async def platform_accounts(self, platform: str | None = None) -> list:
        query = select(db.platform_accounts)
        if platform:
            query = query.where(db.platform_accounts.c.platform == platform)
        return await self._all(query)

    async def update_platform(self, account_id: int, **values) -> None:
        await self._run(update(db.platform_accounts).where(db.platform_accounts.c.id == account_id).values(**values))

    async def open_session(self, tenant_id: int, **values) -> int:
        async with self.engine.begin() as conn:
            result = await conn.execute(insert(db.stream_sessions).values(tenant_id=tenant_id, **values))
            return result.inserted_primary_key[0]

    async def session(self, session_id: int):
        return await self._one(select(db.stream_sessions).where(db.stream_sessions.c.id == session_id))

    async def update_session(self, session_id: int, **values) -> None:
        await self._run(update(db.stream_sessions).where(db.stream_sessions.c.id == session_id).values(**values))

    async def latest_session(self, tenant_id: int):
        sessions = db.stream_sessions
        query = select(sessions).where(sessions.c.tenant_id == tenant_id).order_by(sessions.c.started_at.desc())
        return await self._one(query.limit(1))

    async def sessions_of(self, tenant_id: int, limit: int = 10) -> list:
        sessions = db.stream_sessions
        query = select(sessions).where(sessions.c.tenant_id == tenant_id).order_by(sessions.c.started_at.desc())
        return await self._all(query.limit(limit))

    async def joins_between(self, tenant_id: int, start: float, end: float) -> int:
        log = db.member_log
        row = await self._one(
            select(func.count()).where(
                log.c.tenant_id == tenant_id, log.c.kind == "channel", log.c.joined_at >= start, log.c.joined_at < end
            )
        )
        return int(row[0])

    async def add_schedule(self, tenant_id: int, weekday: int, at: str, title: str, source: str = "manual") -> None:
        await self._run(
            insert(db.schedule).values(tenant_id=tenant_id, weekday=weekday, time=at, title=title, source=source)
        )

    async def schedule_of(self, tenant_id: int) -> list:
        query = select(db.schedule).where(db.schedule.c.tenant_id == tenant_id)
        return await self._all(query.order_by(db.schedule.c.weekday, db.schedule.c.time))

    async def delete_schedule(self, tenant_id: int, entry_id: int | None = None, source: str | None = None) -> None:
        clauses = [db.schedule.c.tenant_id == tenant_id]
        if entry_id is not None:
            clauses.append(db.schedule.c.id == entry_id)
        if source is not None:
            clauses.append(db.schedule.c.source == source)
        await self._run(delete(db.schedule).where(*clauses))

    async def vip_member(self, tenant_id: int, user_id: int):
        vip = db.vip_members
        return await self._one(select(vip).where(vip.c.tenant_id == tenant_id, vip.c.user_id == user_id))

    async def save_vip(self, tenant_id: int, user_id: int, **values) -> None:
        stmt = self._upsert(db.vip_members).values(tenant_id=tenant_id, user_id=user_id, **values)
        await self._run(stmt.on_conflict_do_update(index_elements=["tenant_id", "user_id"], set_=values))

    async def vip_members(self, tenant_id: int | None = None, status: str | None = None) -> list:
        vip = db.vip_members
        query = select(vip)
        if tenant_id is not None:
            query = query.where(vip.c.tenant_id == tenant_id)
        if status is not None:
            query = query.where(vip.c.status == status)
        return await self._all(query)

    async def add_giveaway(self, **values) -> int:
        async with self.engine.begin() as conn:
            result = await conn.execute(insert(db.giveaways).values(created_at=time.time(), **values))
            return result.inserted_primary_key[0]

    async def giveaway(self, giveaway_id: int):
        return await self._one(select(db.giveaways).where(db.giveaways.c.id == giveaway_id))

    async def update_giveaway(self, giveaway_id: int, **values) -> None:
        await self._run(update(db.giveaways).where(db.giveaways.c.id == giveaway_id).values(**values))

    async def giveaways_of(self, tenant_id: int, statuses: tuple[str, ...], limit: int = 10) -> list:
        gw = db.giveaways
        query = select(gw).where(gw.c.tenant_id == tenant_id, gw.c.status.in_(statuses))
        return await self._all(query.order_by(gw.c.id.desc()).limit(limit))

    async def due_giveaways(self, now: float) -> list:
        gw = db.giveaways
        return await self._all(select(gw).where(gw.c.status == "active", gw.c.ends_at <= now))

    async def active_giveaways(self) -> list:
        return await self._all(select(db.giveaways).where(db.giveaways.c.status == "active"))

    async def add_entry(self, giveaway_id: int, user_id: int, name: str) -> bool:
        entries = db.giveaway_entries
        exists = await self._one(
            select(entries.c.user_id).where(entries.c.giveaway_id == giveaway_id, entries.c.user_id == user_id)
        )
        if exists:
            return False
        await self._run(
            insert(entries).values(giveaway_id=giveaway_id, user_id=user_id, name=name, created_at=time.time())
        )
        return True

    async def entries(self, giveaway_id: int) -> list:
        entries = db.giveaway_entries
        return await self._all(select(entries).where(entries.c.giveaway_id == giveaway_id))

    async def entry_count(self, giveaway_id: int) -> int:
        entries = db.giveaway_entries
        return int((await self._one(select(func.count()).where(entries.c.giveaway_id == giveaway_id)))[0])

    async def wrote_since(self, tenant_id: int, user_id: int, days: int) -> bool:
        act = db.activity
        row = await self._one(
            select(act.c.user_id)
            .where(act.c.tenant_id == tenant_id, act.c.user_id == user_id, act.c.day >= since(days))
            .limit(1)
        )
        return row is not None

    async def peak_hour(self, tenant_id: int, days: int | None) -> int | None:
        total = func.sum(db.hours.c.count).label("total")
        query = select(db.hours.c.hour, total).where(*self._period(db.hours, tenant_id, days))
        row = await self._one(query.group_by(db.hours.c.hour).order_by(total.desc()).limit(1))
        return row[0] if row else None

    async def record_violation(self, tenant_id: int, user_id: int, name: str) -> None:
        stmt = self._upsert(db.violators).values(tenant_id=tenant_id, day=today(), user_id=user_id, name=name, count=1)
        await self._run(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id", "day", "user_id"], set_={"count": db.violators.c.count + 1, "name": name}
            )
        )

    async def top_violators(self, tenant_id: int, days: int | None, limit: int = 5) -> list[tuple[str, int]]:
        return await self._top(db.violators, db.violators.c.count, tenant_id, days, limit)

    async def _top(self, table, column, tenant_id: int, days: int | None, limit: int) -> list[tuple[str, int]]:
        total = func.sum(column).label("total")
        query = select(func.max(table.c.name), total).where(*self._period(table, tenant_id, days))
        rows = await self._all(query.group_by(table.c.user_id).order_by(total.desc()).limit(limit))
        return [(name, int(count)) for name, count in rows]

    async def add_pending(
        self, channel_id: int, user_id: int, tenant_id: int, username: str | None, approve_at: float
    ) -> None:
        values = {"tenant_id": tenant_id, "username": username, "approve_at": approve_at}
        stmt = self._upsert(db.pending).values(channel_id=channel_id, user_id=user_id, **values)
        await self._run(stmt.on_conflict_do_update(index_elements=["channel_id", "user_id"], set_=values))

    async def remove_pending(self, channel_id: int, user_id: int) -> None:
        await self._run(
            delete(db.pending).where(db.pending.c.channel_id == channel_id, db.pending.c.user_id == user_id)
        )

    async def all_pending(self) -> list[tuple[int, int, int, str | None, float]]:
        rows = await self._all(
            select(
                db.pending.c.channel_id,
                db.pending.c.user_id,
                db.pending.c.tenant_id,
                db.pending.c.username,
                db.pending.c.approve_at,
            )
        )
        return [tuple(row) for row in rows]

    async def add_waiting(self, channel_id: int, user_id: int, tenant_id: int, username: str | None) -> None:
        stmt = self._upsert(db.waiting).values(
            channel_id=channel_id, user_id=user_id, tenant_id=tenant_id, username=username, requested_at=time.time()
        )
        await self._run(stmt.on_conflict_do_nothing(index_elements=["channel_id", "user_id"]))

    async def remove_waiting(self, channel_id: int, user_id: int) -> None:
        await self._run(
            delete(db.waiting).where(db.waiting.c.channel_id == channel_id, db.waiting.c.user_id == user_id)
        )

    async def waiting_count(self, tenant_id: int) -> int:
        query = select(func.count()).select_from(db.waiting).where(db.waiting.c.tenant_id == tenant_id)
        return int((await self._one(query))[0])

    async def waiting_batch(self, tenant_id: int, limit: int) -> list[tuple[int, int]]:
        rows = await self._all(
            select(db.waiting.c.channel_id, db.waiting.c.user_id)
            .where(db.waiting.c.tenant_id == tenant_id)
            .order_by(db.waiting.c.requested_at)
            .limit(limit)
        )
        return [(row.channel_id, row.user_id) for row in rows]

    async def pending_count(self, tenant_id: int) -> int:
        return (
            await self._one(select(func.count()).select_from(db.pending).where(db.pending.c.tenant_id == tenant_id))
        )[0]

    async def stopwords(self, tenant_id: int) -> list[str]:
        rows = await self._all(
            select(db.stopwords.c.word).where(db.stopwords.c.tenant_id == tenant_id).order_by(db.stopwords.c.word)
        )
        return [row[0] for row in rows]

    async def add_stopwords(self, tenant_id: int, words: list[str]) -> int:
        existing = set(await self.stopwords(tenant_id))
        fresh = [w for w in dict.fromkeys(words) if w not in existing]
        if fresh:
            await self._run(insert(db.stopwords).values([{"tenant_id": tenant_id, "word": w} for w in fresh]))
        return len(fresh)

    async def remove_stopwords(self, tenant_id: int, words: list[str]) -> int:
        return await self._run(
            delete(db.stopwords).where(db.stopwords.c.tenant_id == tenant_id, db.stopwords.c.word.in_(words))
        )

    async def add_strike(self, tenant_id: int, user_id: int, window: float) -> int:
        now = time.time()
        await self._run(
            delete(db.strikes).where(db.strikes.c.at < now - window),
            insert(db.strikes).values(tenant_id=tenant_id, user_id=user_id, at=now),
        )
        query = (
            select(func.count())
            .select_from(db.strikes)
            .where(db.strikes.c.tenant_id == tenant_id, db.strikes.c.user_id == user_id)
        )
        return (await self._one(query))[0]

    async def add_captcha(self, chat_id: int, user_id: int, tenant_id: int, message_id, deadline: float) -> None:
        values = {"tenant_id": tenant_id, "message_id": message_id, "deadline": deadline}
        stmt = self._upsert(db.captcha).values(chat_id=chat_id, user_id=user_id, **values)
        await self._run(stmt.on_conflict_do_update(index_elements=["chat_id", "user_id"], set_=values))

    async def pop_captcha(self, chat_id: int, user_id: int):
        row = await self._one(
            select(db.captcha).where(db.captcha.c.chat_id == chat_id, db.captcha.c.user_id == user_id)
        )
        if row is not None:
            await self._run(delete(db.captcha).where(db.captcha.c.chat_id == chat_id, db.captcha.c.user_id == user_id))
        return row

    async def all_captchas(self) -> list:
        return await self._all(select(db.captcha))

    async def period_between(self, tenant_id: int, first_day: str, last_day: str) -> dict[str, int]:
        query = select(db.stats.c.kind, func.sum(db.stats.c.count)).where(
            db.stats.c.tenant_id == tenant_id, db.stats.c.day >= first_day, db.stats.c.day <= last_day
        )
        rows = await self._all(query.group_by(db.stats.c.kind))
        result = dict.fromkeys(STAT_KINDS, 0)
        result.update({kind: int(total) for kind, total in rows})
        return result

    async def active_between(self, tenant_id: int, first_day: str, last_day: str) -> int:
        query = select(func.count(distinct(db.activity.c.user_id))).where(
            db.activity.c.tenant_id == tenant_id, db.activity.c.day >= first_day, db.activity.c.day <= last_day
        )
        return (await self._one(query))[0]

    async def add_cleanup(self, chat_id: int, message_id: int, delete_at: float) -> None:
        stmt = self._upsert(db.cleanup).values(chat_id=chat_id, message_id=message_id, delete_at=delete_at)
        await self._run(
            stmt.on_conflict_do_update(index_elements=["chat_id", "message_id"], set_={"delete_at": delete_at})
        )

    async def remove_cleanup(self, chat_id: int, message_id: int) -> None:
        await self._run(
            delete(db.cleanup).where(db.cleanup.c.chat_id == chat_id, db.cleanup.c.message_id == message_id)
        )

    async def all_cleanups(self) -> list[tuple[int, int, float]]:
        return [
            tuple(row)
            for row in await self._all(select(db.cleanup.c.chat_id, db.cleanup.c.message_id, db.cleanup.c.delete_at))
        ]

    async def _insert(self, table, **values) -> int:
        async with self.engine.begin() as conn:
            result = await conn.execute(insert(table).values(**values))
            return result.inserted_primary_key[0]

    async def add_invite_link(self, **values) -> int:
        return await self._insert(db.invite_links, created_at=time.time(), **values)

    async def invite_link(self, link_id: int):
        return await self._one(select(db.invite_links).where(db.invite_links.c.id == link_id))

    async def link_by_url(self, url: str):
        return await self._one(select(db.invite_links).where(db.invite_links.c.link == url))

    async def update_invite_link(self, link_id: int, **values) -> None:
        await self._run(update(db.invite_links).where(db.invite_links.c.id == link_id).values(**values))

    async def invite_links(self, tenant_id: int, kind: str, include_revoked: bool = False) -> list:
        links = db.invite_links
        query = select(links).where(links.c.tenant_id == tenant_id, links.c.kind == kind)
        if not include_revoked:
            query = query.where(links.c.revoked == 0)
        return await self._all(query.order_by(links.c.id.desc()))

    async def link_requested(self, link_id: int, tenant_id: int, user_id: int) -> None:
        stmt = self._upsert(db.link_members).values(
            link_id=link_id, user_id=user_id, tenant_id=tenant_id, requested_at=time.time()
        )
        await self._run(stmt.on_conflict_do_update(index_elements=["link_id", "user_id"], set_={"left_at": None}))

    async def link_joined(self, tenant_id: int, user_id: int, link_id: int | None) -> int | None:
        members = db.link_members
        now = time.time()
        if link_id is not None:
            stmt = self._upsert(members).values(link_id=link_id, user_id=user_id, tenant_id=tenant_id, joined_at=now)
            await self._run(
                stmt.on_conflict_do_update(
                    index_elements=["link_id", "user_id"], set_={"joined_at": now, "left_at": None}
                )
            )
            return link_id
        row = await self._one(
            select(members.c.link_id)
            .where(members.c.tenant_id == tenant_id, members.c.user_id == user_id, members.c.joined_at.is_(None))
            .order_by(members.c.requested_at.desc())
            .limit(1)
        )
        if row is None:
            return None
        await self._run(
            update(members)
            .where(members.c.link_id == row.link_id, members.c.user_id == user_id)
            .values(joined_at=now, left_at=None)
        )
        return row.link_id

    async def link_left(self, tenant_id: int, user_id: int) -> None:
        members = db.link_members
        await self._run(
            update(members)
            .where(
                members.c.tenant_id == tenant_id,
                members.c.user_id == user_id,
                members.c.joined_at.is_not(None),
                members.c.left_at.is_(None),
            )
            .values(left_at=time.time())
        )

    async def link_stats(self, link_id: int, days: int | None = None) -> dict[str, int]:
        members = db.link_members
        start = time.time() - days * DAY if days else 0
        row = await self._one(
            select(
                func.count(members.c.requested_at),
                func.count(members.c.joined_at),
                func.count(members.c.left_at),
                func.sum(case((members.c.joined_at >= start, 1), else_=0)),
                func.sum(case((members.c.joined_at.is_not(None) & members.c.left_at.is_(None), 1), else_=0)),
            ).where(members.c.link_id == link_id)
        )
        requested, joined, left, recent, active = (int(value or 0) for value in row)
        return {"requested": requested, "joined": joined, "left": left, "recent": recent, "active": active}

    async def user_link(self, tenant_id: int, user_id: int) -> int | None:
        members = db.link_members
        row = await self._one(
            select(members.c.link_id)
            .where(members.c.tenant_id == tenant_id, members.c.user_id == user_id)
            .order_by(members.c.requested_at.desc())
            .limit(1)
        )
        return row.link_id if row else None

    async def subscribe(self, tenant_id: int, user_id: int, name: str, link_id: int | None) -> bool:
        aud = db.audience
        row = await self._one(select(aud.c.status).where(aud.c.tenant_id == tenant_id, aud.c.user_id == user_id))
        if row is not None:
            if row.status != "active":
                await self._run(
                    update(aud).where(aud.c.tenant_id == tenant_id, aud.c.user_id == user_id).values(status="active")
                )
            return False
        await self._run(
            insert(aud).values(
                tenant_id=tenant_id, user_id=user_id, name=name, link_id=link_id, subscribed_at=time.time()
            )
        )
        return True

    async def subscriber(self, tenant_id: int, user_id: int):
        aud = db.audience
        return await self._one(select(aud).where(aud.c.tenant_id == tenant_id, aud.c.user_id == user_id))

    async def set_subscriber(self, tenant_id: int, user_id: int, **values) -> None:
        aud = db.audience
        await self._run(update(aud).where(aud.c.tenant_id == tenant_id, aud.c.user_id == user_id).values(**values))

    async def unsubscribe_everywhere(self, user_id: int) -> int:
        aud = db.audience
        return await self._run(
            update(aud).where(aud.c.user_id == user_id, aud.c.status == "active").values(status="stopped")
        )

    def _audience_filter(self, tenant_id: int, segment: str):
        aud = db.audience
        conditions = [aud.c.tenant_id == tenant_id, aud.c.status == "active"]
        if segment.isdigit():
            conditions.append(aud.c.subscribed_at >= time.time() - int(segment) * DAY)
        elif segment.startswith("l") and segment[1:].isdigit():
            conditions.append(aud.c.link_id == int(segment[1:]))
        return conditions

    async def audience_count(self, tenant_id: int, segment: str = "all") -> int:
        return int((await self._one(select(func.count()).where(*self._audience_filter(tenant_id, segment))))[0])

    async def audience_totals(self, tenant_id: int) -> dict[str, int]:
        aud = db.audience
        rows = await self._all(
            select(aud.c.status, func.count()).where(aud.c.tenant_id == tenant_id).group_by(aud.c.status)
        )
        totals = {"active": 0, "stopped": 0, "blocked": 0}
        totals.update({status: int(count) for status, count in rows})
        return totals

    async def audience_batch(self, tenant_id: int, segment: str, after: int, limit: int) -> list[int]:
        aud = db.audience
        rows = await self._all(
            select(aud.c.user_id)
            .where(*self._audience_filter(tenant_id, segment), aud.c.user_id > after)
            .order_by(aud.c.user_id)
            .limit(limit)
        )
        return [row.user_id for row in rows]

    async def add_step(self, **values) -> int:
        return await self._insert(db.funnel_steps, created_at=time.time(), **values)

    async def step(self, step_id: int):
        return await self._one(select(db.funnel_steps).where(db.funnel_steps.c.id == step_id))

    async def update_step(self, step_id: int, **values) -> None:
        await self._run(update(db.funnel_steps).where(db.funnel_steps.c.id == step_id).values(**values))

    async def delete_step(self, step_id: int) -> None:
        await self._run(delete(db.funnel_steps).where(db.funnel_steps.c.id == step_id))

    async def steps_of(self, tenant_id: int) -> list:
        steps = db.funnel_steps
        return await self._all(select(steps).where(steps.c.tenant_id == tenant_id).order_by(steps.c.delay, steps.c.id))

    async def funnel_tenants(self) -> list[int]:
        return [row[0] for row in await self._all(select(distinct(db.funnel_steps.c.tenant_id)))]

    async def due_for_step(self, step, now: float, limit: int) -> list[int]:
        aud = db.audience
        rows = await self._all(
            select(aud.c.user_id)
            .where(
                aud.c.tenant_id == step.tenant_id,
                aud.c.status == "active",
                aud.c.last_delay < step.delay,
                aud.c.subscribed_at <= now - step.delay,
                aud.c.subscribed_at >= step.created_at - step.delay,
            )
            .limit(limit)
        )
        return [row.user_id for row in rows]

    async def add_broadcast(self, **values) -> int:
        return await self._insert(db.broadcasts, created_at=time.time(), **values)

    async def broadcast(self, broadcast_id: int):
        return await self._one(select(db.broadcasts).where(db.broadcasts.c.id == broadcast_id))

    async def update_broadcast(self, broadcast_id: int, **values) -> None:
        await self._run(update(db.broadcasts).where(db.broadcasts.c.id == broadcast_id).values(**values))

    async def delete_broadcast(self, broadcast_id: int) -> None:
        await self._run(delete(db.broadcasts).where(db.broadcasts.c.id == broadcast_id))

    async def broadcasts_of(self, tenant_id: int, limit: int = 10) -> list:
        bc = db.broadcasts
        return await self._all(select(bc).where(bc.c.tenant_id == tenant_id).order_by(bc.c.id.desc()).limit(limit))

    async def runnable_broadcasts(self, now: float) -> list:
        bc = db.broadcasts
        return await self._all(
            select(bc)
            .where((bc.c.status == "sending") | ((bc.c.status == "scheduled") & (bc.c.send_at <= now)))
            .order_by(bc.c.id)
        )

    async def add_suggestion(self, **values) -> int:
        return await self._insert(db.suggestions, created_at=time.time(), **values)

    async def suggestion(self, suggestion_id: int):
        return await self._one(select(db.suggestions).where(db.suggestions.c.id == suggestion_id))

    async def update_suggestion(self, suggestion_id: int, **values) -> None:
        await self._run(update(db.suggestions).where(db.suggestions.c.id == suggestion_id).values(**values))

    async def suggestion_counts(self, tenant_id: int, days: int = 30) -> dict[str, int]:
        sg = db.suggestions
        rows = await self._all(
            select(sg.c.status, func.count())
            .where(sg.c.tenant_id == tenant_id, sg.c.created_at >= time.time() - days * DAY)
            .group_by(sg.c.status)
        )
        counts = {"pending": 0, "published": 0, "rejected": 0}
        counts.update({status: int(count) for status, count in rows})
        return counts

    async def suggestions_today(self, tenant_id: int, user_id: int) -> int:
        sg = db.suggestions
        return int(
            (
                await self._one(
                    select(func.count()).where(
                        sg.c.tenant_id == tenant_id, sg.c.user_id == user_id, sg.c.created_at >= time.time() - DAY
                    )
                )
            )[0]
        )

    async def ban_suggester(self, tenant_id: int, user_id: int) -> None:
        stmt = self._upsert(db.suggest_bans).values(tenant_id=tenant_id, user_id=user_id)
        await self._run(stmt.on_conflict_do_nothing(index_elements=["tenant_id", "user_id"]))

    async def suggester_banned(self, tenant_id: int, user_id: int) -> bool:
        bans = db.suggest_bans
        row = await self._one(select(bans.c.user_id).where(bans.c.tenant_id == tenant_id, bans.c.user_id == user_id))
        return row is not None

    async def clear_suggest_bans(self, tenant_id: int) -> int:
        return await self._run(delete(db.suggest_bans).where(db.suggest_bans.c.tenant_id == tenant_id))

    async def add_feed(self, **values) -> int:
        return await self._insert(db.feeds, created_at=time.time(), **values)

    async def feed(self, feed_id: int):
        return await self._one(select(db.feeds).where(db.feeds.c.id == feed_id))

    async def update_feed(self, feed_id: int, **values) -> None:
        await self._run(update(db.feeds).where(db.feeds.c.id == feed_id).values(**values))

    async def delete_feed(self, feed_id: int) -> None:
        await self._run(delete(db.feeds).where(db.feeds.c.id == feed_id))

    async def feeds_of(self, tenant_id: int) -> list:
        return await self._all(select(db.feeds).where(db.feeds.c.tenant_id == tenant_id).order_by(db.feeds.c.id))

    async def all_feeds(self) -> list:
        return await self._all(select(db.feeds).order_by(db.feeds.c.checked_at))

    async def add_member(self, tenant_id: int, user_id: int, role: str, name: str) -> None:
        stmt = self._upsert(db.team).values(
            tenant_id=tenant_id, user_id=user_id, role=role, name=name, added_at=time.time()
        )
        await self._run(stmt.on_conflict_do_update(index_elements=["tenant_id", "user_id"], set_={"role": role}))

    async def remove_member(self, tenant_id: int, user_id: int) -> None:
        await self._run(delete(db.team).where(db.team.c.tenant_id == tenant_id, db.team.c.user_id == user_id))

    async def team_of(self, tenant_id: int) -> list:
        return await self._all(select(db.team).where(db.team.c.tenant_id == tenant_id).order_by(db.team.c.added_at))

    async def team_role(self, tenant_id: int, user_id: int) -> str | None:
        row = await self._one(
            select(db.team.c.role).where(db.team.c.tenant_id == tenant_id, db.team.c.user_id == user_id)
        )
        return row.role if row else None

    async def team_tenants(self, user_id: int) -> list[int]:
        return [row[0] for row in await self._all(select(db.team.c.tenant_id).where(db.team.c.user_id == user_id))]
