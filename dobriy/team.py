import contextlib
import logging
import secrets
import time
from html import escape

from telegram import Bot, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import TEAM_INVITE_SECONDS, TEAM_MAX
from dobriy.i18n import t
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button

logger = logging.getLogger("dobriy")

ROLES = ("editor", "moderator")


def invite_url(bot: Bot, tenant_id: int, token: str) -> str:
    return f"https://t.me/{bot.username}?start=tm{tenant_id}_{token}"


class Team:
    LEVEL = 3
    ACTIONS = ("tminv", "tmdel", "tmcan")
    SCREENS = ("tm",)
    FIELDS = ()

    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants

    async def _invites(self, tenant_id: int) -> list[dict]:
        now = time.time()
        return [item for item in await self.repo.json_setting(tenant_id, "team_invites") if item["until"] > now]

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        if name == "tminv" and arg in ROLES:
            if len(await self.repo.team_of(tenant_id)) >= TEAM_MAX:
                return t(lang, "tm_full", max=TEAM_MAX), "tm"
            invites = (await self._invites(tenant_id))[-2:]
            invites.append(
                {"token": secrets.token_urlsafe(12), "role": arg, "until": time.time() + TEAM_INVITE_SECONDS}
            )
            await self.repo.set_json_setting(tenant_id, "team_invites", invites)
            return t(lang, "tm_invite_ready"), "tm"
        if name == "tmcan":
            await self.repo.set_json_setting(tenant_id, "team_invites", [])
            return t(lang, "tm_invites_canceled"), "tm"
        if name == "tmdel" and arg.isdigit():
            await self.repo.remove_member(tenant_id, int(arg))
            return t(lang, "tm_removed"), "tm"
        return "", "tm"

    async def accept(self, update: Update, context: ContextTypes.DEFAULT_TYPE, payload: str) -> bool:
        user = update.effective_user
        tenant_part, _, token = payload.partition("_")
        lang = await self.tenants.lang_of(user.id, user.language_code)
        tenant_id = int(tenant_part) if tenant_part.isdigit() else 0
        owner = await self.repo.owner_of(tenant_id) if tenant_id else None
        invites = await self._invites(tenant_id) if owner else []
        invite = next((item for item in invites if secrets.compare_digest(item["token"], token)), None)
        if invite is None:
            await update.message.reply_text(t(lang, "tm_invite_invalid"))
            return False
        if user.id == owner:
            return True
        if len(await self.repo.team_of(tenant_id)) >= TEAM_MAX:
            await update.message.reply_text(t(lang, "tm_full", max=TEAM_MAX))
            return False
        await self.repo.add_member(tenant_id, user.id, invite["role"], user.full_name or "")
        await self.repo.set_json_setting(tenant_id, "team_invites", [item for item in invites if item is not invite])
        logger.info(f"TEAM | tenant={tenant_id} | user_id={user.id} | role={invite['role']}")
        chats = await self.repo.chats_of(tenant_id)
        ref = chats.get("channel") or chats.get("group")
        title = escape(ref.title) if ref else "Dobriy Manager"
        await update.message.reply_text(
            t(lang, "tm_joined", title=title, role=t(lang, f"tm_role_{invite['role']}")), parse_mode=ParseMode.HTML
        )
        owner_lang = await self.tenants.lang_of(owner)
        with contextlib.suppress(TelegramError):
            await context.bot.send_message(
                owner,
                t(
                    owner_lang,
                    "tm_owner_notice",
                    name=escape(user.full_name or str(user.id)),
                    role=t(owner_lang, f"tm_role_{invite['role']}"),
                ),
                parse_mode=ParseMode.HTML,
            )
        return True

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        p = f"t{tenant_id}:"
        members = await self.repo.team_of(tenant_id)
        invites = await self._invites(tenant_id)
        lines = [f"<b>{t(lang, 'tm_title')}</b>", "", t(lang, "tm_intro"), ""]
        rows = []
        for member in members:
            role = t(lang, f"tm_role_{member.role}")
            lines.append(t(lang, "tm_line", name=escape(member.name or str(member.user_id)), role=role))
            rows.append(
                [
                    button(
                        t(lang, "btn_tm_remove", name=(member.name or str(member.user_id))[:30]),
                        f"{p}tmdel:{member.user_id}",
                    )
                ]
            )
        if not members:
            lines.append(t(lang, "tm_none"))
        if invites:
            lines += ["", t(lang, "tm_invites")]
            for item in invites:
                lines.append(
                    f"{t(lang, 'tm_role_' + item['role'])}: <code>{invite_url(bot, tenant_id, item['token'])}</code>"
                )
            rows.append([button(t(lang, "btn_tm_cancel"), p + "tmcan")])
        rows.append(
            [
                button(t(lang, "btn_tm_editor"), p + "tminv:editor"),
                button(t(lang, "btn_tm_moderator"), p + "tminv:moderator"),
            ]
        )
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)
