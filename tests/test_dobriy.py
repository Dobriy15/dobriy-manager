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
os.environ.setdefault("OWNER_IDS", "")
os.environ.setdefault("METRICS_PORT", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from telegram import (
    Chat,
    ChatMemberAdministrator,
    ChatMemberLeft,
    ChatMemberMember,
    Message,
    MessageEntity,
    MessageOriginChannel,
    User,
)
from telegram.error import Forbidden

from dobriy import db, migrate
from dobriy import join_requests as jr_module
from dobriy.config import LANGUAGES
from dobriy.i18n import _catalogs, t
from dobriy.join_requests import JoinRequests
from dobriy.moderation import Moderator
from dobriy.panel import Panel
from dobriy.profile import publish_profile
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.welcome import GroupWelcome

EMOJI_RE = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\ufe0f]")
BOT_USER = User(999, "Dobriy Manager", True, username="DobriyManagerBot")
A, B = 101, 202
C1, G1, C2, G2 = -1001, -1002, -2001, -2002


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

    async def get_chat(self, chat_id):
        return NS(linked_chat_id=self.linked.get(chat_id), title=f"chat{chat_id}")

    async def get_chat_member(self, chat_id, user_id):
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

    async def restrict_chat_member(self, chat_id, user_id, permissions, until_date):
        self.calls.append(("mute", chat_id, user_id, until_date - int(time.time())))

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

    async def edit_message_text(self, chat_id, message_id, text, parse_mode=None, reply_markup=None):
        self.calls.append(("edit", chat_id, message_id, text))

    async def approve_chat_join_request(self, chat_id, user_id):
        self.calls.append(("approve", chat_id, user_id))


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

    def ctx(self):
        return NS(bot=self.bot, user_data=self.user_data, args=[])

    def _update(self, text=None, video=None):
        message = NS(text=text, video_note=NS(file_id=video) if video else None, reply_text=self._reply)
        return NS(effective_user=User(self.user_id, "S", False, language_code="ru"), message=message)

    async def _reply(self, text, parse_mode=None, reply_markup=None, **kw):
        self.replies.append(text)
        self.screen = (text, reply_markup)

    async def start(self):
        await self.panel.start(self._update("/start"), self.ctx())
        return self.screen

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
    panel = Panel(repo, tenants, moderator)
    a, b = Chatter(panel, bot, A), Chatter(panel, bot, B)

    text, kb = await a.start()
    assert [btn.callback_data for row in kb.inline_keyboard for btn in row] == [f"lang:{c}" for c in LANGUAGES]
    text, kb = await a.press("lang:ru")
    assert text == t("ru", "onboard_text")
    add = a.data_for(t("ru", "btn_add_channel"))
    assert add == "https://t.me/DobriyManagerBot?startchannel&admin=invite_users"
    assert a.data_for(t("ru", "btn_add_group")).endswith(
        "startgroup&admin=delete_messages+restrict_members+invite_users"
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

    screens = [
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

    await repo.close()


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
