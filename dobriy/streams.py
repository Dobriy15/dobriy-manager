import asyncio
import contextlib
import json
import logging
import time
from datetime import datetime, timedelta
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from dobriy.config import (
    DIGEST_HOUR,
    DIGEST_WEEKDAY,
    LIVE_CHECK_SECONDS,
    OFFLINE_CONFIRMATIONS,
    SCHEDULE_POST_HOUR,
    SCHEDULE_REMIND_MINUTES,
    SESSION_RESUME_SECONDS,
    STREAM_LINKS_MAX,
    TIMEZONE,
    local_now,
)
from dobriy.digest import week_key
from dobriy.i18n import t
from dobriy.platforms import Clients, Live, PlatformError, parse_kick, parse_twitch, parse_youtube
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button, fmt, parse_button

logger = logging.getLogger("dobriy")

PLATFORMS = ("twitch", "youtube", "kick")
NAMES = {"twitch": "Twitch", "youtube": "YouTube", "kick": "Kick"}
WEEKDAY_KEYS = ("wd_mon", "wd_tue", "wd_wed", "wd_thu", "wd_fri", "wd_sat", "wd_sun")
SHORT_DAYS = {
    "пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6,
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
    "нд": 6, "lun": 0, "mar": 1, "mie": 2, "mié": 2, "jue": 3, "vie": 4, "sab": 5, "sáb": 5, "dom": 6,
    "mo": 0, "di": 1, "mi": 2, "do": 3, "fr": 4, "sa": 5, "so": 6,
    "mer": 2, "jeu": 3, "ven": 4, "sam": 5, "dim": 6, "gio": 3,
}  # fmt: skip
STREAM_FIELDS = ("pf_twitch", "pf_youtube", "pf_kick", "pf_link", "live_text", "sc_add")
YOUTUBE_EVERY = 3
YOUTUBE_RECENT = 3


def channel_url(platform: str, handle: str, external_id: str) -> str:
    if platform == "twitch":
        return f"https://twitch.tv/{handle}"
    if platform == "kick":
        return f"https://kick.com/{handle}"
    return f"https://www.youtube.com/channel/{external_id}"


def duration(lang: str, seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    return t(lang, "dur", h=minutes // 60, m=minutes % 60)


def parse_schedule(text: str) -> tuple[int, str, str] | None:
    parts = text.strip().split(maxsplit=2)
    if len(parts) < 2:
        return None
    day = SHORT_DAYS.get(parts[0].lower().strip(".,")[:3]) if parts[0].lower()[:3] in SHORT_DAYS else None
    if day is None:
        day = SHORT_DAYS.get(parts[0].lower().strip(".,")[:2])
    hour, sep, minute = parts[1].replace(".", ":").partition(":")
    if day is None or not sep or not hour.isdigit() or not minute.isdigit():
        return None
    if int(hour) > 23 or int(minute) > 59:
        return None
    return day, f"{int(hour):02d}:{int(minute):02d}", parts[2].strip() if len(parts) > 2 else ""


class StreamWatcher:
    def __init__(self, repo: Repo, tenants: Tenants, clients: Clients):
        self.repo = repo
        self.tenants = tenants
        self.clients = clients
        self.rounds = 0

    async def check_live(self, bot: Bot, include_youtube: bool = True) -> None:
        accounts = await self.repo.platform_accounts()
        by_platform = {name: [a for a in accounts if a.platform == name] for name in PLATFORMS}
        states: dict[int, Live | None] = {}
        if by_platform["twitch"] and self.clients.twitch.enabled:
            try:
                live = await self.clients.twitch.streams([a.external_id for a in by_platform["twitch"]])
                for account in by_platform["twitch"]:
                    states[account.id] = live.get(account.external_id, Live(False))
            except (PlatformError, OSError) as e:
                logger.warning(f"Twitch live check failed: {e}")
        if by_platform["kick"] and self.clients.kick.enabled:
            try:
                live = await self.clients.kick.live([a.handle for a in by_platform["kick"]])
                for account in by_platform["kick"]:
                    states[account.id] = live.get(account.handle.lower())
            except (PlatformError, OSError) as e:
                logger.warning(f"Kick live check failed: {e}")
        if include_youtube and by_platform["youtube"] and self.clients.youtube.enabled:
            states.update(await self._youtube(bot, by_platform["youtube"]))
        for account in accounts:
            if account.id in states and states[account.id] is not None:
                await self._apply(bot, account, states[account.id])

    async def _youtube(self, bot: Bot, accounts: list) -> dict[int, Live]:
        recent: dict[int, list[str]] = {}
        for account in accounts:
            try:
                recent[account.id] = [video_id for video_id, _ in await self.clients.youtube.feed(account.external_id)]
            except (PlatformError, OSError, ValueError) as e:
                logger.warning(f"YouTube feed failed for {account.external_id}: {e}")
        ids = sorted({video_id for items in recent.values() for video_id in items[:YOUTUBE_RECENT]})
        if not ids:
            return {}
        try:
            videos = await self.clients.youtube.videos(ids)
        except (PlatformError, OSError) as e:
            logger.warning(f"YouTube videos failed: {e}")
            return {}
        states = {}
        for account in accounts:
            if account.id not in recent:
                continue
            seen = set(json.loads(account.seen or "[]"))
            live = Live(False)
            for video_id in recent[account.id][:YOUTUBE_RECENT]:
                video = videos.get(video_id)
                if video and video.state == "live":
                    live = Live(
                        True,
                        stream_id=video.video_id,
                        title=video.title,
                        viewers=video.viewers,
                        started_at=video.extra.get("started") or time.time(),
                        thumbnail=video.thumbnail,
                    )
                    break
            fresh = [video_id for video_id in recent[account.id] if video_id not in seen]
            if seen:
                for video_id in fresh[:YOUTUBE_RECENT]:
                    video = videos.get(video_id)
                    if video and video.state == "none" and not video.extra.get("was_live"):
                        await self._new_video(bot, account, video)
            ready = [video_id for video_id in fresh if videos.get(video_id) is None or videos[video_id].state == "none"]
            if fresh or not seen:
                keep = list(dict.fromkeys(list(seen) + (ready if seen else recent[account.id])))[-60:]
                await self.repo.update_platform(account.id, seen=json.dumps(keep))
            states[account.id] = live
        return states

    async def _new_video(self, bot: Bot, account, video) -> None:
        tenant_id = account.tenant_id
        channel = (await self.repo.chats_of(tenant_id)).get("channel")
        if channel is None or not await self.repo.running(tenant_id):
            return
        if not await self.repo.enabled(tenant_id, "yt_videos"):
            return
        lang = await self.repo.setting(tenant_id, "lang")
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "btn_watch_video"), url=video.url)]])
        caption = t(lang, "yt_new_video", title=escape(video.title))
        try:
            if video.thumbnail:
                await bot.send_photo(
                    channel.chat_id, video.thumbnail, caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard
                )
            else:
                await bot.send_message(channel.chat_id, caption, parse_mode=ParseMode.HTML, reply_markup=keyboard)
            await self.repo.incr(tenant_id, "post_sent")
            logger.info(f"YOUTUBE VIDEO | tenant={tenant_id} | video={video.video_id}")
        except TelegramError as e:
            logger.warning(f"YouTube video post failed for tenant {tenant_id}: {e}")

    async def _apply(self, bot: Bot, account, state: Live) -> None:
        if state.live:
            values = {
                "live": 1,
                "offline_checks": 0,
                "title": state.title,
                "game": state.game,
                "viewers": state.viewers,
                "updated_at": time.time(),
            }
            if not account.live:
                values.update(stream_id=state.stream_id, started_at=state.started_at or time.time())
                await self.repo.update_platform(account.id, **values)
                await self._went_live(bot, account, state)
            else:
                await self.repo.update_platform(account.id, **values)
                session = await self.repo.latest_session(account.tenant_id)
                if session and session.ended_at is None and state.viewers > session.peak_viewers:
                    await self.repo.update_session(session.id, peak_viewers=state.viewers)
            return
        if not account.live:
            return
        checks = account.offline_checks + 1
        if checks < OFFLINE_CONFIRMATIONS:
            await self.repo.update_platform(account.id, offline_checks=checks)
            return
        await self.repo.update_platform(account.id, live=0, offline_checks=0, viewers=0, updated_at=time.time())
        await self._went_offline(bot, account)

    async def _live_accounts(self, tenant_id: int) -> list:
        return [a for a in await self.repo.platforms_of(tenant_id) if a.live]

    def _watch_url(self, account) -> str:
        if account.platform == "youtube" and account.stream_id:
            return f"https://www.youtube.com/watch?v={account.stream_id}"
        return account.url

    async def _keyboard(self, tenant_id: int, lang: str, vod_url: str | None = None) -> InlineKeyboardMarkup | None:
        buttons = []
        if vod_url:
            buttons.append(InlineKeyboardButton(t(lang, "btn_watch_vod"), url=vod_url))
        else:
            for account in await self._live_accounts(tenant_id):
                buttons.append(
                    InlineKeyboardButton(
                        t(lang, "btn_watch_on", platform=NAMES[account.platform]), url=self._watch_url(account)
                    )
                )
        for link in await self.repo.json_setting(tenant_id, "stream_links"):
            buttons.append(InlineKeyboardButton(link["text"], url=link["url"]))
        rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
        return InlineKeyboardMarkup(rows) if rows else None

    async def _live_text(self, tenant_id: int, lang: str, title: str, game: str, platforms: str) -> str:
        custom = await self.repo.setting(tenant_id, "live_text")
        names = ", ".join(NAMES[name] for name in platforms.split(",") if name in NAMES)
        if custom:
            body = escape(custom).replace("{title}", escape(title)).replace("{game}", escape(game))
            return body.replace("{platforms}", names)
        lines = [t(lang, "live_now", platforms=names), "", f"<b>{escape(title)}</b>" if title else ""]
        if game:
            lines.append(t(lang, "live_game", game=escape(game)))
        return "\n".join(line for line in lines if line is not None).strip()

    async def _went_live(self, bot: Bot, account, state: Live) -> None:
        tenant_id = account.tenant_id
        now = time.time()
        logger.info(f"LIVE | tenant={tenant_id} | {account.platform} {account.handle} | {state.title}")
        session = await self.repo.latest_session(tenant_id)
        if session and (session.ended_at is None or now - session.ended_at < SESSION_RESUME_SECONDS):
            platforms = ",".join(dict.fromkeys([p for p in session.platforms.split(",") if p] + [account.platform]))
            await self.repo.update_session(session.id, platforms=platforms, ended_at=None)
            await self._refresh_markup(bot, tenant_id, await self.repo.session(session.id))
            return
        session_id = await self.repo.open_session(
            tenant_id, started_at=now, platforms=account.platform, title=state.title, game=state.game,
            peak_viewers=state.viewers,
        )  # fmt: skip
        if not (await self.repo.running(tenant_id) and await self.repo.enabled(tenant_id, "auto_announce")):
            return
        chats = await self.repo.chats_of(tenant_id)
        lang = await self.repo.setting(tenant_id, "lang")
        text = await self._live_text(tenant_id, lang, state.title, state.game, account.platform)
        keyboard = await self._keyboard(tenant_id, lang)
        ids, photo = {}, bool(state.thumbnail)
        for kind in ("channel", "group"):
            ref = chats.get(kind)
            if ref is None:
                continue
            try:
                if photo:
                    sent = await bot.send_photo(
                        ref.chat_id, state.thumbnail, caption=text, parse_mode=ParseMode.HTML, reply_markup=keyboard
                    )
                else:
                    sent = await bot.send_message(ref.chat_id, text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
                ids[kind] = sent.message_id
                if kind == "group":
                    with contextlib.suppress(TelegramError):
                        await bot.pin_chat_message(ref.chat_id, sent.message_id, disable_notification=True)
            except TelegramError as e:
                logger.warning(f"Live announcement failed in {kind} of tenant {tenant_id}: {e}")
        if ids:
            await self.repo.incr(tenant_id, "post_sent")
        await self.repo.update_session(
            session_id, channel_message_id=ids.get("channel"), group_message_id=ids.get("group"), photo=int(photo)
        )

    async def _refresh_markup(self, bot: Bot, tenant_id: int, session, vod_url: str | None = None) -> None:
        chats = await self.repo.chats_of(tenant_id)
        lang = await self.repo.setting(tenant_id, "lang")
        keyboard = await self._keyboard(tenant_id, lang, vod_url)
        for kind, message_id in (("channel", session.channel_message_id), ("group", session.group_message_id)):
            ref = chats.get(kind)
            if ref is None or not message_id:
                continue
            with contextlib.suppress(BadRequest, TelegramError):
                await bot.edit_message_reply_markup(ref.chat_id, message_id, reply_markup=keyboard)

    async def _went_offline(self, bot: Bot, account) -> None:
        tenant_id = account.tenant_id
        logger.info(f"OFFLINE | tenant={tenant_id} | {account.platform} {account.handle}")
        if await self._live_accounts(tenant_id):
            session = await self.repo.latest_session(tenant_id)
            if session:
                await self._refresh_markup(bot, tenant_id, session)
            return
        session = await self.repo.latest_session(tenant_id)
        if session is None or session.ended_at is not None:
            return
        now = time.time()
        vod_url = await self._vod(account, session)
        await self.repo.update_session(session.id, ended_at=now, vod_url=vod_url)
        lang = await self.repo.setting(tenant_id, "lang")
        text = t(
            lang, "live_ended", title=escape(session.title or ""), duration=duration(lang, now - session.started_at)
        )
        keyboard = await self._keyboard(tenant_id, lang, vod_url) if vod_url else None
        chats = await self.repo.chats_of(tenant_id)
        for kind, message_id in (("channel", session.channel_message_id), ("group", session.group_message_id)):
            ref = chats.get(kind)
            if ref is None or not message_id:
                continue
            with contextlib.suppress(TelegramError):
                if session.photo:
                    await bot.edit_message_caption(
                        ref.chat_id, message_id, caption=text, parse_mode=ParseMode.HTML, reply_markup=keyboard
                    )
                else:
                    await bot.edit_message_text(
                        text,
                        chat_id=ref.chat_id,
                        message_id=message_id,
                        parse_mode=ParseMode.HTML,
                        reply_markup=keyboard,
                    )
            if kind == "group":
                with contextlib.suppress(TelegramError):
                    await bot.unpin_chat_message(ref.chat_id, message_id)

    async def _vod(self, account, session) -> str | None:
        platforms = session.platforms.split(",")
        if "youtube" in platforms:
            youtube = next(
                (a for a in await self.repo.platforms_of(account.tenant_id) if a.platform == "youtube"), None
            )
            if youtube and youtube.stream_id:
                return f"https://www.youtube.com/watch?v={youtube.stream_id}"
        if "twitch" in platforms and self.clients.twitch.enabled:
            twitch = next((a for a in await self.repo.platforms_of(account.tenant_id) if a.platform == "twitch"), None)
            if twitch:
                with contextlib.suppress(PlatformError, OSError):
                    video = await self.clients.twitch.latest_archive(twitch.external_id)
                    if video and video.published >= session.started_at - 600:
                        return video.url
        return None

    async def clips_digest(self, bot: Bot, now: datetime | None = None) -> int:
        now = now or local_now()
        if now.weekday() != DIGEST_WEEKDAY or now.hour < DIGEST_HOUR or not self.clients.twitch.enabled:
            return 0
        week, sent = week_key(now), 0
        for account in await self.repo.platform_accounts("twitch"):
            tenant_id = account.tenant_id
            channel = (await self.repo.chats_of(tenant_id)).get("channel")
            if channel is None or await self.repo.setting(tenant_id, "clips_week") == week:
                continue
            if not (await self.repo.running(tenant_id) and await self.repo.enabled(tenant_id, "clips_digest")):
                continue
            await self.repo.set_setting(tenant_id, "clips_week", week)
            try:
                clips = await self.clients.twitch.clips(account.external_id, time.time() - 7 * 86400)
            except (PlatformError, OSError) as e:
                logger.warning(f"Clips failed for tenant {tenant_id}: {e}")
                continue
            if not clips:
                continue
            lang = await self.repo.setting(tenant_id, "lang")
            lines = [t(lang, "clips_title"), ""]
            for number, clip in enumerate(clips, 1):
                lines.append(
                    t(lang, "clips_line", n=number, url=clip.url, title=escape(clip.title), views=fmt(clip.viewers))
                )
            with contextlib.suppress(TelegramError):
                await bot.send_message(
                    channel.chat_id, "\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True
                )
                await self.repo.incr(tenant_id, "post_sent")
                sent += 1
        return sent

    async def schedule_notices(self, bot: Bot, now: datetime | None = None) -> int:
        now = now or local_now()
        today, sent = now.strftime("%Y-%m-%d"), 0
        tenant_ids = {chat.tenant_id for chat in await self.repo.all_chats() if chat.kind == "channel"}
        for tenant_id in tenant_ids:
            entries = [e for e in await self.repo.schedule_of(tenant_id) if e.weekday == now.weekday()]
            if not entries or not await self.repo.running(tenant_id):
                continue
            channel = (await self.repo.chats_of(tenant_id)).get("channel")
            marks = await self.repo.json_setting(tenant_id, "schedule_sent")
            lang = await self.repo.setting(tenant_id, "lang")
            upcoming = [e for e in entries if e.time > now.strftime("%H:%M")]
            key = f"{today}:today"
            if (
                upcoming
                and key not in marks
                and now.hour >= SCHEDULE_POST_HOUR
                and await self.repo.enabled(tenant_id, "schedule_today")
            ):
                lines = [t(lang, "sched_today_title"), ""]
                lines += [f"{e.time}  {escape(e.title)}".rstrip() for e in upcoming]
                if await self._post(bot, tenant_id, channel.chat_id, "\n".join(lines), lang):
                    sent += 1
                marks.append(key)
            if await self.repo.enabled(tenant_id, "schedule_remind") and not await self._live_accounts(tenant_id):
                for entry in upcoming:
                    start = now.replace(hour=int(entry.time[:2]), minute=int(entry.time[3:]), second=0, microsecond=0)
                    key = f"{today}:{entry.id}"
                    if key in marks or start - now > timedelta(minutes=SCHEDULE_REMIND_MINUTES):
                        continue
                    text = t(lang, "sched_soon", time=entry.time, title=escape(entry.title))
                    if await self._post(bot, tenant_id, channel.chat_id, text, lang, links=True):
                        sent += 1
                    marks.append(key)
            await self.repo.set_json_setting(tenant_id, "schedule_sent", marks[-40:])
        return sent

    async def _post(self, bot: Bot, tenant_id: int, chat_id: int, text: str, lang: str, links: bool = False) -> bool:
        keyboard = None
        if links:
            rows = [
                [InlineKeyboardButton(NAMES[a.platform], url=a.url)] for a in await self.repo.platforms_of(tenant_id)
            ]
            keyboard = InlineKeyboardMarkup(rows) if rows else None
        try:
            await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
            await self.repo.incr(tenant_id, "post_sent")
            return True
        except TelegramError as e:
            logger.warning(f"Schedule post failed for tenant {tenant_id}: {e}")
            return False

    async def loop(self, bot: Bot) -> None:
        while True:
            try:
                await self.check_live(bot, include_youtube=self.rounds % YOUTUBE_EVERY == 0)
                await self.schedule_notices(bot)
                await self.clips_digest(bot)
            except Exception:
                logger.exception("Stream watcher failed")
            self.rounds += 1
            await asyncio.sleep(LIVE_CHECK_SECONDS)


class StreamsPanel:
    ACTIONS = ("pfdel", "pfask", "pfldel", "pfxdel", "scdel", "scimp", "scpub", "scclr")
    SCREENS = ("pf", "sc", "ss")
    FIELDS = STREAM_FIELDS

    def __init__(self, repo: Repo, tenants: Tenants, clients: Clients):
        self.repo = repo
        self.tenants = tenants
        self.clients = clients

    def _client(self, platform: str):
        return getattr(self.clients, platform)

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        pending = context.user_data.get("await")
        if not pending or pending.get("field") not in self.FIELDS:
            return False
        user_id = update.effective_user.id
        tenant_id, field = pending["tenant"], pending["field"]
        if not await self.tenants.can_manage(user_id, tenant_id):
            context.user_data.pop("await", None)
            return True
        lang = await self.tenants.lang_of(user_id)
        text = (update.message.text or "").strip()
        if not text:
            return True
        error, screen = await self._save(tenant_id, field, text, lang)
        if error:
            await update.message.reply_text(error)
            return True
        context.user_data.pop("await", None)
        body, keyboard = await self.render(context.bot, tenant_id, lang, screen)
        await update.message.reply_text(
            f"{t(lang, 'saved')}\n\n{body}",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )
        return True

    async def _save(self, tenant_id: int, field: str, text: str, lang: str) -> tuple[str | None, str]:
        if field == "live_text":
            await self.repo.set_setting(tenant_id, "live_text", text[:900])
            return None, "pf"
        if field == "pf_link":
            parsed = parse_button(text)
            if parsed is None:
                return t(lang, "bad_button"), "pf"
            links = await self.repo.json_setting(tenant_id, "stream_links")
            if len(links) >= STREAM_LINKS_MAX:
                return t(lang, "buttons_full", max=STREAM_LINKS_MAX), "pf"
            await self.repo.set_json_setting(tenant_id, "stream_links", links + [parsed])
            return None, "pf"
        if field == "sc_add":
            added = 0
            for line in text.splitlines():
                parsed = parse_schedule(line)
                if parsed:
                    await self.repo.add_schedule(tenant_id, *parsed)
                    added += 1
            return (None, "sc") if added else (t(lang, "sc_bad"), "sc")
        platform = field.removeprefix("pf_")
        try:
            linked = await self._link(tenant_id, platform, text)
        except (PlatformError, OSError) as e:
            logger.warning(f"Platform link failed for tenant {tenant_id}: {e}")
            return t(lang, "pf_unavailable"), "pf"
        return (None, "pf") if linked else (t(lang, "pf_not_found", platform=NAMES[platform]), "pf")

    async def _link(self, tenant_id: int, platform: str, text: str) -> bool:
        if platform == "twitch":
            login = parse_twitch(text)
            user = await self.clients.twitch.user(login) if login else None
            if not user:
                return False
            await self.repo.link_platform(
                tenant_id, "twitch", user["id"], user["login"], channel_url("twitch", user["login"], user["id"])
            )
            return True
        if platform == "kick":
            slug = parse_kick(text)
            channel = (await self.clients.kick.channels([slug])).get(slug) if slug else None
            if not channel:
                return False
            external = str(channel.get("broadcaster_user_id") or slug)
            await self.repo.link_platform(tenant_id, "kick", external, slug, channel_url("kick", slug, external))
            return True
        parsed = parse_youtube(text)
        channel = await self.clients.youtube.channel(*parsed) if parsed else None
        if not channel:
            return False
        handle = channel["handle"] if parsed[0] == "handle" else channel["title"]
        await self.repo.link_platform(
            tenant_id, "youtube", channel["id"], handle, channel_url("youtube", handle, channel["id"])
        )
        return True

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        if name == "pfask" and arg in ("pf_twitch", "pf_youtube", "pf_kick", "pf_link", "live_text", "sc_add"):
            platform = arg.removeprefix("pf_")
            if platform in PLATFORMS and not self._client(platform).enabled:
                return t(lang, "pf_disabled", platform=NAMES[platform]), "pf"
            context.user_data["await"] = {"tenant": tenant_id, "field": arg}
            return "", f"ask:{arg}"
        if name == "pfdel" and arg in PLATFORMS:
            await self.repo.unlink_platform(tenant_id, arg)
            return t(lang, "pf_unlinked", platform=NAMES[arg]), "pf"
        if name == "pfldel" and arg.isdigit():
            links = await self.repo.json_setting(tenant_id, "stream_links")
            if int(arg) < len(links):
                links.pop(int(arg))
                await self.repo.set_json_setting(tenant_id, "stream_links", links)
            return "", "pf"
        if name == "pfxdel":
            await self.repo.set_setting(tenant_id, "live_text", "")
            return "", "pf"
        if name == "scdel" and arg.isdigit():
            await self.repo.delete_schedule(tenant_id, entry_id=int(arg))
            return "", "sc"
        if name == "scclr":
            await self.repo.delete_schedule(tenant_id)
            return "", "sc"
        if name == "scimp":
            return await self._import_twitch(tenant_id, lang), "sc"
        if name == "scpub":
            return await self._publish_schedule(context.bot, tenant_id, lang), "sc"
        return "", "pf"

    async def _import_twitch(self, tenant_id: int, lang: str) -> str:
        account = next((a for a in await self.repo.platforms_of(tenant_id) if a.platform == "twitch"), None)
        if account is None or not self.clients.twitch.enabled:
            return t(lang, "sc_no_twitch")
        try:
            segments = await self.clients.twitch.schedule(account.external_id)
        except (PlatformError, OSError):
            return t(lang, "pf_unavailable")
        await self.repo.delete_schedule(tenant_id, source="twitch")
        seen = set()
        for segment in segments:
            moment = datetime.fromtimestamp(segment["start"], TIMEZONE)
            key = (moment.weekday(), moment.strftime("%H:%M"))
            if key in seen or segment["start"] > time.time() + 7 * 86400:
                continue
            seen.add(key)
            await self.repo.add_schedule(tenant_id, key[0], key[1], segment["title"], source="twitch")
        return t(lang, "sc_imported", n=len(seen))

    async def _publish_schedule(self, bot: Bot, tenant_id: int, lang: str) -> str:
        channel = (await self.repo.chats_of(tenant_id)).get("channel")
        entries = await self.repo.schedule_of(tenant_id)
        if channel is None or not entries:
            return t(lang, "sc_empty")
        audience = await self.repo.setting(tenant_id, "lang")
        lines = [t(audience, "sched_week_title"), ""]
        lines += [
            f"{t(audience, WEEKDAY_KEYS[e.weekday]).capitalize()}, {e.time}  {escape(e.title)}".rstrip()
            for e in entries
        ]
        try:
            await bot.send_message(channel.chat_id, "\n".join(lines), parse_mode=ParseMode.HTML)
        except TelegramError as e:
            return t(lang, "po_publish_failed", error=str(e))
        await self.repo.incr(tenant_id, "post_sent")
        return t(lang, "po_published")

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        kind = screen.partition(":")[0]
        if kind == "sc":
            return await self._schedule_screen(tenant_id, lang)
        if kind == "ss":
            return await self._sessions_screen(tenant_id, lang)
        return await self._platforms_screen(tenant_id, lang)

    async def _platforms_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        accounts = {a.platform: a for a in await self.repo.platforms_of(tenant_id)}
        lines = [f"<b>{t(lang, 'pf_title')}</b>", "", t(lang, "pf_intro"), ""]
        rows = []
        for platform in PLATFORMS:
            account = accounts.get(platform)
            if account:
                state = t(lang, "pf_live", viewers=fmt(account.viewers)) if account.live else t(lang, "pf_offline")
                lines.append(f"{NAMES[platform]}: {escape(account.handle)} · {state}")
                rows.append([button(t(lang, "btn_pf_unlink", platform=NAMES[platform]), f"{p}pfdel:{platform}")])
            elif self._client(platform).enabled:
                lines.append(f"{NAMES[platform]}: {t(lang, 'not_connected')}")
                rows.append([button(t(lang, "btn_pf_link", platform=NAMES[platform]), f"{p}pfask:pf_{platform}")])
            else:
                lines.append(f"{NAMES[platform]}: {t(lang, 'pf_off')}")
        links = await self.repo.json_setting(tenant_id, "stream_links")
        lines += ["", t(lang, "pf_links", n=len(links))]
        for index, link in enumerate(links):
            lines.append(f"{escape(link['text'])}: {escape(link['url'])}")
            rows.append([button(t(lang, "btn_pf_link_del", name=link["text"][:30]), f"{p}pfldel:{index}")])
        if len(links) < STREAM_LINKS_MAX:
            rows.append([button(t(lang, "btn_pf_link_add"), f"{p}pfask:pf_link")])
        custom = await self.repo.setting(tenant_id, "live_text")
        lines += ["", t(lang, "pf_text_custom") if custom else t(lang, "pf_text_default")]
        text_row = [button(t(lang, "btn_pf_text"), f"{p}pfask:live_text")]
        if custom:
            text_row.append(button(t(lang, "btn_pf_text_reset"), f"{p}pfxdel"))
        rows.append(text_row)
        for key in ("auto_announce", "yt_videos", "clips_digest"):
            state = t(lang, "on" if await self.repo.enabled(tenant_id, key) else "off")
            rows.append([button(f"{t(lang, 'tg_' + key)}: {state}", f"{p}tg:{key}:pf")])
        rows.append([button(t(lang, "btn_schedule"), p + "sc"), button(t(lang, "btn_streams_stats"), p + "ss")])
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _schedule_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        entries = await self.repo.schedule_of(tenant_id)
        lines = [f"<b>{t(lang, 'sc_title')}</b>", "", t(lang, "sc_intro"), ""]
        rows = []
        for entry in entries:
            label = f"{t(lang, WEEKDAY_KEYS[entry.weekday]).capitalize()}, {entry.time}"
            lines.append(f"{label}  {escape(entry.title)}".rstrip())
            rows.append([button(t(lang, "btn_sc_del", entry=label), f"{p}scdel:{entry.id}")])
        if not entries:
            lines.append(t(lang, "sc_empty"))
        rows.append([button(t(lang, "btn_sc_add"), f"{p}pfask:sc_add")])
        if any(a.platform == "twitch" for a in await self.repo.platforms_of(tenant_id)):
            rows.append([button(t(lang, "btn_sc_import"), f"{p}scimp")])
        if entries:
            rows.append([button(t(lang, "btn_sc_publish"), f"{p}scpub"), button(t(lang, "btn_sc_clear"), f"{p}scclr")])
        for key in ("schedule_today", "schedule_remind"):
            state = t(lang, "on" if await self.repo.enabled(tenant_id, key) else "off")
            rows.append([button(f"{t(lang, 'tg_' + key)}: {state}", f"{p}tg:{key}:sc")])
        rows.append([button(t(lang, "btn_back"), p + "pf")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _sessions_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        sessions = await self.repo.sessions_of(tenant_id, 10)
        lines = [f"<b>{t(lang, 'ss_title')}</b>", ""]
        if not sessions:
            lines.append(t(lang, "ss_empty"))
        total_joins = streamed = 0.0
        for session in sessions:
            end = session.ended_at or time.time()
            joins = await self.repo.joins_between(tenant_id, session.started_at, end + 7200)
            total_joins += joins
            streamed += end - session.started_at
            names = "+".join(NAMES.get(name, name) for name in session.platforms.split(",") if name)
            lines.append(
                t(
                    lang,
                    "ss_line",
                    date=datetime.fromtimestamp(session.started_at, TIMEZONE).strftime("%d.%m %H:%M"),
                    platforms=names,
                    duration=duration(lang, end - session.started_at),
                    peak=fmt(session.peak_viewers),
                    joins=fmt(joins),
                )
            )
        if sessions:
            lines += [
                "",
                t(
                    lang,
                    "ss_totals",
                    n=len(sessions),
                    duration=duration(lang, streamed),
                    avg=f"{total_joins / len(sessions):.0f}",
                ),
                t(lang, "ss_hint"),
            ]
        return "\n".join(lines), InlineKeyboardMarkup([[button(t(lang, "btn_back"), p + "pf")]])
