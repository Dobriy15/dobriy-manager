import asyncio
import contextlib
import html
import ipaddress
import json
import logging
import re
import socket
import time
from urllib.parse import urljoin, urlsplit

import feedparser
import httpx
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import (
    FEED_BYTES_MAX,
    FEED_CHECK_SECONDS,
    FEED_FAILURES_MAX,
    FEED_ITEMS_PER_CHECK,
    FEED_SEEN_MAX,
    FEEDS_MAX,
)
from dobriy.i18n import t
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button, fmt

logger = logging.getLogger("dobriy")

TAGS = re.compile(r"<[^>]+>")
SPACES = re.compile(r"\s+")
SUMMARY_MAX = 500
REDIRECTS_MAX = 3
USER_AGENT = "DobriyManager/1.0 (+https://t.me/DobriyManagerBot)"


class FeedError(Exception):
    pass


def plain(text: str, limit: int) -> str:
    value = SPACES.sub(" ", html.unescape(TAGS.sub(" ", text or ""))).strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def entry_id(entry) -> str:
    return str(entry.get("id") or entry.get("link") or entry.get("title") or "")[:300]


async def public_host(host: str, port: int) -> bool:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            return False
    return bool(infos)


class Fetcher:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, resolver=public_host):
        self.http = httpx.AsyncClient(
            timeout=15, transport=transport, follow_redirects=False, headers={"User-Agent": USER_AGENT}
        )
        self.resolver = resolver

    async def close(self) -> None:
        await self.http.aclose()

    async def fetch(self, url: str) -> bytes:
        for _ in range(REDIRECTS_MAX + 1):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise FeedError("bad url")
            if not await self.resolver(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)):
                raise FeedError("host is not public")
            async with self.http.stream("GET", url) as response:
                if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
                    url = urljoin(url, response.headers["location"])
                    continue
                if response.status_code != 200:
                    raise FeedError(f"status {response.status_code}")
                data = b""
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > FEED_BYTES_MAX:
                        raise FeedError("too large")
                return data
        raise FeedError("too many redirects")

    async def load(self, url: str):
        try:
            data = await self.fetch(url)
        except httpx.HTTPError as e:
            raise FeedError(str(e) or type(e).__name__) from e
        parsed = await asyncio.to_thread(feedparser.parse, data)
        if not parsed.entries and not parsed.feed.get("title"):
            raise FeedError("not a feed")
        return parsed


class Feeds:
    LEVEL = 2
    ACTIONS = ("rsnew", "rsdel")
    SCREENS = ("rs",)
    FIELDS = ("feed_url",)

    def __init__(self, repo: Repo, tenants: Tenants, fetcher: Fetcher | None = None):
        self.repo = repo
        self.tenants = tenants
        self.fetcher = fetcher or Fetcher()

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        pending = context.user_data.get("await")
        if not pending or pending.get("field") not in self.FIELDS:
            return False
        user_id = update.effective_user.id
        tenant_id = pending["tenant"]
        if not await self.tenants.can_manage(user_id, tenant_id):
            context.user_data.pop("await", None)
            return True
        lang = await self.tenants.lang_of(user_id)
        url = (update.message.text or "").strip()
        if not url.startswith(("http://", "https://")) or len(url) > 500:
            await update.message.reply_text(t(lang, "rs_bad"))
            return True
        if len(await self.repo.feeds_of(tenant_id)) >= FEEDS_MAX:
            await update.message.reply_text(t(lang, "rs_full", max=FEEDS_MAX))
            return True
        try:
            parsed = await self.fetcher.load(url)
        except FeedError as e:
            logger.info(f"Feed {url} rejected for tenant {tenant_id}: {e}")
            await update.message.reply_text(t(lang, "rs_failed"))
            return True
        seen = [entry_id(entry) for entry in parsed.entries][:FEED_SEEN_MAX]
        title = plain(parsed.feed.get("title", "") or urlsplit(url).hostname or url, 80)
        await self.repo.add_feed(
            tenant_id=tenant_id, url=url, title=title, seen=json.dumps(seen), checked_at=time.time()
        )
        context.user_data.pop("await", None)
        body, keyboard = await self.render(context.bot, tenant_id, lang, "rs")
        await update.message.reply_text(
            f"{t(lang, 'rs_added', title=html.escape(title))}\n\n{body}",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )
        return True

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        if name == "rsnew":
            if len(await self.repo.feeds_of(tenant_id)) >= FEEDS_MAX:
                return t(lang, "rs_full", max=FEEDS_MAX), "rs"
            context.user_data["await"] = {"tenant": tenant_id, "field": "feed_url"}
            return "", "ask:feed_url"
        if name == "rsdel" and arg.isdigit():
            feed = await self.repo.feed(int(arg))
            if feed and feed.tenant_id == tenant_id:
                await self.repo.delete_feed(feed.id)
                return t(lang, "rs_deleted"), "rs"
        return "", "rs"

    async def check(self, bot: Bot, feed) -> int:
        channel = (await self.repo.chats_of(feed.tenant_id)).get("channel")
        if channel is None or not await self.repo.running(feed.tenant_id):
            return 0
        if not (await self.repo.access(feed.tenant_id)).active:
            return 0
        try:
            parsed = await self.fetcher.load(feed.url)
        except FeedError as e:
            failures = feed.failures + 1
            await self.repo.update_feed(feed.id, failures=failures, checked_at=time.time())
            logger.info(f"Feed {feed.id} failed ({failures}): {e}")
            if failures == FEED_FAILURES_MAX:
                await self._warn(bot, feed)
            return 0
        seen = json.loads(feed.seen)
        known = set(seen)
        fresh = [entry for entry in parsed.entries if entry_id(entry) not in known]
        posted = 0
        for entry in reversed(fresh[:FEED_ITEMS_PER_CHECK]):
            if await self._post(bot, feed, channel.chat_id, entry):
                posted += 1
        seen = ([entry_id(entry) for entry in fresh] + seen)[:FEED_SEEN_MAX]
        await self.repo.update_feed(
            feed.id, seen=json.dumps(seen), failures=0, checked_at=time.time(), posted=feed.posted + posted
        )
        return posted

    async def _post(self, bot: Bot, feed, chat_id: int, entry) -> bool:
        lang = await self.repo.setting(feed.tenant_id, "lang")
        title = plain(entry.get("title", ""), 200)
        summary = plain(entry.get("summary", ""), SUMMARY_MAX)
        if summary == title:
            summary = ""
        text = "\n\n".join(
            part for part in (f"<b>{html.escape(title)}</b>" if title else "", html.escape(summary)) if part
        )
        link = entry.get("link", "")
        keyboard = None
        if link.startswith(("http://", "https://")):
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "btn_rs_read"), url=link)]])
        if not text:
            return False
        try:
            await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except TelegramError as e:
            logger.warning(f"Feed {feed.id} post failed: {e}")
            return False
        await self.repo.incr(feed.tenant_id, "rss_post")
        return True

    async def _warn(self, bot: Bot, feed) -> None:
        owner = await self.repo.owner_of(feed.tenant_id)
        lang = await self.tenants.lang_of(owner)
        with contextlib.suppress(TelegramError):
            await bot.send_message(
                owner, t(lang, "rs_broken", title=html.escape(feed.title)), parse_mode=ParseMode.HTML
            )

    async def loop(self, bot: Bot) -> None:
        while True:
            for feed in await self.repo.all_feeds():
                if time.time() - feed.checked_at < FEED_CHECK_SECONDS:
                    continue
                try:
                    await self.check(bot, feed)
                except Exception:
                    logger.exception(f"Feed {feed.id} check crashed")
            await asyncio.sleep(60)

    async def close(self) -> None:
        await self.fetcher.close()

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        p = f"t{tenant_id}:"
        feeds = await self.repo.feeds_of(tenant_id)
        lines = [f"<b>{t(lang, 'rs_title')}</b>", "", t(lang, "rs_intro"), ""]
        rows = []
        for feed in feeds:
            state = t(lang, "rs_state_broken") if feed.failures >= FEED_FAILURES_MAX else ""
            lines.append(t(lang, "rs_line", title=html.escape(feed.title), n=fmt(feed.posted)) + state)
            rows.append([button(t(lang, "btn_rs_delete", title=feed.title[:30]), f"{p}rsdel:{feed.id}")])
        if not feeds:
            lines.append(t(lang, "rs_none"))
        if len(feeds) < FEEDS_MAX:
            rows.append([button(t(lang, "btn_rs_new"), p + "rsnew")])
        rows.append([button(t(lang, "btn_back"), p + "po")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)
