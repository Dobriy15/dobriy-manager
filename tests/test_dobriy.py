import asyncio
import os
import re
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS

os.environ.setdefault("BOT_TOKEN", "8000000000:AAFAKE_TOKEN_abcdef")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("OWNER_IDS", "777")
os.environ.setdefault("METRICS_PORT", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from cryptography.fernet import Fernet
from fake_platforms import FakePlatforms, NewsFeed, youtube_video
from telegram import (
    Chat,
    ChatMemberAdministrator,
    ChatMemberLeft,
    ChatMemberMember,
    Message,
    MessageEntity,
    MessageOriginChannel,
    SuccessfulPayment,
    User,
)
from telegram.error import BadRequest, Forbidden

from dobriy import db, migrate
from dobriy import join_requests as jr_module
from dobriy import vip as vip_module
from dobriy.antiraid import AntiRaid
from dobriy.audience import Audience
from dobriy.billing import Billing, date_text, parse_payload
from dobriy.captcha import Captcha
from dobriy.config import DAY, LANGUAGES, PLANS, TRIAL_DAYS
from dobriy.digest import Digest
from dobriy.giveaways import Giveaways
from dobriy.i18n import _catalogs, t
from dobriy.join_requests import JoinRequests
from dobriy.links import Links
from dobriy.moderation import Moderator
from dobriy.owner import OwnerPanel
from dobriy.paid import Paid
from dobriy.panel import Panel
from dobriy.platforms import Clients, Kick, Twitch, Vault, YouTube, parse_kick, parse_twitch, parse_youtube
from dobriy.posts import Posts, parse_when
from dobriy.profile import publish_profile
from dobriy.repo import Repo
from dobriy.rss import Feeds, Fetcher
from dobriy.streams import StreamsPanel, StreamWatcher, parse_schedule
from dobriy.suggest import Suggestions
from dobriy.team import Team
from dobriy.tenants import Tenants
from dobriy.vip import Vip
from dobriy.welcome import GroupWelcome

EMOJI_RE = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\ufe0f]")
BOT_USER = User(999, "Dobriy Manager", True, username="DobriyManagerBot")
A, B = 101, 202
C1, G1, C2, G2 = -1001, -1002, -2001, -2002
P1 = -3501


class FakeBot:
    id = 999
    username = "DobriyManagerBot"

    def __init__(self):
        self.calls = []
        self.sent = []
        self.linked = {C1: G1, G1: C1, C2: G2, G2: C2}
        self.rights = {}
        self.admins = {G1: {A}, G2: {B}}
        self.forbidden = set()
        self.next_id = 5000
        self.no_post = set()
        self.outsiders = set()
        self.gone = set()

    async def get_chat(self, chat_id):
        return NS(linked_chat_id=self.linked.get(chat_id), title=f"chat{chat_id}", permissions=None)

    async def get_chat_member(self, chat_id, user_id):
        if user_id in self.outsiders:
            return ChatMemberLeft(User(user_id, "x", False))
        rights = self.rights.get(
            chat_id, {"can_invite_users": True, "can_delete_messages": True, "can_restrict_members": True}
        )
        return ChatMemberAdministrator(
            BOT_USER,
            False,
            False,
            True,
            rights.get("can_delete_messages", False),
            False,
            rights.get("can_restrict_members", False),
            False,
            False,
            rights.get("can_invite_users", False),
            False,
            False,
            False,
            can_post_messages=None,
        )

    async def get_chat_administrators(self, chat_id):
        return [NS(user=NS(id=u)) for u in self.admins.get(chat_id, set())]

    async def get_chat_member_count(self, chat_id):
        return 1234

    async def get_me(self):
        return BOT_USER

    async def delete_message(self, chat_id, message_id):
        self.calls.append(("delete", chat_id, message_id))

    async def delete_messages(self, chat_id, message_ids):
        self.calls.append(("delete_many", chat_id, tuple(message_ids)))

    async def restrict_chat_member(self, chat_id, user_id, permissions, until_date=None):
        if until_date is None:
            self.calls.append(("restrict", chat_id, user_id, permissions.can_send_messages))
            return
        self.calls.append(("mute", chat_id, user_id, until_date - int(time.time())))

    async def ban_chat_member(self, chat_id, user_id, until_date=None):
        self.calls.append(("ban", chat_id, user_id))

    async def unban_chat_member(self, chat_id, user_id, only_if_banned=False):
        self.calls.append(("unban", chat_id, user_id, only_if_banned))

    async def ban_chat_sender_chat(self, chat_id, sender_chat_id):
        self.calls.append(("ban_chat", chat_id, sender_chat_id))

    async def send_video_note(self, chat_id, video_note):
        if chat_id in self.forbidden:
            raise Forbidden("blocked")
        self.calls.append(("video", chat_id, video_note))

    async def send_message(self, chat_id, text, reply_markup=None, parse_mode=None, disable_notification=None, **kw):
        if chat_id in self.forbidden:
            raise Forbidden("blocked")
        self.next_id += 1
        self.sent.append(NS(chat_id=chat_id, text=text, markup=reply_markup, message_id=self.next_id))
        return NS(message_id=self.next_id)

    async def edit_message_text(self, text, chat_id=None, message_id=None, parse_mode=None, reply_markup=None, **kw):
        self.calls.append(("edit", chat_id, message_id, text))

    async def approve_chat_join_request(self, chat_id, user_id):
        if user_id in self.gone:
            raise BadRequest("HIDE_REQUESTER_MISSING")
        self.calls.append(("approve", chat_id, user_id))

    async def create_invoice_link(self, title, description, payload, currency, prices, subscription_period=None):
        self.calls.append(("invoice", payload, currency, prices[0].amount, subscription_period))
        return f"https://t.me/$invoice-{payload}"

    async def edit_user_star_subscription(self, user_id, telegram_payment_charge_id, is_canceled):
        self.calls.append(("sub_edit", user_id, telegram_payment_charge_id, is_canceled))
        return True

    async def refund_star_payment(self, user_id, telegram_payment_charge_id):
        self.calls.append(("refund", user_id, telegram_payment_charge_id))
        return True

    async def copy_message(self, chat_id, from_chat_id, message_id, reply_markup=None, **kw):
        if chat_id in self.forbidden:
            raise Forbidden("blocked")
        if chat_id in self.no_post:
            raise BadRequest("Not enough rights to send text messages to the chat")
        self.next_id += 1
        button = reply_markup.inline_keyboard[0][0].url if reply_markup else None
        self.calls.append(("copy", chat_id, from_chat_id, message_id, button))
        return NS(message_id=self.next_id)

    async def pin_chat_message(self, chat_id, message_id, disable_notification=None):
        self.calls.append(("pin", chat_id, message_id))

    async def set_chat_permissions(self, chat_id, permissions, use_independent_chat_permissions=None):
        self.calls.append(("perms", chat_id, permissions.can_send_messages))

    async def send_photo(self, chat_id, photo, caption=None, parse_mode=None, reply_markup=None):
        if isinstance(photo, str):
            self.next_id += 1
            buttons = [b.url for row in reply_markup.inline_keyboard for b in row] if reply_markup else []
            self.calls.append(("live_photo", chat_id, photo, tuple(buttons)))
            self.sent.append(NS(chat_id=chat_id, text=caption, markup=reply_markup, message_id=self.next_id))
            return NS(message_id=self.next_id)
        data = photo.input_file_content
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 10000
        self.calls.append(("photo", chat_id, caption))

    async def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None):
        buttons = [b.url for row in reply_markup.inline_keyboard for b in row] if reply_markup else []
        self.calls.append(("markup", chat_id, message_id, tuple(buttons)))

    async def edit_message_caption(self, chat_id, message_id, caption=None, parse_mode=None, reply_markup=None):
        buttons = [b.url for row in reply_markup.inline_keyboard for b in row] if reply_markup else []
        self.calls.append(("caption", chat_id, message_id, caption, tuple(buttons)))

    async def unpin_chat_message(self, chat_id, message_id=None):
        self.calls.append(("unpin", chat_id, message_id))

    async def create_chat_invite_link(
        self, chat_id, expire_date=None, member_limit=None, name=None, creates_join_request=None
    ):
        self.next_id += 1
        self.calls.append(("invite", chat_id, member_limit))
        if creates_join_request:
            self.calls.append(("track_link", chat_id, name))
        return NS(invite_link=f"https://t.me/+invite{chat_id}x{self.next_id}")

    async def create_chat_subscription_invite_link(self, chat_id, subscription_period, subscription_price, name=None):
        self.next_id += 1
        self.calls.append(("paid_link", chat_id, subscription_period, subscription_price, name))
        return NS(invite_link=f"https://t.me/+paid{self.next_id}")

    async def revoke_chat_invite_link(self, chat_id, invite_link):
        self.calls.append(("revoke", chat_id, invite_link))


def count(bot, kind, *args):
    return sum(1 for c in bot.calls if c[0] == kind and c[1 : 1 + len(args)] == args)


def bot_added(chat_id, chat_type, by, status="administrator", code="ru"):
    new = (
        ChatMemberAdministrator(
            BOT_USER, False, False, True, True, False, True, False, False, True, False, False, False
        )
        if status == "administrator"
        else ChatMemberLeft(BOT_USER)
    )
    old = ChatMemberLeft(BOT_USER) if status == "administrator" else ChatMemberMember(BOT_USER)
    return NS(
        my_chat_member=NS(
            chat=Chat(chat_id, chat_type, title=f"Title {chat_id}"),
            from_user=User(by, f"user{by}", False, language_code=code),
            old_chat_member=old,
            new_chat_member=new,
        )
    )


mid = [100]


def msg(chat_id, uid, text=None, entities=None, sender_chat=None, forward_origin=None):
    mid[0] += 1
    chat = Chat(chat_id, "supergroup", title="g")
    return Message(
        mid[0],
        datetime.now(UTC),
        chat,
        from_user=User(uid, "U", False) if uid else None,
        text=text,
        entities=entities,
        sender_chat=sender_chat,
        forward_origin=forward_origin,
    )


def link(chat_id, uid, url):
    text = f"look {url}"
    return msg(chat_id, uid, text, [MessageEntity(MessageEntity.URL, 5, len(url))])


class Chatter:
    def __init__(self, panel, bot, user_id):
        self.panel, self.bot, self.user_id = panel, bot, user_id
        self.user_data = {}
        self.replies = []
        self.screen = None
        self.answers = []

    def ctx(self, args=None):
        return NS(bot=self.bot, user_data=self.user_data, args=args or [])

    def _update(self, text=None, video=None):
        self.bot.next_id += 1
        message = NS(
            text=text,
            video_note=NS(file_id=video) if video else None,
            reply_text=self._reply,
            chat_id=self.user_id,
            message_id=self.bot.next_id,
            successful_payment=None,
        )
        return NS(effective_user=User(self.user_id, "S", False, language_code="ru"), message=message)

    async def _reply(self, text, parse_mode=None, reply_markup=None, **kw):
        self.replies.append(text)
        self.screen = (text, reply_markup)

    async def start(self, args=None):
        await self.panel.start(self._update("/start"), self.ctx(args))
        return self.screen

    async def post(self, section, text):
        await section.handle_message(self._update(text), self.ctx())
        return self.replies[-1] if self.replies else None

    async def send(self, text):
        await self.panel.handle_text(self._update(text), self.ctx())
        return self.replies[-1] if self.replies else None

    async def video(self, file_id):
        await self.panel.handle_video_note(self._update(video=file_id), self.ctx())

    async def press(self, data):
        async def edit(text, parse_mode=None, reply_markup=None, **kw):
            self.screen = (text, reply_markup)

        async def answer(text=None, show_alert=False):
            self.answers.append(text)

        query = NS(from_user=User(self.user_id, "S", False), data=data, answer=answer, edit_message_text=edit)
        await self.panel.callback(NS(callback_query=query), self.ctx())
        return self.screen

    def buttons(self):
        return [b for row in self.screen[1].inline_keyboard for b in row]

    def data_for(self, label_part):
        for b in self.buttons():
            if label_part in b.text:
                return b.callback_data or b.url
        raise AssertionError(f"no button with {label_part!r} in {[b.text for b in self.buttons()]}")


async def main(url: str) -> None:
    engine = db.make_engine(url)
    async with engine.begin() as conn:
        for table in reversed(db.metadata.sorted_tables):
            await conn.execute(table.delete())
    repo = Repo(engine)
    bot = FakeBot()
    ctx = NS(bot=bot)
    tenants = Tenants(repo)
    joins = JoinRequests(repo)
    moderator = Moderator(repo)
    welcome = GroupWelcome(repo)
    billing = Billing(repo, tenants)
    posts = Posts(repo, tenants)
    antiraid = AntiRaid(repo, tenants)
    fake = FakePlatforms()
    transport = fake.transport()
    clients = Clients(
        Twitch("cid", "secret", transport=transport),
        Kick("kid", "ksecret", transport=transport),
        YouTube("ykey", transport=transport),
    )
    watcher = StreamWatcher(repo, tenants, clients)
    streams = StreamsPanel(repo, tenants, clients)
    vip = Vip(repo, tenants, clients, Vault(Fernet.generate_key().decode()))
    giveaways = Giveaways(repo, tenants)
    links = Links(repo, tenants)
    paid_access = Paid(repo, tenants)
    audience = Audience(repo, tenants)
    suggestions = Suggestions(repo, tenants)
    news = NewsFeed()
    feeds = Feeds(repo, tenants, Fetcher(transport=httpx.MockTransport(news.handle), resolver=news.resolve))
    team = Team(repo, tenants)
    panel = Panel(
        repo,
        tenants,
        moderator,
        billing,
        posts,
        antiraid,
        sections=(streams, vip, giveaways, links, paid_access, audience, suggestions, feeds, team),
        vip=vip,
        team=team,
        audience=audience,
        suggestions=suggestions,
        joins=joins,
    )
    owner = OwnerPanel(repo, tenants, billing)
    a, b = Chatter(panel, bot, A), Chatter(panel, bot, B)

    text, kb = await a.start()
    assert [btn.callback_data for row in kb.inline_keyboard for btn in row] == [f"lang:{c}" for c in LANGUAGES]
    text, kb = await a.press("lang:ru")
    assert text.startswith(t("ru", "onboard_text")) and t("ru", "onboard_trial", days=TRIAL_DAYS) in text
    add = a.data_for(t("ru", "btn_add_channel"))
    assert (
        add
        == "https://t.me/DobriyManagerBot?startchannel&admin=invite_users+post_messages+edit_messages+delete_messages"
    )
    assert a.data_for(t("ru", "btn_add_group")).endswith(
        "startgroup&admin=delete_messages+restrict_members+invite_users+pin_messages"
    )
    print("OK onboarding: language first, then deep links that ask Telegram for the right admin rights")

    await tenants.handle_bot_status(bot_added(C1, "channel", A), ctx)
    await tenants.handle_bot_status(bot_added(G1, "supergroup", A), ctx)
    bot.rights[G2] = {"can_delete_messages": True}
    await tenants.handle_bot_status(bot_added(C2, "channel", B, code="en"), ctx)
    await tenants.handle_bot_status(bot_added(G2, "supergroup", B, code="en"), ctx)
    ta, tb = await repo.tenants_of(A), await repo.tenants_of(B)
    assert len(ta) == 1 and len(tb) == 1 and ta != tb
    ta, tb = ta[0], tb[0]
    assert set(await repo.chats_of(ta)) == {"channel", "group"} and (await repo.chat(G2)).tenant_id == tb
    notes = [s.text for s in bot.sent if s.chat_id == A]
    assert any("Title -1001" in n for n in notes) and any("Title -1002" in n for n in notes)
    assert any(t("en", "right_restrict") in s.text for s in bot.sent if s.chat_id == B)
    assert await repo.setting(tb, "lang") == "en" and "пиши в лс" not in await repo.stopwords(tb)
    assert await repo.setting(ta, "lang") == "ru" and "казино" in await repo.stopwords(ta)
    print("OK channel + chat of streamer A form one client, streamer B gets a separate client; missing rights reported")

    text, _ = await a.start()
    assert text.startswith(f"<b>{t('ru', 'ct_title')}</b>")
    await a.press(f"t{ta}:ctype:streamer")
    assert await repo.setting(ta, "channel_type") == "streamer"
    await repo.set_setting(tb, "channel_type", "business")
    print("OK channel type is asked once before the main menu")

    text, kb = await a.start()
    assert "Title -1001" in text and t("ru", "status_running") in text
    text, _ = await b.start()
    assert text == t("ru", "choose_language")
    text, _ = await b.press("lang:en")
    assert (
        "Title -2001" in text and t("en", "warn_rights", title="Title -2002", rights=t("en", "right_restrict")) in text
    )
    print("OK /start opens the streamer's own panel; warnings about missing rights show in it")

    await joins.handle_join_request(NS(chat_join_request=NS(chat=NS(id=C1), from_user=NS(id=7001, username="x"))), ctx)
    greet = [s for s in bot.sent if s.chat_id == 7001]
    assert greet and greet[-1].text == t("ru", "welcome_default") and greet[-1].markup is None
    assert await repo.pending_count(ta) == 1
    print("OK join request in A's channel: default welcome in A's language, approval queued")

    await b.press(f"t{tb}:ed:welcome_text")
    assert b.screen[0] == t("en", "ask_welcome_text")
    reply = await b.send("x" * 1001)
    assert "1001" in reply
    await b.send("Subscribe to my Kick first")
    await b.press(f"t{tb}:ed:button")
    assert await b.send("broken button") == t("en", "bad_button")
    await b.send("Kick | https://kick.com/streamer_b")
    await b.press(f"t{tb}:ed:video_note")
    await b.video("VIDEO_B")
    await repo.set_setting(tb, "approve_delay", "0")
    await joins.handle_join_request(NS(chat_join_request=NS(chat=NS(id=C2), from_user=NS(id=7002, username="y"))), ctx)
    greet = [s for s in bot.sent if s.chat_id == 7002][-1]
    assert (
        greet.text == "Subscribe to my Kick first"
        and greet.markup.inline_keyboard[0][0].url == "https://kick.com/streamer_b"
    )
    assert ("video", 7002, "VIDEO_B") in bot.calls
    await asyncio.sleep(0.1)
    assert count(bot, "approve", C2, 7002) == 1 and count(bot, "approve", C1, 7001) == 0
    print("OK streamer B edits welcome text, button and video message from the bot; B's subscribers get them")

    for _ in range(3):
        await b.press(f"t{tb}:ed:button")
        await b.send(f"Btn | https://site{_}.com")
    assert len(await repo.json_setting(tb, "buttons")) == 3
    await b.press(f"t{tb}:wl")
    assert t("ru", "btn_add_button") not in [x.text for x in b.buttons()]
    await b.press(f"t{tb}:btdel:0")
    assert [x["text"] for x in await repo.json_setting(tb, "buttons")] == ["Btn", "Btn"]
    await b.press(f"t{tb}:ed:button")
    await b.send("Kick | https://kick.com/streamer_b")
    print("OK up to 3 buttons, removing a button works")

    await joins.handle_member_update(
        NS(
            chat_member=NS(
                chat=NS(id=C1),
                old_chat_member=ChatMemberLeft(User(7001, "x", False)),
                new_chat_member=ChatMemberMember(User(7001, "x", False)),
            )
        ),
        ctx,
    )
    assert await repo.pending_count(ta) == 0
    print("OK approved manually before the timer: queue entry dropped")

    m = link(G1, 50, "https://spam.com/x")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G1, m.message_id) in bot.calls
    m = link(G2, 51, "https://kick.com/streamer_b/clip")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G2, m.message_id) not in bot.calls
    m = link(G1, A, "https://any.com")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G1, m.message_id) not in bot.calls
    m = link(G2, A, "https://any.com")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G2, m.message_id) in bot.calls
    print("OK moderation per client: B's button links allowed in B's chat; A is admin only in A's chat")

    m = msg(G1, 52, "Пиши в ЛС, заработок")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G1, m.message_id) in bot.calls
    m = msg(G2, 52, "пиши в лс")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G2, m.message_id) not in bot.calls
    await b.press(f"t{tb}:ed:sw_add")
    await b.send("пиши в лс\nscam")
    m = msg(G2, 53, "Пиши в лс")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G2, m.message_id) in bot.calls
    await b.press(f"t{tb}:ed:sw_del")
    await b.send("пиши в лс")
    m = msg(G2, 54, "пиши в лс")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G2, m.message_id) not in bot.calls
    print("OK stop words are per client and edits apply immediately")

    await b.press(f"t{tb}:ed:ln_add")
    await b.send("youtube.com/@streamer_b")
    m = link(G2, 55, "https://www.youtube.com/@streamer_b/live")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G2, m.message_id) not in bot.calls
    m = msg(G2, 56, "repost", forward_origin=MessageOriginChannel(datetime.now(UTC), Chat(C2, "channel"), 5))
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G2, m.message_id) not in bot.calls
    m = msg(G2, 56, "repost", forward_origin=MessageOriginChannel(datetime.now(UTC), Chat(C1, "channel"), 5))
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G2, m.message_id) in bot.calls
    m = msg(G1, None, "ad", sender_chat=Chat(-777, "channel"))
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("ban_chat", G1, -777) in bot.calls
    m = msg(G1, None, "own post", sender_chat=Chat(C1, "channel"))
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G1, m.message_id) not in bot.calls
    print("OK allowed links, own-channel reposts and posts allowed; other channels' reposts and senders punished")

    for n in range(6):
        m = msg(G1, 60, f"spam {n}")
        await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert count(bot, "mute", G1, 60) == 1
    print("OK flood mute works per chat")

    s = await repo.period(ta, 1)
    assert s["join"] == 1 and s["mod_link"] >= 1 and s["grp_msg"] >= 6
    assert (await repo.period(tb, 1))["join"] == 1
    print("OK statistics are separate per client")

    await b.press(f"t{ta}:tg:moderation")
    assert b.answers[-1] == t("en", "no_access") and await repo.enabled(ta, "moderation")
    await b.press(f"t{ta}:ed:welcome_text")
    assert "await" not in b.user_data
    print("OK a streamer cannot touch another streamer's settings")

    await a.press(f"t{ta}:tg:mod_links")
    m = link(G1, 70, "https://spam.com/y")
    await moderator.handle_message(NS(effective_message=m, message=m), ctx)
    assert ("delete", G1, m.message_id) not in bot.calls
    await a.press(f"t{ta}:tg:mod_links")
    await a.press(f"t{ta}:pause")
    assert not await repo.enabled(ta, "bot_enabled")
    await joins.handle_join_request(NS(chat_join_request=NS(chat=NS(id=C1), from_user=NS(id=7003, username="z"))), ctx)
    assert not [s for s in bot.sent if s.chat_id == 7003]
    await a.press(f"t{ta}:pause")
    print("OK toggles and pause work per client")

    await a.press(f"t{ta}:delay")
    assert await repo.setting(ta, "approve_delay") == "300"
    await a.press(f"t{ta}:al:es")
    assert await repo.setting(ta, "lang") == "es"
    await joins.handle_join_request(NS(chat_join_request=NS(chat=NS(id=C1), from_user=NS(id=7004, username="w"))), ctx)
    assert [s for s in bot.sent if s.chat_id == 7004][-1].text == t("es", "welcome_default")
    print("OK approval delay cycles; subscriber language switch changes default texts")

    await a.press(f"t{ta}:ed:rules")
    assert "200" in await a.send("r" * 201)
    await a.send("Без ссылок.\nБез спама.")
    await a.press(f"t{ta}:tg:group_welcome")
    await welcome.handle_member_update(
        NS(
            chat_member=NS(
                chat=NS(id=G1),
                old_chat_member=ChatMemberLeft(User(80, "Аня", False)),
                new_chat_member=ChatMemberMember(User(80, "Аня", False)),
            )
        ),
        ctx,
    )
    line = [s for s in bot.sent if s.chat_id == G1][-1]
    assert "tg://user?id=80" in line.text and line.markup.inline_keyboard[0][0].callback_data == f"rules:{G1}"
    answers = []
    query = NS(
        data=f"rules:{G1}",
        answer=lambda text=None, show_alert=False: answers.append((text, show_alert)) or asyncio.sleep(0),
    )
    await welcome.show_rules(NS(callback_query=query), ctx)
    assert answers == [("Без ссылок.\nБез спама.", True)]
    await welcome.handle_member_update(
        NS(
            chat_member=NS(
                chat=NS(id=G2),
                old_chat_member=ChatMemberLeft(User(81, "x", False)),
                new_chat_member=ChatMemberMember(User(81, "x", False)),
            )
        ),
        ctx,
    )
    assert not [s for s in bot.sent if s.chat_id == G2]
    await welcome.stop()
    print("OK chat rules per client: edited with a 200-character limit, shown only where the toggle is on")

    await repo.add_pending(C1, 9000, ta, "q", time.time() - 1)
    await joins.stop()
    repo2 = Repo(engine)
    joins2 = JoinRequests(repo2)
    assert await joins2.restore(bot) >= 1
    await asyncio.sleep(0.2)
    assert count(bot, "approve", C1, 9000) == 1
    await joins2.stop()
    print("OK approval queue survives a restart")

    await tenants.handle_bot_status(bot_added(G2, "supergroup", B, status="left"), ctx)
    assert await repo.chat(G2) is None and "group" not in await repo.chats_of(tb)
    print("OK bot removed from a chat: chat detached, owner notified")

    await check_billing(repo, bot, ctx, panel, joins, billing, owner, ta, tb)
    await check_captcha(engine, repo, bot, ctx, ta)
    await check_digest(repo, bot, tenants, ta, tb)
    await check_posts(repo, bot, panel, posts, ta)
    await check_antiraid(repo, bot, ctx, panel, antiraid, ta)
    await check_referrals(repo, bot, ctx, panel, billing, tenants, ta)
    await check_analytics(repo, bot, panel, ta)
    await check_streams(repo, bot, panel, streams, watcher, fake, ta)
    await check_vip(repo, bot, panel, vip, fake, ta)
    await check_giveaways(repo, bot, panel, giveaways, ta)
    await check_links(repo, bot, ctx, panel, joins, links, ta)
    await check_paid(repo, bot, panel, paid_access, ta)
    await check_audience(repo, bot, panel, audience, ta)
    await check_suggestions(repo, bot, panel, suggestions, ta)
    await check_feeds(repo, bot, panel, feeds, news, ta)
    await check_team(repo, bot, panel, team, ta)
    await check_repeat_posts(repo, bot, panel, posts, ta)
    await check_bulk_approve(repo, bot, ctx, panel, joins, ta)
    await clients.close()
    await feeds.close()

    first_giveaway = (await repo.giveaways_of(ta, ("draft", "active", "finished", "canceled")))[-1].id
    first_link = (await repo.invite_links(ta, "track", include_revoked=True))[-1].id
    first_step = (await repo.steps_of(ta))[0].id
    first_broadcast = (await repo.broadcasts_of(ta))[-1].id
    first_post = (await repo.posts_of(ta, ("sent", "draft", "scheduled", "failed")))[-1].id
    screens = [
        "sub",
        "pay:m1",
        "pay:m6",
        "pay:m12",
        "m",
        "ch:1",
        "ch:7",
        "ch:30",
        "ch:0",
        "gr:1",
        "gr:7",
        "md:1",
        "md:0",
        "set",
        "wl",
        "ru",
        "sw",
        "ln",
        "al",
        "ul",
        "con",
        "ask:welcome_text",
        "ask:button",
        "ask:rules",
        "ask:sw_add",
        "ask:ln_add",
        "ask:video_note",
        "st:30",
        "st:7",
        "st:0",
        "rf",
        "po",
        "an",
        "pl",
        f"pe:{first_post}",
        f"pt:{first_post}",
        "ask:post_new",
        "ask:announce",
        "ask:post_button",
        "ask:post_date",
        "pf",
        "sc",
        "ss",
        "vp",
        "gw",
        f"ge:{first_giveaway}",
        "ask:pf_twitch",
        "ask:pf_youtube",
        "ask:pf_kick",
        "ask:pf_link",
        "ask:live_text",
        "ask:sc_add",
        "ask:gw_prize",
        "ty",
        "au",
        "lk",
        f"lv:{first_link}",
        "pd",
        "fn",
        f"fs:{first_step}",
        "bc",
        f"be:{first_broadcast}",
        f"bt:{first_broadcast}",
        "sg",
        "rs",
        "tm",
        "ask:link_new",
        "ask:link_cost",
        "ask:paid_price",
        "ask:fn_step",
        "ask:fs_button",
        "ask:bc_new",
        "ask:bc_button",
        "ask:bc_date",
        "ask:feed_url",
    ]
    for lang in LANGUAGES:
        for screen in screens:
            text, kb = await panel.render(bot, ta, lang, screen)
            labels = text + "".join(btn.text for row in kb.inline_keyboard for btn in row)
            assert not EMOJI_RE.findall(labels), (lang, screen)
            assert len(text) < 4096 and all(
                len(btn.callback_data or "") <= 64 for row in kb.inline_keyboard for btn in row
            )
    print(f"OK {len(screens)} panel screens render in all {len(LANGUAGES)} languages, no emoji, within Telegram limits")

    owner_screens = ["h", "cl:1", f"c:{ta}", "py:1", "bcask", "fr", "frask"]
    for lang in LANGUAGES:
        for screen in owner_screens:
            text, kb = await owner.render(lang, screen)
            assert len(text) < 4096 and all(
                len(btn.callback_data or "") <= 64 for row in kb.inline_keyboard for btn in row
            )
    print(f"OK {len(owner_screens)} owner panel screens render in all {len(LANGUAGES)} languages")

    await repo.close()


def paid(user_id, tenant_id, plan, charge, recurring=False, first=False, expires=None):
    payment = SuccessfulPayment(
        "XTR",
        PLANS[plan]["stars"],
        f"dm:{tenant_id}:{plan}",
        charge,
        "",
        subscription_expiration_date=expires,
        is_recurring=recurring or None,
        is_first_recurring=first or None,
    )
    replies = []

    async def reply_text(text, **kw):
        replies.append(text)

    update = NS(
        effective_message=NS(successful_payment=payment, reply_text=reply_text),
        effective_user=User(user_id, "P", False, language_code="ru"),
    )
    return update, replies


async def checkout(billing, ctx, user_id, payload, amount, currency="XTR"):
    answers = []

    async def answer(ok, error_message=None):
        answers.append((ok, error_message))

    query = NS(
        from_user=User(user_id, "P", False, language_code="ru"),
        invoice_payload=payload,
        currency=currency,
        total_amount=amount,
        answer=answer,
    )
    await billing.pre_checkout(NS(pre_checkout_query=query), ctx)
    return answers[0][0]


async def check_billing(repo, bot, ctx, panel, joins, billing, owner, ta, tb):
    now = time.time()
    access = await repo.access(ta)
    assert access.kind == "trial" and access.active and access.days_left == TRIAL_DAYS
    extra = await repo.create_tenant(A, [])
    assert not (await repo.access(extra)).active
    print("OK trial: 7 days for a streamer's first channel, none for extra channels of the same account")

    await repo.update_tenant(tb, trial_until=now - 10)
    before = count(bot, "approve", C2)
    await joins.handle_join_request(NS(chat_join_request=NS(chat=NS(id=C2), from_user=NS(id=7100, username="e"))), ctx)
    await asyncio.sleep(0.05)
    assert not await repo.running(tb) and (C2, 7100) not in joins.tasks and count(bot, "approve", C2) == before
    text, _ = await panel.render(bot, tb, "ru", "m")
    assert t("ru", "status_expired") in text
    print("OK expired access: join requests stay for manual review, panel shows the subscription ended")

    assert parse_payload(f"dm:{tb}:m6") == (tb, "m6") and parse_payload("dm:x:m6") is None
    assert await checkout(billing, ctx, B, f"dm:{tb}:m6", PLANS["m6"]["stars"])
    assert not await checkout(billing, ctx, B, f"dm:{tb}:m6", 1)
    assert not await checkout(billing, ctx, B, f"dm:{tb}:m6", PLANS["m6"]["stars"], currency="USD")
    assert not await checkout(billing, ctx, B, "dm:99999:m6", PLANS["m6"]["stars"])
    print("OK pre-checkout accepts only a known client, plan, price and Stars currency")

    update, replies = paid(B, tb, "m6", "ch-1")
    await billing.successful_payment(update, ctx)
    access = await repo.access(tb)
    assert access.kind == "paid" and access.active and access.days_left in (183, 184) and await repo.running(tb)
    await billing.successful_payment(update, ctx)
    assert len(await repo.payments(tb)) == 1 and len(replies) == 1
    print("OK one-time payment extends access by the plan, a repeated payment update is ignored")

    update, _ = paid(A, ta, "m6", "ch-2")
    await billing.successful_payment(update, ctx)
    trial_until = (await repo.tenant(ta)).trial_until
    assert abs((await repo.tenant(ta)).paid_until - (trial_until + 183 * DAY)) < 5
    print("OK paying during the trial keeps the remaining trial days")

    first_until = now + 30 * DAY
    update, _ = paid(B, tb, "m1", "sub-1", recurring=True, first=True, expires=int(first_until))
    await billing.successful_payment(update, ctx)
    access = await repo.access(tb)
    assert access.recurring and access.sub_charge_id == "sub-1" and access.sub_user_id == B
    b_chat = Chatter(panel, bot, B)
    await b_chat.press(f"t{tb}:renew:off")
    assert ("sub_edit", B, "sub-1", True) in bot.calls and not (await repo.access(tb)).recurring
    await b_chat.press(f"t{tb}:renew:on")
    assert ("sub_edit", B, "sub-1", False) in bot.calls and (await repo.access(tb)).recurring
    renew, _ = paid(B, tb, "m1", "sub-2", recurring=True, expires=int(first_until + 400 * DAY))
    await billing.successful_payment(renew, ctx)
    assert abs((await repo.tenant(tb)).paid_until - (first_until + 400 * DAY)) < 2
    assert (await repo.tenant(tb)).sub_charge_id == "sub-1"
    update, _ = paid(B, tb, "m12", "ch-3")
    await billing.successful_payment(update, ctx)
    assert not (await repo.access(tb)).recurring
    print("OK monthly subscription: auto-renewal off and on, renewals extend access, a long plan turns it off")

    await b_chat.press(f"t{tb}:pay:m1")
    assert ("invoice", f"dm:{tb}:m1", "XTR", PLANS["m1"]["stars"], 30 * DAY) in bot.calls
    await b_chat.press(f"t{tb}:pay:m12")
    assert ("invoice", f"dm:{tb}:m12", "XTR", PLANS["m12"]["stars"], None) in bot.calls
    assert b_chat.data_for(t("en", "btn_pay", stars="14 200")).startswith("https://t.me/$invoice")
    print("OK invoices: monthly plan as a 30-day Stars subscription, long plans as one payment")

    stranger = Chatter(owner, bot, A)
    await stranger.press("o:h")
    assert stranger.screen is None
    boss = Chatter(owner, bot, 777)
    text, _ = await boss.press("o:h")
    assert t("en", "own_title") in text
    before = (await repo.tenant(tb)).paid_until
    await boss.press(f"o:g:{tb}:7")
    assert abs((await repo.tenant(tb)).paid_until - before - 7 * DAY) < 2
    payment = next(p for p in await repo.payments(tb) if p.charge_id == "ch-3")
    before = (await repo.tenant(tb)).paid_until
    await boss.press(f"o:rf:{payment.id}")
    await boss.press(f"o:rfy:{payment.id}")
    assert ("refund", B, "ch-3") in bot.calls and (await repo.payment(payment.id)).refunded_at
    assert abs(before - (await repo.tenant(tb)).paid_until - 365 * DAY) < 2
    stars_total, _ = await repo.revenue()
    assert stars_total == 2 * PLANS["m6"]["stars"] + 2 * PLANS["m1"]["stars"]
    print("OK owner panel: only for owners, gift days, refund returns Stars and removes the paid days")

    await boss.press("o:bc")
    await boss.send("Hello from Dobriy Manager")
    await boss.press("o:bcy")
    await asyncio.gather(*owner.broadcasts)
    hello = [s.chat_id for s in bot.sent if s.text == "Hello from Dobriy Manager"]
    assert sorted(hello) == sorted([A, B])
    print("OK broadcast reaches every streamer once after a preview and confirmation")

    for tenant_id in (ta, tb):
        await repo.update_tenant(tenant_id, paid_until=0, trial_until=0, sub_charge_id=None, notice="")
    await repo.update_tenant(tb, paid_until=time.time() + 2 * DAY)
    sent_before = len(bot.sent)
    assert await billing.send_reminders(bot) >= 1
    reminders = [s for s in bot.sent[sent_before:] if s.chat_id == B]
    assert len(reminders) == 1 and "Title -2001" in reminders[0].text
    assert await billing.send_reminders(bot) == 0
    await repo.update_tenant(tb, paid_until=time.time() - 60)
    await billing.send_reminders(bot)
    assert len([s for s in bot.sent[sent_before:] if s.chat_id == B]) == 2
    blang = await billing.tenants.lang_of(B)

    async def remind(**values):
        await repo.update_tenant(tb, **values)
        before = len(bot.sent)
        await billing.send_reminders(bot)
        return [s for s in bot.sent[before:] if s.chat_id == B]

    now = time.time()
    for until, key in (
        (now + 2 * DAY, "remind_trial_3"),
        (now + 20 * 3600, "remind_trial_1"),
        (now - 60, "remind_trial_end"),
        (now - 4 * DAY, "remind_trial_after"),
    ):
        got = await remind(paid_until=0, trial_until=until)
        assert [m.text for m in got] == [t(blang, key, title="Title -2001", date=date_text(until))], key
        assert got[0].markup.inline_keyboard[0][0].text == t(blang, "btn_pay_now")
    assert await remind(paid_until=0, trial_until=now - 4 * DAY) == []
    until = now - 5 * DAY
    got = await remind(paid_until=until, trial_until=0)
    assert [m.text for m in got] == [t(blang, "remind_after", title="Title -2001", date=date_text(until))]
    print("OK trial reminders: 3 days and 1 day before, at the end and 3 days after, with a Subscribe button")

    await boss.press("o:fr")
    assert t("en", "own_free_title") in boss.screen[0]
    await boss.press("o:fradd")
    await boss.send("someone")
    assert boss.replies[-1] == t("en", "own_free_bad")
    await boss.send(f"{B} friend of the channel")
    assert (await repo.access(tb)).kind == "free" and await repo.running(tb)
    assert any(m.chat_id == B and m.text == t(blang, "free_granted") for m in bot.sent)
    assert "friend of the channel" in boss.replies[-1]
    assert await remind(paid_until=0, trial_until=now - 60, notice="") == []
    b_user = Chatter(panel, bot, B)
    await b_user.press(f"t{tb}:sub")
    assert t(blang, "access_free") in b_user.screen[0] and not any(
        "pay:" in (b.callback_data or "") for b in b_user.buttons()
    )
    text, _ = await boss.press("o:h")
    assert t("en", "own_free_count", n=1) in text
    await boss.press(f"o:frt:{tb}")
    assert (await repo.access(tb)).kind == "trial" and not await repo.running(tb)
    assert any(m.chat_id == B and m.text == t(blang, "free_revoked") for m in bot.sent)
    await boss.press(f"o:frt:{tb}")
    assert (await repo.access(tb)).kind == "free"
    await boss.press(f"o:frdel:{B}")
    assert (await repo.access(tb)).kind == "trial" and not await repo.free_users()
    print("OK free access: owner adds a Telegram ID or toggles a client, no payments or reminders for them")

    await repo.update_tenant(ta, paid_until=time.time() + 365 * DAY)
    await repo.update_tenant(tb, paid_until=time.time() + 365 * DAY, notice="")
    print("OK reminders: 3 days before, at the end, each only once")


def joined(chat_id, user_id, by=None):
    user = User(user_id, f"new{user_id}", False)
    return NS(
        chat_member=NS(
            chat=NS(id=chat_id),
            from_user=User(by or user_id, "x", False),
            old_chat_member=ChatMemberLeft(user),
            new_chat_member=ChatMemberMember(user),
        )
    )


async def captcha_press(captcha, bot, user_id, data):
    answers = []

    async def answer(text=None, show_alert=False):
        answers.append(text)

    query = NS(from_user=User(user_id, "x", False), data=data, answer=answer)
    await captcha.callback(NS(callback_query=query), NS(bot=bot))
    return answers[-1]


async def check_captcha(engine, repo, bot, ctx, ta):
    captcha = Captcha(repo)
    await captcha.handle_member_update(joined(G1, 8101), ctx)
    assert not count(bot, "restrict", G1, 8101)
    await repo.set_setting(ta, "captcha", "1")
    await captcha.handle_member_update(joined(G1, 8102, by=A), ctx)
    assert not count(bot, "restrict", G1, 8102)
    await captcha.handle_member_update(joined(G1, 8101), ctx)
    assert ("restrict", G1, 8101, False) in bot.calls
    challenge = [m for m in bot.sent if m.chat_id == G1 and m.markup and "cap:" in str(m.markup.to_dict())][-1]
    data = challenge.markup.inline_keyboard[0][0].callback_data
    lang = await repo.setting(ta, "lang")
    assert data == f"cap:{G1}:8101" and t(lang, "captcha_button") == challenge.markup.inline_keyboard[0][0].text
    assert await captcha_press(captcha, bot, 8999, data) == t(lang, "captcha_not_you")
    assert await captcha_press(captcha, bot, 8101, data) == t(lang, "captcha_ok")
    assert ("restrict", G1, 8101, True) in bot.calls and count(bot, "delete", G1, challenge.message_id) == 1
    assert (8101 not in [k[1] for k in captcha.tasks]) and await repo.pop_captcha(G1, 8101) is None

    await captcha.handle_member_update(joined(G1, 8103), ctx)
    await captcha.expire(bot, (G1, 8103))
    assert count(bot, "ban", G1, 8103) == 1 and ("unban", G1, 8103, True) in bot.calls
    period = await repo.period(ta, 1)
    assert period["captcha_pass"] == 1 and period["captcha_kick"] == 1

    await captcha.handle_member_update(joined(G1, 8104), ctx)
    await captcha.stop()
    restarted = Captcha(Repo(engine))
    assert await restarted.restore(bot) == 1 and (G1, 8104) in restarted.tasks
    await restarted.stop()
    await repo.pop_captcha(G1, 8104)
    await repo.set_setting(ta, "captcha", "0")
    print("OK captcha: newcomers are muted until they tap the button, others are removed, survives a restart")


async def check_digest(repo, bot, tenants, ta, tb):
    from datetime import datetime

    from dobriy.config import TIMEZONE

    digest = Digest(repo, tenants)
    text = await digest.build(ta, "ru")
    assert "Title -1001" in text and t("ru", "digest_hint") in text
    assert t("ru", "digest_top", names="").split(":")[0] in text
    monday = datetime(2027, 1, 4, 10, 30, tzinfo=TIMEZONE)
    sunday = datetime(2027, 1, 3, 10, 30, tzinfo=TIMEZONE)
    assert await digest.send_due(bot, sunday) == 0
    before = len(bot.sent)
    assert await digest.send_due(bot, monday) == 2
    assert {m.chat_id for m in bot.sent[before:]} == {A, B}
    assert await digest.send_due(bot, monday) == 0
    await repo.set_setting(ta, "digest", "0")
    assert await digest.send_due(bot, datetime(2027, 1, 11, 11, 0, tzinfo=TIMEZONE)) == 1
    await repo.set_setting(ta, "digest", "1")
    print("OK weekly digest: Monday morning, once per week, only for active clients who keep it on")


async def check_posts(repo, bot, panel, posts, ta):
    from datetime import datetime

    from dobriy.config import TIMEZONE

    now = datetime(2027, 3, 10, 12, 0, tzinfo=TIMEZONE)
    later = datetime.fromtimestamp(parse_when("31.03 18:00", now), TIMEZONE)
    assert later.strftime("%d.%m.%Y %H:%M") == "31.03.2027 18:00"
    december = datetime(2027, 12, 30, 12, 0, tzinfo=TIMEZONE)
    new_year = datetime.fromtimestamp(parse_when("02.01 10:00", december), TIMEZONE)
    assert new_year.strftime("%d.%m.%Y %H:%M") == "02.01.2028 10:00"
    assert datetime.fromtimestamp(parse_when("18:00", now), TIMEZONE).strftime("%d.%m %H:%M") == "10.03 18:00"
    assert datetime.fromtimestamp(parse_when("09:00", now), TIMEZONE).strftime("%d.%m %H:%M") == "11.03 09:00"
    assert parse_when("31.02 10:00", now) is None and parse_when("hello", now) is None
    assert parse_when("01.01.2027 10:00", now) is None and parse_when("10.06 10:00", now) is None

    a = Chatter(panel, bot, A)
    text, _ = await a.press(f"t{ta}:po")
    assert t("ru", "po_title") in text
    await a.press(f"t{ta}:ponew")
    reply = await a.post(posts, "Big stream tonight")
    post = (await repo.posts_of(ta, ("draft",)))[0]
    assert post.targets == "both" and post.source_chat_id == A and t("ru", "po_editor_title", id=post.id) in reply
    await a.press(f"t{ta}:pbtn:{post.id}")
    await a.post(posts, "Watch | https://twitch.tv/dobriy")
    await a.press(f"t{ta}:pprev:{post.id}")
    assert ("copy", A, A, post.source_message_id, "https://twitch.tv/dobriy") in bot.calls
    await a.press(f"t{ta}:pnow:{post.id}")
    assert count(bot, "copy", C1) == 1 and count(bot, "copy", G1) == 1 and not count(bot, "pin", G1)
    assert (await repo.post(post.id)).status == "sent"

    await a.press(f"t{ta}:ponew")
    await a.post(posts, "Schedule me")
    second = (await repo.posts_of(ta, ("draft",)))[0]
    await a.press(f"t{ta}:ptg:{second.id}:group")
    await a.press(f"t{ta}:ppin:{second.id}")
    await a.press(f"t{ta}:pat:{second.id}:1h")
    second = await repo.post(second.id)
    assert second.status == "scheduled" and abs(second.send_at - time.time() - 3600) < 5
    await repo.update_post(second.id, send_at=time.time() - 1)
    before = len(bot.sent)
    assert await posts.publish_due(bot) == 1
    assert count(bot, "copy", G1) == 2 and count(bot, "copy", C1) == 1 and count(bot, "pin", G1) == 1
    assert any(m.chat_id == A for m in bot.sent[before:])

    await a.press(f"t{ta}:ponew")
    await a.post(posts, "Custom time")
    third = (await repo.posts_of(ta, ("draft",)))[0]
    await a.press(f"t{ta}:pdate:{third.id}")
    assert await a.post(posts, "someday") == t("ru", "po_bad_date")
    await a.post(posts, "23:59")
    assert (await repo.post(third.id)).status == "scheduled"
    await a.press(f"t{ta}:pcan:{third.id}")
    assert (await repo.post(third.id)).status == "draft"

    bot.no_post = {C1}
    await a.press(f"t{ta}:pnow:{third.id}")
    assert (await repo.post(third.id)).status == "sent" and "Publishing" not in a.answers[-1]
    assert t("ru", "po_need_rights") in a.answers[-1]
    bot.no_post = {C1, G1}
    await a.press(f"t{ta}:ponew")
    await a.post(posts, "Nowhere")
    fourth = (await repo.posts_of(ta, ("draft",)))[0]
    await a.press(f"t{ta}:pnow:{fourth.id}")
    assert (await repo.post(fourth.id)).status == "failed"
    bot.no_post = set()
    await a.press(f"t{ta}:pdel:{fourth.id}")
    assert await repo.post(fourth.id) is None
    print("OK posts: from any message, preview, publish now, schedule by preset or date, pin, rights errors")

    text, _ = await a.press(f"t{ta}:an")
    assert t("ru", "an_empty") in text
    await a.press(f"t{ta}:anset")
    await a.post(posts, "Live now!")
    template_id = int(await repo.setting(ta, "announce_post"))
    await a.press(f"t{ta}:pbtn:{template_id}")
    await a.post(posts, "Watch | https://kick.com/dobriy")
    copies = count(bot, "copy", G1)
    await a.press(f"t{ta}:anpub")
    assert count(bot, "copy", G1) == copies + 1 and count(bot, "pin", G1) == 2
    assert ("copy", C1, A, (await repo.post(template_id)).source_message_id, "https://kick.com/dobriy") in bot.calls
    await a.press(f"t{ta}:anset")
    await a.post(posts, "New template")
    new_template = int(await repo.setting(ta, "announce_post"))
    assert new_template != template_id and await repo.post(template_id) is None
    assert (await repo.post(new_template)).button_url == "https://kick.com/dobriy"
    text, _ = await a.press(f"t{ta}:ansch")
    assert t("ru", "po_time_title", id=new_template + 1, tz=str(TIMEZONE)).split("\n")[0] in text
    b = Chatter(panel, bot, B)
    await b.press(f"t{ta}:pnow:{post.id}")
    assert b.answers[-1] == t("en", "no_access")
    print("OK stream announcement: template with a stream button, one-tap publish to channel and chat, pinned")


async def check_antiraid(repo, bot, ctx, panel, antiraid, ta):
    from dobriy.config import RAID_JOINS

    captcha = Captcha(repo)
    await repo.set_setting(ta, "captcha", "0")
    for number in range(RAID_JOINS - 1):
        await antiraid.handle_member_update(joined(G1, 8300 + number), ctx)
    assert not count(bot, "perms", G1)
    before = len(bot.sent)
    await antiraid.handle_member_update(joined(G1, 8399), ctx)
    assert ("perms", G1, False) in bot.calls and float(await repo.setting(ta, "raid_until")) > time.time()
    notices = bot.sent[before:]
    assert any(m.chat_id == A and m.markup for m in notices) and any(m.chat_id == G1 for m in notices)
    text, _ = await panel.render(bot, ta, "ru", "m")
    assert t("ru", "raid_active") in text
    await captcha.handle_member_update(joined(G1, 8401), ctx)
    assert ("restrict", G1, 8401, False) in bot.calls
    challenge = [m for m in bot.sent if m.chat_id == G1 and m.markup and "cap:" in str(m.markup.to_dict())][-1]
    await captcha_press(captcha, bot, 8401, challenge.markup.inline_keyboard[0][0].callback_data)
    assert ("restrict", G1, 8401, True) in bot.calls
    await Chatter(panel, bot, A).press(f"t{ta}:raidoff")
    assert ("perms", G1, True) in bot.calls and float(await repo.setting(ta, "raid_until")) == 0
    for number in range(RAID_JOINS):
        await antiraid.handle_member_update(joined(G1, 8500 + number), ctx)
    await repo.set_setting(ta, "raid_until", str(time.time() - 1))
    assert await antiraid.unlock_due(bot) == 1 and count(bot, "perms", G1) == 4
    assert (await repo.period(ta, 1))["raid"] == 2
    await captcha.stop()
    print("OK raid protection: mass joins close the chat, captcha for everyone, reopens by button or by time")


async def check_referrals(repo, bot, ctx, panel, billing, tenants, ta):
    from dobriy.config import REF_REWARD_DAYS, REF_TRIAL_BONUS_DAYS

    newbie = Chatter(panel, bot, 4242)
    await newbie.start([f"ref{A}"])
    await Chatter(panel, bot, 4243).start([f"ref{A}"])
    await Chatter(panel, bot, A).start([f"ref{A}"])
    assert (await repo.referral(4242)).referrer_id == A and await repo.referral(A) is None
    assert not await repo.add_referral(4242, B)
    tenant = await repo.create_tenant(4242, [])
    assert (await repo.access(tenant)).days_left == TRIAL_DAYS + REF_TRIAL_BONUS_DAYS
    before = (await repo.tenant(ta)).paid_until
    update, _ = paid(4242, tenant, "m6", "ref-pay-1")
    await billing.successful_payment(update, ctx)
    assert abs((await repo.tenant(ta)).paid_until - before - REF_REWARD_DAYS * DAY) < 5
    update, _ = paid(4242, tenant, "m6", "ref-pay-2")
    await billing.successful_payment(update, ctx)
    assert abs((await repo.tenant(ta)).paid_until - before - REF_REWARD_DAYS * DAY) < 5
    assert await repo.referral_counts(A) == (2, 1)
    text, _ = await panel.render(bot, ta, "ru", "rf")
    assert f"start=ref{A}" in text and t("ru", "rf_stats", invited=2, paid=1, days=REF_REWARD_DAYS) in text
    print("OK referrals: longer trial for the invited streamer, 30 days for the inviter after the first payment, once")


async def check_analytics(repo, bot, panel, ta):
    a = Chatter(panel, bot, A)
    text, _ = await a.press(f"t{ta}:st:30")
    assert t("ru", "st_channel") in text and t("ru", "st_chat") in text
    await a.press(f"t{ta}:chart:ch:30")
    await a.press(f"t{ta}:chart:gr:7")
    assert count(bot, "photo", A) == 2
    retention = await repo.retention(ta, None)
    assert retention["joined"] >= retention["left"] >= retention["left_1d"]
    assert len((await repo.daily(ta, ("join",), 30))["join"]) == 30 and len(await repo.hourly("joins", ta, 30)) == 24
    print("OK analytics: conversion, retention, activation, best hours and days, charts sent as pictures")


async def check_streams(repo, bot, panel, streams, watcher, fake, ta):
    from datetime import datetime

    from dobriy.config import TIMEZONE

    assert parse_twitch("https://www.twitch.tv/Dobriy_15") == "dobriy_15" and parse_twitch("bad name!") is None
    assert parse_kick("kick.com/dobriy") == "dobriy"
    assert parse_youtube("https://youtube.com/@dobriy") == ("handle", "dobriy")
    assert parse_youtube("https://www.youtube.com/channel/UC" + "b" * 22) == ("id", "UC" + "b" * 22)
    assert parse_schedule("Пн 20:00 Катаем") == (0, "20:00", "Катаем") and parse_schedule("Fri 9:05") == (
        4,
        "09:05",
        "",
    )
    assert parse_schedule("Mittwoch 18.30 Talk") == (2, "18:30", "Talk") and parse_schedule("пн 25:00") is None

    a = Chatter(panel, bot, A)
    text, _ = await a.press(f"t{ta}:pf")
    assert t("ru", "pf_title") in text
    await a.press(f"t{ta}:pfask:pf_twitch")
    assert await a.post(streams, "twitch.tv/missing") == t("ru", "pf_not_found", platform="Twitch")
    await a.post(streams, "https://twitch.tv/Dobriy")
    await a.press(f"t{ta}:pfask:pf_kick")
    await a.post(streams, "kick.com/dobriy")
    await a.press(f"t{ta}:pfask:pf_youtube")
    await a.post(streams, "youtube.com/@dobriy")
    await a.press(f"t{ta}:pfask:pf_link")
    await a.post(streams, "VK Video | https://live.vkvideo.ru/dobriy")
    accounts = {acc.platform: acc for acc in await repo.platforms_of(ta)}
    assert set(accounts) == {"twitch", "kick", "youtube"} and accounts["twitch"].external_id == "tw-dobriy"
    print("OK platforms: Twitch, Kick and YouTube linked by link or name, unknown channels rejected")

    await watcher.check_live(bot)
    assert not count(bot, "live_photo", C1)
    fake.twitch_live["tw-dobriy"] = {"title": "Ranked night", "viewers": 120}
    await watcher.check_live(bot)
    photos = [c for c in bot.calls if c[0] == "live_photo"]
    assert {c[1] for c in photos} == {C1, G1} and "https://twitch.tv/dobriy" in photos[0][3]
    assert "https://live.vkvideo.ru/dobriy" in photos[0][3] and count(bot, "pin", G1) >= 1
    session = await repo.latest_session(ta)
    assert session.platforms == "twitch" and session.channel_message_id and session.ended_at is None
    fake.kick_live["dobriy"] = {"title": "Ranked night", "viewers": 50}
    fake.twitch_live["tw-dobriy"]["viewers"] = 300
    await watcher.check_live(bot)
    session = await repo.latest_session(ta)
    assert session.platforms == "twitch,kick" and session.peak_viewers == 300
    assert any(c[0] == "markup" and "https://kick.com/dobriy" in c[3] for c in bot.calls)
    assert len([c for c in bot.calls if c[0] == "live_photo"]) == 2
    del fake.twitch_live["tw-dobriy"]
    await watcher.check_live(bot)
    await watcher.check_live(bot)
    assert (await repo.latest_session(ta)).ended_at is None
    del fake.kick_live["dobriy"]
    await watcher.check_live(bot)
    assert (await repo.latest_session(ta)).ended_at is None
    fake.archive_created = datetime.fromtimestamp(time.time(), TIMEZONE).isoformat()
    await watcher.check_live(bot)
    ended = await repo.latest_session(ta)
    assert ended.ended_at and ended.vod_url == "https://www.twitch.tv/videos/1"
    captions = [c for c in bot.calls if c[0] == "caption"]
    assert len(captions) == 2 and "https://www.twitch.tv/videos/1" in captions[0][4]
    assert count(bot, "unpin", G1) == 1
    print("OK live announcement: all live platforms, pinned, merged for multistream, recording link at the end")

    before = len([c for c in bot.calls if c[0] == "live_photo"])
    fake.youtube_feed = ["new1", "old1", "old2"]
    fake.youtube_videos["new1"] = youtube_video("new1")
    await watcher.check_live(bot)
    uploads = [c for c in bot.calls if c[0] == "live_photo"][before:]
    assert len(uploads) == 1 and uploads[0][1] == C1 and uploads[0][3] == ("https://www.youtube.com/watch?v=new1",)
    await watcher.check_live(bot)
    assert len([c for c in bot.calls if c[0] == "live_photo"]) == before + 1
    fake.youtube_feed = ["live1", "new1", "old1"]
    fake.youtube_videos["live1"] = youtube_video("live1", "live", live=True)
    await watcher.check_live(bot)
    youtube = next(acc for acc in await repo.platforms_of(ta) if acc.platform == "youtube")
    assert youtube.live and youtube.stream_id == "live1"
    fake.youtube_videos["live1"] = youtube_video("live1", "none", live=True)
    await watcher.check_live(bot)
    await watcher.check_live(bot)
    assert (await repo.latest_session(ta)).vod_url == "https://www.youtube.com/watch?v=live1"
    print("OK YouTube: new videos posted once, live streams detected, the recording becomes the stream link")

    await a.press(f"t{ta}:pfask:sc_add")
    assert await a.post(streams, "someday") == t("ru", "sc_bad")
    await a.post(streams, "Пн 20:00 Ranked\nСр 18:30 Chat")
    monday = datetime(2027, 1, 4, 12, 30, tzinfo=TIMEZONE)
    before = len(bot.sent)
    assert await watcher.schedule_notices(bot, monday) == 1
    assert await watcher.schedule_notices(bot, monday) == 0
    assert await watcher.schedule_notices(bot, monday.replace(hour=19, minute=50)) == 1
    assert await watcher.schedule_notices(bot, monday.replace(hour=19, minute=55)) == 0
    assert all(m.chat_id == C1 for m in bot.sent[before:])
    fake.segments = [{"start_time": datetime.fromtimestamp(time.time() + 86400, TIMEZONE).isoformat(), "title": "Tw"}]
    await a.press(f"t{ta}:scimp")
    assert any(entry.source == "twitch" for entry in await repo.schedule_of(ta))
    await a.press(f"t{ta}:scpub")
    assert t("es", "sched_week_title") in bot.sent[-1].text
    fake.clips = [{"id": "c1", "url": "https://clips.twitch.tv/c1", "title": "Wow", "view_count": 99}]
    assert await watcher.clips_digest(bot, monday) == 1 and await watcher.clips_digest(bot, monday) == 0
    assert "https://clips.twitch.tv/c1" in bot.sent[-1].text
    text, _ = await a.press(f"t{ta}:ss")
    assert t("ru", "ss_title") in text and "Twitch+Kick" in text
    print("OK schedule: today post and 15-minute reminder once each, Twitch import, weekly post, clips of the week")


async def check_vip(repo, bot, panel, vip, fake, ta):
    vip_module.POLL_MIN = 0.01
    text, _ = await panel.render(bot, ta, "ru", "vp")
    assert t("ru", "vp_no_chat") in text
    a = Chatter(panel, bot, A)
    await a.press(f"t{ta}:vpsel")
    assert vip.pending_tenant(a.user_data) == ta
    vip_chat = -3001
    await vip.attach(bot, A, ta, vip_chat, "VIP lounge")
    assert (await repo.chats_of(ta))["vip"].chat_id == vip_chat
    text, _ = await panel.render(bot, ta, "ru", "vp")
    assert f"start=vip{ta}" in text
    viewer = Chatter(panel, bot, 6001)
    await viewer.start([f"vip{ta}"])
    assert "ABCD1234" in viewer.replies[-1]
    await asyncio.wait_for(asyncio.gather(*vip.waiting.values()), 5)
    member = await repo.vip_member(ta, 6001)
    assert member.status == "denied" and member.access_token != "viewer" and member.twitch_id == "viewer-id"
    fake.subscribers.add("viewer-id")
    fake.device_polls = 0
    await viewer.start([f"vip{ta}"])
    await asyncio.sleep(0)
    if vip.waiting:
        await asyncio.wait_for(asyncio.gather(*vip.waiting.values()), 5)
    assert (await repo.vip_member(ta, 6001)).status == "active"
    assert ("invite", vip_chat, 1) in bot.calls
    assert any(m.chat_id == 6001 and m.markup and "invite" in str(m.markup.to_dict()) for m in bot.sent)
    await vip.handle_member_update(joined(vip_chat, 6001), NS(bot=bot))
    await vip.handle_member_update(joined(vip_chat, 6002), NS(bot=bot))
    assert not count(bot, "ban", vip_chat, 6001) and count(bot, "ban", vip_chat, 6002) == 1
    await repo.save_vip(ta, 6001, checked_at=0, expires_at=0)
    fake.subscribers.clear()
    assert await vip.recheck(bot) == 1
    assert count(bot, "ban", vip_chat, 6001) == 1 and (await repo.vip_member(ta, 6001)).status == "removed"
    print("OK subscriber chat: Twitch sign-in, sub check, one-time invite, strangers and expired subs removed")


async def check_giveaways(repo, bot, panel, giveaways, ta):
    a = Chatter(panel, bot, A)
    await a.press(f"t{ta}:gwnew")
    await a.post(giveaways, "Steam gift card")
    giveaway = (await repo.giveaways_of(ta, ("draft",)))[0]
    assert giveaway.require_member == 1
    await a.press(f"t{ta}:gwwin:{giveaway.id}:3")
    await a.press(f"t{ta}:gwdur:{giveaway.id}:1h")
    await a.press(f"t{ta}:gwpub:{giveaway.id}")
    giveaway = await repo.giveaway(giveaway.id)
    assert giveaway.status == "active" and giveaway.chat_id == C1 and giveaway.winners == 3
    assert abs(giveaway.ends_at - time.time() - 3600) < 10

    async def enter(user_id):
        answers = []

        async def answer(text=None, show_alert=False):
            answers.append(text)

        query = NS(from_user=User(user_id, f"Fan{user_id}", False), data=f"gwj:{giveaway.id}", answer=answer)
        await giveaways.enter(NS(callback_query=query), NS(bot=bot))
        return answers[-1]

    lang = await repo.setting(ta, "lang")
    assert await enter(7001) == t(lang, "gw_joined") and await enter(7001) == t(lang, "gw_already")
    await enter(7002)
    bot.outsiders.add(7003)
    assert await enter(7003) == t(lang, "gw_need_member")
    bot.outsiders.add(7002)
    await giveaways.refresh_counter(bot, giveaway.id, force=True)
    assert await repo.entry_count(giveaway.id) == 2
    winners = await giveaways.finish(bot, giveaway.id)
    assert [w.user_id for w in winners] == [7001] and (await repo.giveaway(giveaway.id)).status == "finished"
    assert any(m.chat_id == A and "Steam gift card" in m.text for m in bot.sent)
    assert await enter(7004) == t(lang, "gw_closed")
    await a.press(f"t{ta}:gwnew")
    await a.post(giveaways, "Second prize")
    second = (await repo.giveaways_of(ta, ("draft",)))[0]
    await a.press(f"t{ta}:gwpub:{second.id}")
    await a.press(f"t{ta}:gwcan:{second.id}")
    assert (await repo.giveaway(second.id)).status == "canceled"
    bot.outsiders.clear()
    print("OK giveaways: publish with conditions, one entry per person, fair draw with recheck, results and cancel")


def member_change(chat_id, user_id, join, link=None):
    user = User(user_id, f"m{user_id}", False)
    old, new = (
        (ChatMemberLeft(user), ChatMemberMember(user)) if join else (ChatMemberMember(user), ChatMemberLeft(user))
    )
    invite = NS(invite_link=link) if link else None
    return NS(
        chat_member=NS(
            chat=NS(id=chat_id), from_user=user, old_chat_member=old, new_chat_member=new, invite_link=invite
        )
    )


def urls(markup):
    return [b.url for row in markup.inline_keyboard for b in row] if markup else []


async def check_links(repo, bot, ctx, panel, joins, links, ta):
    a = Chatter(panel, bot, A)
    text, _ = await a.press(f"t{ta}:lk")
    assert t("ru", "lk_none") in text
    await a.press(f"t{ta}:lknew")
    assert await a.post(links, "x" * 40) == t("ru", "lk_bad", max=32)
    await a.post(links, "Promo @news | 1 000")
    link = (await repo.invite_links(ta, "track"))[0]
    assert link.name == "Promo @news" and link.cost == 1000 and ("track_link", C1, "Promo @news") in bot.calls
    await repo.set_setting(ta, "lead_button", "1")
    invite = NS(invite_link=link.link)
    for uid in (9101, 9102, 9103):
        request = NS(chat=NS(id=C1), from_user=NS(id=uid, username="u"), invite_link=invite)
        await joins.handle_join_request(NS(chat_join_request=request), ctx)
    welcome = [m for m in bot.sent if m.chat_id == 9101][-1]
    assert f"https://t.me/DobriyManagerBot?start=s{ta}_{link.id}" in urls(welcome.markup)
    await joins.handle_member_update(member_change(C1, 9101, True, link.link), ctx)
    await joins.handle_member_update(member_change(C1, 9102, True), ctx)
    await joins.handle_member_update(member_change(C1, 9102, False), ctx)
    stats = await repo.link_stats(link.id)
    assert (stats["requested"], stats["joined"], stats["left"], stats["active"]) == (3, 2, 1, 1)
    text, _ = await a.press(f"t{ta}:lv:{link.id}")
    assert t("ru", "lk_cpa", cost="500") in text and t("ru", "lk_cpa_active", cost="1 000") in text
    await a.press(f"t{ta}:lkcost:{link.id}")
    await a.post(links, "1500")
    assert (await repo.invite_link(link.id)).cost == 1500
    await a.press(f"t{ta}:lknew")
    await a.post(links, "Second")
    second = (await repo.invite_links(ta, "track"))[0]
    await a.press(f"t{ta}:lkdel:{second.id}")
    assert ("revoke", C1, second.link) in bot.calls and len(await repo.invite_links(ta, "track")) == 1
    await repo.set_setting(ta, "lead_button", "0")
    print("OK sources: tracked invite links per ad, requests, joins, leaves, cost per subscriber, revoke")


async def check_paid(repo, bot, panel, paid_access, ta):
    a = Chatter(panel, bot, A)
    text, _ = await a.press(f"t{ta}:pd")
    assert t("ru", "pd_no_chat") in text
    await a.press(f"t{ta}:pdnew")
    assert a.answers[-1] == t("ru", "pd_no_chat")
    await a.press(f"t{ta}:pdsel")
    assert paid_access.pending_tenant(a.user_data) == ta and bot.sent[-1].text == t("ru", "pd_pick")
    await paid_access.attach(bot, A, ta, P1, "VIP club")
    assert (await repo.chats_of(ta))["paid"].chat_id == P1
    await a.press(f"t{ta}:pdnew")
    assert await a.post(paid_access, "0") == t("ru", "pd_bad_price", max="10 000")
    await a.post(paid_access, "250 | Месяц")
    link = (await repo.invite_links(ta, "paid"))[0]
    assert ("paid_link", P1, 2592000, 250, "Месяц") in bot.calls and link.price == 250
    for uid in (9201, 9202):
        await paid_access.handle_member_update(member_change(P1, uid, True, link.link), NS(bot=bot))
    await paid_access.handle_member_update(member_change(P1, 9202, False), NS(bot=bot))
    text, _ = await a.press(f"t{ta}:pd")
    assert t("ru", "pd_active", n="1") in text and t("ru", "pd_recent", n="2", stars="500") in text
    print("OK paid access: private channel, Stars subscription links, subscribers and income counted")


async def check_audience(repo, bot, panel, audience, ta):
    a = Chatter(panel, bot, A)
    await a.press(f"t{ta}:fnnew")
    await a.post(audience, "Gift")
    await a.press(f"t{ta}:fnnew")
    await a.post(audience, "Day two")
    gift, second = await repo.steps_of(ta)
    assert (gift.delay, second.delay) == (0, 3600)
    await a.press(f"t{ta}:fsdly:{second.id}")
    assert (await repo.step(second.id)).delay == 86400
    link = (await repo.invite_links(ta, "track"))[0]
    s1, s2 = Chatter(panel, bot, 9301), Chatter(panel, bot, 9302)
    await s1.start([f"s{ta}_{link.id}"])
    alang = await repo.setting(ta, "lang")
    assert s1.replies[-1] == t(alang, "au_hello", title="Title -1001")
    assert ("copy", 9301, A, gift.source_message_id, None) in bot.calls
    await s2.start([f"s{ta}"])
    assert (await repo.subscriber(ta, 9301)).link_id == link.id and (await repo.subscriber(ta, 9302)).link_id is None
    assert await audience.run_funnels(bot) == 0
    assert await audience.run_funnels(bot, time.time() + 86400 + 60) == 2
    assert await audience.run_funnels(bot, time.time() + 86400 + 120) == 0
    print("OK auto-funnel: gift right after subscribing, next steps on their timers, each only once")

    await a.press(f"t{ta}:bcnew")
    await a.post(audience, "Big news")
    item = (await repo.broadcasts_of(ta))[0]
    await a.press(f"t{ta}:bcaud:{item.id}")
    assert (await repo.broadcast(item.id)).audience == "7"
    await a.press(f"t{ta}:bcaud:{item.id}")
    await a.press(f"t{ta}:bcaud:{item.id}")
    assert (await repo.broadcast(item.id)).audience == f"l{link.id}"
    assert await repo.audience_count(ta, f"l{link.id}") == 1
    await a.press(f"t{ta}:bcaud:{item.id}")
    bot.forbidden.add(9302)
    await a.press(f"t{ta}:bcnow:{item.id}")
    assert a.answers[-1] == t("ru", "bc_started", n="2")
    for _ in range(3):
        await audience.run_broadcasts(bot)
    done = await repo.broadcast(item.id)
    assert (done.status, done.sent, done.failed) == ("done", 1, 1)
    assert (await repo.subscriber(ta, 9302)).status == "blocked"
    assert bot.sent[-1].chat_id == A and bot.sent[-1].text == t(
        "ru", "bc_done_notice", id=item.id, sent="1", failed="1"
    )
    bot.forbidden.discard(9302)
    await audience.stop(s1._update("/stop"), s1.ctx())
    assert s1.replies[-1] == t("ru", "au_stopped") and await repo.audience_count(ta) == 0
    await s1.start([f"s{ta}"])
    assert await repo.audience_count(ta) == 1
    print("OK broadcasts: segments by date and source, send with progress, blocked users marked, /stop works")


async def check_suggestions(repo, bot, panel, suggestions, ta):
    a = Chatter(panel, bot, A)
    alang = await repo.setting(ta, "lang")
    user = Chatter(panel, bot, 9401)
    await user.start([f"sg{ta}"])
    assert user.replies[-1] == t(alang, "sg_closed")
    await a.press(f"t{ta}:tg:suggest:sg")
    assert await repo.enabled(ta, "suggest")
    await user.start([f"sg{ta}"])
    assert user.replies[-1] == t(alang, "sg_prompt", title="Title -1001")
    assert await user.post(suggestions, "Fresh news") == t(alang, "sg_sent")
    item = (await repo.suggestion_counts(ta))["pending"]
    assert item == 1
    decision = [m for m in bot.sent if m.chat_id == A and m.markup and "sgd:" in str(m.markup.to_dict())][-1]
    data = decision.markup.inline_keyboard[0][0].callback_data

    async def decide(user_id, data):
        answers = []

        async def answer(text=None, show_alert=False):
            answers.append(text)

        async def edit(text, **kw):
            answers.append(("edit", text))

        query = NS(from_user=User(user_id, "x", False), data=data, answer=answer, edit_message_text=edit)
        await suggestions.decide(NS(callback_query=query), NS(bot=bot))
        return answers

    assert (await decide(9999, data))[0] == t("en", "no_access")
    await decide(A, data)
    suggestion_id = int(data.split(":")[1])
    source = await repo.suggestion(suggestion_id)
    assert source.status == "published" and ("copy", C1, 9401, source.message_id, None) in bot.calls
    assert any(m.chat_id == 9401 and m.text == t(alang, "sg_author_published", title="Title -1001") for m in bot.sent)
    assert (await decide(A, data))[0] == t("ru", "sg_already")
    spammer = Chatter(panel, bot, 9402)
    await spammer.start([f"sg{ta}"])
    await spammer.post(suggestions, "spam")
    ban = [m for m in bot.sent if m.chat_id == A and m.markup and "sgd:" in str(m.markup.to_dict())][-1]
    await decide(A, ban.markup.inline_keyboard[1][0].callback_data)
    await spammer.start([f"sg{ta}"])
    assert spammer.replies[-1] == t(alang, "sg_closed")
    await a.press(f"t{ta}:sgpost")
    assert bot.sent[-1].chat_id == C1 and f"start=sg{ta}" in urls(bot.sent[-1].markup)[0]
    print("OK suggested posts: link for subscribers, review in DM, publish, decline, block, author notified")


async def check_feeds(repo, bot, panel, feeds, news, ta):
    a = Chatter(panel, bot, A)
    await a.press(f"t{ta}:rsnew")
    assert await a.post(feeds, "ftp://x") == t("ru", "rs_bad")
    assert await a.post(feeds, "https://internal.example/feed") == t("ru", "rs_failed")
    await a.post(feeds, "http://news.example.com/old")
    feed = (await repo.feeds_of(ta))[0]
    assert feed.title == "Example News" and a.replies[-1].startswith(t("ru", "rs_added", title="Example News"))
    assert await feeds.check(bot, feed) == 0
    news.items.insert(0, ("a3", "Third &amp; story", "Body <b>bold</b>"))
    before = len(bot.sent)
    assert await feeds.check(bot, await repo.feed(feed.id)) == 1
    post = bot.sent[before]
    assert post.chat_id == C1 and post.text.startswith("<b>Third &amp; story</b>")
    assert urls(post.markup) == ["https://news.example.com/a3"]
    assert await feeds.check(bot, await repo.feed(feed.id)) == 0
    news.fail = True
    await feeds.check(bot, await repo.feed(feed.id))
    assert (await repo.feed(feed.id)).failures == 1
    news.fail = False
    print("OK RSS: only public feeds, redirects followed, new items posted once with a Read button")


async def check_team(repo, bot, panel, team, ta):
    a = Chatter(panel, bot, A)
    await a.press(f"t{ta}:tminv:editor")
    token = (await repo.json_setting(ta, "team_invites"))[-1]["token"]
    assert f"start=tm{ta}_{token}" in a.screen[0]
    editor = Chatter(panel, bot, 303)
    await editor.start([f"tm{ta}_{token}"])
    assert editor.replies[0] == t("ru", "tm_joined", title="Title -1001", role=t("ru", "tm_role_editor"))
    assert any(m.chat_id == A and "303" not in m.text and t("ru", "tm_role_editor") in m.text for m in bot.sent)
    other = Chatter(panel, bot, 304)
    await other.start([f"tm{ta}_{token}"])
    assert other.replies[-1] == t("ru", "tm_invite_invalid")
    await editor.press("lang:ru")
    labels = [b.text for b in editor.buttons()]
    assert (
        t("ru", "btn_posts") in labels
        and t("ru", "btn_subscription") not in labels
        and t("ru", "btn_paid") not in labels
    )
    text, _ = await editor.press(f"t{ta}:po")
    assert t("ru", "po_title") in text
    await editor.press(f"t{ta}:sub")
    assert editor.answers[-1] == t("ru", "no_access")
    await editor.press(f"t{ta}:tg:bot_enabled")
    assert editor.answers[-1] == t("ru", "no_access") and await repo.enabled(ta, "bot_enabled")
    await a.press(f"t{ta}:tminv:moderator")
    token = (await repo.json_setting(ta, "team_invites"))[-1]["token"]
    moderator = Chatter(panel, bot, 404)
    await moderator.start([f"tm{ta}_{token}"])
    await moderator.press(f"t{ta}:md:1")
    assert t("en", "md_title") in moderator.screen[0]
    await moderator.press(f"t{ta}:po")
    assert moderator.answers[-1] == t("en", "no_access")
    captcha = await repo.enabled(ta, "captcha")
    await moderator.press(f"t{ta}:tg:captcha")
    assert await repo.enabled(ta, "captcha") != captcha
    await moderator.press(f"t{ta}:tg:captcha")
    text, _ = await moderator.press(f"t{ta}:set")
    labels = [b.text for b in moderator.buttons()]
    assert not any(t("en", "tg_auto_approve") in label for label in labels)
    assert any(t("en", "tg_captcha") in label for label in labels)
    assert {row.user_id for row in await repo.team_of(ta)} == {303, 404}
    await a.press(f"t{ta}:tmdel:303")
    await editor.press(f"t{ta}:m")
    assert editor.answers[-1] == t("ru", "no_access")
    await a.press(f"t{ta}:tmdel:404")
    print("OK team: one-time invites, editor and moderator see only their sections, owner can remove them")


async def check_repeat_posts(repo, bot, panel, posts, ta):
    cleaned = []

    async def cleaner(bot_, chat_id, message_id, delete_at):
        cleaned.append((chat_id, round(delete_at - time.time())))

    posts.cleaner = cleaner
    a = Chatter(panel, bot, A)
    await a.press(f"t{ta}:ponew")
    await a.post(posts, "Daily tip")
    post = (await repo.posts_of(ta, ("draft",)))[0]
    await a.press(f"t{ta}:prep:{post.id}")
    await a.press(f"t{ta}:pdla:{post.id}")
    fresh = await repo.post(post.id)
    assert (fresh.repeat, fresh.delete_after) == ("1d", 3600)
    await a.press(f"t{ta}:pnow:{post.id}")
    fresh = await repo.post(post.id)
    assert fresh.status == "scheduled" and 86000 < fresh.send_at - time.time() <= 86400
    assert set(cleaned) == {(C1, 3600), (G1, 3600)}
    await repo.update_post(post.id, send_at=time.time() - 5)
    before = len(bot.sent)
    await posts.publish_due(bot)
    fresh = await repo.post(post.id)
    assert fresh.status == "scheduled" and fresh.send_at > time.time() + 86000
    assert not any(m.chat_id == A for m in bot.sent[before:])
    await a.press(f"t{ta}:pcan:{post.id}")
    posts.cleaner = None
    print("OK posts repeat daily or weekly and delete themselves after the chosen time")


async def check_bulk_approve(repo, bot, ctx, panel, joins, ta):
    a = Chatter(panel, bot, A)
    for channel_id, user_id in await repo.waiting_batch(ta, 1000):
        await repo.remove_waiting(channel_id, user_id)
    await a.press(f"t{ta}:apall")
    assert a.answers[-1] == t("ru", "bulk_none")

    async def request(uid):
        req = NS(chat=NS(id=C1), from_user=NS(id=uid, username=f"u{uid}"), invite_link=None)
        await joins.handle_join_request(NS(chat_join_request=req), ctx)

    await repo.set_setting(ta, "bot_enabled", "0")
    for uid in (9501, 9502, 9503):
        await request(uid)
    assert await repo.waiting_count(ta) == 3 and not any(c[:3] == ("approve", C1, 9501) for c in bot.calls)
    await repo.set_setting(ta, "auto_approve", "0")
    await repo.set_setting(ta, "bot_enabled", "1")
    await request(9504)
    await joins.handle_member_update(member_change(C1, 9504, True), ctx)
    await request(9505)
    assert await repo.waiting_count(ta) == 4
    text, _ = await a.press(f"t{ta}:m")
    assert t("ru", "ch_waiting", n="4") in text and t("ru", "btn_approve_all", n="4") in [b.text for b in a.buttons()]
    bot.gone.add(9502)
    await a.press(f"t{ta}:apall")
    assert a.answers[-1] == t("ru", "bulk_started", n="4", minutes=1)
    tasks = list(joins.bulk.values())
    await a.press(f"t{ta}:apall")
    assert a.answers[-1] == t("ru", "bulk_running")
    await asyncio.gather(*tasks)
    approved = {c[2] for c in bot.calls if c[0] == "approve" and c[1] == C1}
    assert {9501, 9503, 9505} <= approved and 9502 not in approved and await repo.waiting_count(ta) == 0
    assert bot.sent[-1].chat_id == A and bot.sent[-1].text == t("ru", "bulk_done", approved=3, gone=1, failed=0)
    bot.gone.clear()
    await repo.set_setting(ta, "auto_approve", "1")
    print("OK approve all: requests that arrived while paused or in manual mode are approved with one tap")


def check_locales() -> None:
    reference = _catalogs["en"]
    for lang, catalog in _catalogs.items():
        assert set(catalog) == set(reference), (lang, set(catalog) ^ set(reference))
        for key, value in catalog.items():
            if not key.startswith("_"):
                assert sorted(re.findall(r"\{(\w+)\}", value)) == sorted(re.findall(r"\{(\w+)\}", reference[key])), (
                    lang,
                    key,
                )
        assert len(catalog["rules_default"]) <= 200, lang
        assert len(catalog["bot_description"]) <= 512 and len(catalog["bot_short_description"]) <= 120, lang
        assert all(1 <= len(catalog[f"cmd_{name}"]) <= 256 for name in ("start", "stats", "cancel")), lang
        assert catalog["_stopwords"], lang
    print(f"OK locales: {len(_catalogs)} languages, {len(reference)} keys each, placeholders match")


class ProfileBot:
    def __init__(self) -> None:
        self.store: dict = {}
        self.writes = 0

    async def get_my_description(self, language_code=None):
        return NS(description=self.store.get(("d", language_code), ""))

    async def get_my_short_description(self, language_code=None):
        return NS(short_description=self.store.get(("s", language_code), ""))

    async def get_my_commands(self, scope=None, language_code=None):
        return self.store.get(("c", language_code), [])

    async def set_my_description(self, description, language_code=None):
        self.store[("d", language_code)] = description
        self.writes += 1

    async def set_my_short_description(self, short_description, language_code=None):
        self.store[("s", language_code)] = short_description
        self.writes += 1

    async def set_my_commands(self, commands, scope=None, language_code=None):
        self.store[("c", language_code)] = list(commands)
        self.writes += 1


async def check_profile() -> None:
    bot = ProfileBot()
    await publish_profile(bot)
    assert bot.writes == 3 * (len(_catalogs) + 1), bot.writes
    assert "Dobriy Manager" in bot.store[("d", None)]
    assert bot.store[("c", "ru")][0].description == _catalogs["ru"]["cmd_start"]
    first = bot.writes
    await publish_profile(bot)
    assert bot.writes == first, "unchanged profile must not be sent again"
    print(f"OK bot profile: description, short description and commands in {len(_catalogs)} languages, no resend")


if __name__ == "__main__":
    check_locales()
    asyncio.run(check_profile())
    jr_module.APPROVE_RETRY_SECONDS = 0.01
    for url in sys.argv[1:] or [f"sqlite+aiosqlite:///{os.environ['DATA_DIR']}/test.db"]:
        print(f"--- {url.split(':')[0]}")
        migrate.upgrade(url)
        asyncio.run(main(url))
