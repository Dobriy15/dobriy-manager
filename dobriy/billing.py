import asyncio
import logging
import time
import uuid
from datetime import datetime
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

from dobriy.config import (
    AFTER_END_DAYS,
    DAY,
    OWNER_IDS,
    PLANS,
    REF_REWARD_DAYS,
    REMIND_DAYS,
    REMIND_INTERVAL,
    SUBSCRIPTION_PERIOD,
    SUPPORT_CONTACT,
    TIMEZONE,
)
from dobriy.i18n import t
from dobriy.metrics import EVENTS
from dobriy.repo import Access, Repo
from dobriy.tenants import Tenants

logger = logging.getLogger("dobriy")

PAYLOAD_PREFIX = "dm"
CURRENCY = "XTR"


def date_text(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, TIMEZONE).strftime("%d.%m.%Y")


def stars(number: int) -> str:
    return f"{number:,}".replace(",", " ")


def parse_payload(payload: str) -> tuple[int, str] | None:
    parts = payload.split(":")
    if len(parts) != 3 or parts[0] != PAYLOAD_PREFIX or not parts[1].isdigit() or parts[2] not in PLANS:
        return None
    return int(parts[1]), parts[2]


def discount(plan: str) -> int:
    monthly = PLANS["m1"]["stars"] * PLANS[plan]["days"] / PLANS["m1"]["days"]
    return round((1 - PLANS[plan]["stars"] / monthly) * 100)


class Billing:
    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants

    async def channel_title(self, tenant_id: int, lang: str) -> str:
        chats = await self.repo.chats_of(tenant_id)
        ref = chats.get("channel") or chats.get("group")
        return ref.title if ref else t(lang, "tenant_untitled", n=tenant_id)

    async def invoice_link(self, bot: Bot, tenant_id: int, plan: str, lang: str) -> str:
        info = PLANS[plan]
        title = t(lang, f"plan_title_{plan}")
        description = t(lang, "invoice_description", title=await self.channel_title(tenant_id, lang))[:255]
        return await bot.create_invoice_link(
            title=title,
            description=description,
            payload=f"{PAYLOAD_PREFIX}:{tenant_id}:{plan}",
            currency=CURRENCY,
            prices=[LabeledPrice(title, info["stars"])],
            subscription_period=SUBSCRIPTION_PERIOD if info["recurring"] else None,
        )

    async def pre_checkout(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.pre_checkout_query
        lang = await self.tenants.lang_of(query.from_user.id, query.from_user.language_code)
        parsed = parse_payload(query.invoice_payload)
        valid = (
            parsed is not None
            and query.currency == CURRENCY
            and query.total_amount == PLANS[parsed[1]]["stars"]
            and await self.repo.tenant(parsed[0]) is not None
        )
        if valid:
            await query.answer(ok=True)
        else:
            logger.warning(f"PAYMENT REJECTED | user_id={query.from_user.id} | payload={query.invoice_payload}")
            await query.answer(ok=False, error_message=t(lang, "payment_invalid"))

    async def successful_payment(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        payment = message.successful_payment
        user = update.effective_user
        parsed = parse_payload(payment.invoice_payload)
        if parsed is None:
            logger.error(
                f"PAYMENT WITH UNKNOWN PAYLOAD | user_id={user.id} | charge={payment.telegram_payment_charge_id}"
            )
            return
        tenant_id, plan = parsed
        recurring = bool(payment.is_recurring)
        payment_id = await self.repo.add_payment(
            tenant_id=tenant_id,
            user_id=user.id,
            charge_id=payment.telegram_payment_charge_id,
            plan=plan,
            stars=payment.total_amount,
            days=PLANS[plan]["days"],
            recurring=int(recurring),
        )
        if payment_id is None:
            return
        EVENTS.labels("payment").inc()
        until = await self._extend_after_payment(context.bot, tenant_id, plan, user.id, payment)
        logger.info(
            f"PAYMENT | tenant={tenant_id} | user_id={user.id} | plan={plan} | stars={payment.total_amount} "
            f"| recurring={recurring} | until={date_text(until)}"
        )
        lang = await self.tenants.lang_of(user.id, user.language_code)
        title = escape(await self.channel_title(tenant_id, lang))
        key = "payment_renewed" if recurring and not payment.is_first_recurring else "payment_done"
        text = t(lang, key, title=title, date=date_text(until))
        keyboard = None
        if await self.tenants.can_manage(user.id, tenant_id):
            keyboard = InlineKeyboardMarkup(
                [[InlineKeyboardButton(t(lang, "btn_open_panel"), callback_data=f"t{tenant_id}:m")]]
            )
        await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        owner_id = await self.repo.owner_of(tenant_id)
        if owner_id and owner_id != user.id:
            await self._notify(context.bot, owner_id, tenant_id, key, title=title, date=date_text(until))
        if owner_id:
            await self.reward_referrer(context.bot, owner_id)

    async def reward_referrer(self, bot: Bot, user_id: int) -> bool:
        referral = await self.repo.referral(user_id)
        if referral is None or referral.rewarded_at is not None:
            return False
        tenants = await self.repo.tenants_of(referral.referrer_id)
        if not tenants:
            return False
        until = await self.gift(tenants[0], REF_REWARD_DAYS, referral.referrer_id, plan="referral")
        await self.repo.mark_referral_rewarded(user_id)
        EVENTS.labels("referral_reward").inc()
        await self._notify(
            bot, referral.referrer_id, tenants[0], "ref_rewarded", days=REF_REWARD_DAYS, date=date_text(until)
        )
        return True

    async def _extend_after_payment(self, bot: Bot, tenant_id: int, plan: str, user_id: int, payment) -> float:
        row = await self.repo.tenant(tenant_id)
        now = time.time()
        if payment.is_recurring:
            expires = float(payment.subscription_expiration_date or now + SUBSCRIPTION_PERIOD)
            until = max(row.paid_until, expires)
            charge_id = row.sub_charge_id
            if payment.is_first_recurring or not charge_id:
                charge_id = payment.telegram_payment_charge_id
            await self.repo.update_tenant(
                tenant_id, paid_until=until, sub_user_id=user_id, sub_charge_id=charge_id, sub_canceled=0, notice=""
            )
            return until
        until = max(now, row.paid_until, row.trial_until) + PLANS[plan]["days"] * DAY
        await self.repo.update_tenant(tenant_id, paid_until=until, notice="")
        if row.sub_charge_id and not row.sub_canceled:
            await self.set_auto_renew(bot, tenant_id, False)
        return until

    async def set_auto_renew(self, bot: Bot, tenant_id: int, enabled: bool) -> bool:
        row = await self.repo.tenant(tenant_id)
        if not row or not row.sub_charge_id or not row.sub_user_id:
            return False
        try:
            await bot.edit_user_star_subscription(row.sub_user_id, row.sub_charge_id, is_canceled=not enabled)
        except TelegramError as e:
            logger.warning(f"Auto-renew not changed for tenant={tenant_id}: {e}")
            return False
        await self.repo.update_tenant(tenant_id, sub_canceled=0 if enabled else 1)
        logger.info(f"AUTO-RENEW | tenant={tenant_id} | enabled={enabled}")
        return True

    async def gift(self, tenant_id: int, days: int, by: int, plan: str = "gift") -> float:
        row = await self.repo.tenant(tenant_id)
        until = max(time.time(), row.paid_until, row.trial_until) + days * DAY
        await self.repo.add_payment(
            tenant_id=tenant_id, user_id=by, charge_id=f"{plan}:{uuid.uuid4().hex}", plan=plan, stars=0, days=days
        )
        await self.repo.update_tenant(tenant_id, paid_until=until, notice="")
        logger.info(f"GIFT | tenant={tenant_id} | days={days} | by={by} | until={date_text(until)}")
        return until

    async def refund(self, bot: Bot, payment_id: int) -> str | None:
        payment = await self.repo.payment(payment_id)
        if payment is None or payment.refunded_at is not None:
            return "not_found"
        if payment.stars > 0:
            try:
                await bot.refund_star_payment(payment.user_id, payment.charge_id)
            except TelegramError as e:
                logger.warning(f"Refund failed for payment={payment_id}: {e}")
                return str(e)
        await self.repo.mark_refunded(payment_id)
        row = await self.repo.tenant(payment.tenant_id)
        values = {"paid_until": max(0.0, row.paid_until - payment.days * DAY), "notice": ""}
        if payment.recurring:
            values["paid_until"] = min(values["paid_until"], time.time())
            if row.sub_charge_id and not row.sub_canceled:
                await self.set_auto_renew(bot, payment.tenant_id, False)
        await self.repo.update_tenant(payment.tenant_id, **values)
        EVENTS.labels("refund").inc()
        logger.info(f"REFUND | payment={payment_id} | tenant={payment.tenant_id} | stars={payment.stars}")
        return None

    async def paysupport(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        lang = await self.tenants.lang_of(user.id, user.language_code)
        await update.message.reply_text(
            t(lang, "paysupport_text", contact=escape(SUPPORT_CONTACT or t(lang, "support_fallback"))),
            parse_mode=ParseMode.HTML,
        )

    async def terms(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        lang = await self.tenants.lang_of(user.id, user.language_code)
        await update.message.reply_text(self.terms_text(lang), parse_mode=ParseMode.HTML)

    @staticmethod
    def terms_text(lang: str) -> str:
        return t(
            lang,
            "terms_text",
            m1=stars(PLANS["m1"]["stars"]),
            m6=stars(PLANS["m6"]["stars"]),
            m12=stars(PLANS["m12"]["stars"]),
        )

    async def _notify(self, bot: Bot, user_id: int, tenant_id: int, key: str, **values) -> bool:
        lang = await self.tenants.lang_of(user_id)
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton(t(lang, "btn_pay_now"), callback_data=f"t{tenant_id}:sub")]]
        )
        try:
            await bot.send_message(user_id, t(lang, key, **values), parse_mode=ParseMode.HTML, reply_markup=keyboard)
            return True
        except Forbidden:
            return False
        except TelegramError as e:
            logger.warning(f"Notice {key} not delivered to {user_id}: {e}")
            return False

    @staticmethod
    def stage(access: Access, now: float) -> str | None:
        left = access.until - now
        if access.kind in ("owner", "free"):
            return None
        if left <= -AFTER_END_DAYS * DAY:
            return "after" if left > -30 * DAY else None
        if left <= 0:
            return "end"
        if access.recurring:
            return None
        for days in sorted(REMIND_DAYS):
            if left <= days * DAY:
                return str(days)
        return None

    async def send_reminders(self, bot: Bot) -> int:
        sent = 0
        now = time.time()
        for row in await self.repo.all_tenants():
            if row.owner_id in OWNER_IDS or not await self.repo.chats_of(row.id):
                continue
            access = await self.repo.make_access(row)
            stage = self.stage(access, now)
            if stage is None:
                continue
            notice = f"{stage}:{int(access.until)}"
            if notice == row.notice:
                continue
            lang = await self.tenants.lang_of(row.owner_id)
            title = escape(await self.channel_title(row.id, lang))
            key = f"remind_trial_{stage}" if access.kind == "trial" else f"remind_{stage}"
            if await self._notify(bot, row.owner_id, row.id, key, title=title, date=date_text(access.until)):
                sent += 1
            await self.repo.update_tenant(row.id, notice=notice)
        return sent

    async def reminders_loop(self, bot: Bot) -> None:
        await asyncio.sleep(60)
        while True:
            try:
                sent = await self.send_reminders(bot)
                if sent:
                    logger.info(f"Subscription reminders sent: {sent}")
            except Exception:
                logger.exception("Subscription reminders failed")
            await asyncio.sleep(REMIND_INTERVAL)
