import logging
from html import escape
from datetime import datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from config import ADMIN_IDS, APPROVE_DELAY
from moderation import Moderator
from storage import Storage

logger = logging.getLogger("joinbot")

STATS_VIEWS = {
    "refresh_stats": "overview",
    "stats_today": "today",
    "stats_week": "week",
    "stats_month": "month",
    "stats_all": "overview",
}


def is_bot_admin(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id in ADMIN_IDS


def admin_keyboard(back: bool = False) -> InlineKeyboardMarkup:
    if back:
        return InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Назад", callback_data="refresh_stats")]])
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📅 Сегодня", callback_data="stats_today"),
            InlineKeyboardButton("📆 Неделя", callback_data="stats_week"),
        ],
        [
            InlineKeyboardButton("🗓 Месяц", callback_data="stats_month"),
            InlineKeyboardButton("♾ Всё время", callback_data="stats_all"),
        ],
        [InlineKeyboardButton("🔄 Обновить", callback_data="refresh_stats")],
    ])


class AdminPanel:
    def __init__(self, storage: Storage, moderator: Moderator):
        self.storage = storage
        self.moderator = moderator

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if is_bot_admin(update):
            await update.message.reply_text(
                "👋 <b>Панель администратора</b>\n\n"
                "/stats — статистика\n"
                "/words — стоп-слова чата\n"
                "/addword <i>фраза</i> — добавить стоп-слово\n"
                "/delword <i>фраза</i> — удалить стоп-слово",
                parse_mode=ParseMode.HTML,
                reply_markup=admin_keyboard(),
            )
        else:
            await update.message.reply_text("Привет! Этот бот обрабатывает заявки в канал.")

    async def stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        await update.message.reply_text(
            self.stats_text("overview"), parse_mode=ParseMode.HTML, reply_markup=admin_keyboard()
        )

    async def stats_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query.from_user.id not in ADMIN_IDS:
            await query.answer("Нет доступа", show_alert=True)
            return

        await query.answer()
        view = STATS_VIEWS.get(query.data, "overview")
        back = query.data not in ("refresh_stats", "stats_all")
        try:
            await query.edit_message_text(
                self.stats_text(view), parse_mode=ParseMode.HTML, reply_markup=admin_keyboard(back=back)
            )
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                raise

    async def video_note(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        file_id = update.message.video_note.file_id
        await update.message.reply_text(
            f"✅ <b>file_id кружка получен!</b>\n\n"
            f"<code>{file_id}</code>\n\n"
            f"Добавь в <b>.env</b>:\n"
            f"<code>VIDEO_NOTE_FILE_ID={file_id}</code>\n\n"
            f"Затем перезапусти бота.",
            parse_mode=ParseMode.HTML,
        )
        logger.info(f"Video note file_id: {file_id}")

    async def words(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        words = self.storage.stopwords()
        body = "\n".join(f"• {word}" for word in words) if words else "Список пуст"
        await update.message.reply_text(
            f"🚫 <b>Стоп-слова чата ({len(words)})</b>\n\n{body}", parse_mode=ParseMode.HTML
        )

    async def add_word(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        word = " ".join(context.args).strip().lower()
        if not word:
            await update.message.reply_text("Напиши фразу после команды: /addword пиши в лс")
            return
        added = self.storage.add_stopword(word)
        self.moderator.reload_stopwords()
        await update.message.reply_text(f"✅ Добавлено: {word}" if added else f"Уже в списке: {word}")

    async def delete_word(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        word = " ".join(context.args).strip().lower()
        if not word:
            await update.message.reply_text("Напиши фразу после команды: /delword казино")
            return
        removed = self.storage.remove_stopword(word)
        self.moderator.reload_stopwords()
        await update.message.reply_text(f"🗑 Удалено: {word}" if removed else f"Нет в списке: {word}")

    def stats_text(self, view: str) -> str:
        if view == "today":
            return self._today_text()
        if view == "week":
            return self._week_text()
        if view == "month":
            return self._month_text()
        return self._overview_text()

    def _today_text(self) -> str:
        s = self.storage.period(1)
        today = datetime.now().strftime("%Y-%m-%d")
        return (
            f"📅 <b>Сегодня ({today})</b>\n\n"
            f"➕ Заявок подано: <b>{s['join']}</b>\n"
            f"✅ Принято (подписались): <b>{s['approved']}</b>\n"
            f"➖ Вышло из канала: <b>{s['left']}</b>\n"
            f"⏳ Ждут одобрения: <b>{self.storage.pending_count()}</b>\n\n"
            f"{self._moderation_block(s)}"
        )

    def _week_text(self) -> str:
        s = self.storage.period(7)
        days = [(datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]

        def lines(kind: str) -> str:
            return "\n".join(f"  {day}: <b>{self.storage.day_count(day, kind)}</b>" for day in days)

        return (
            f"📆 <b>Неделя</b>\n\n"
            f"➕ Заявок: <b>{s['join']}</b>\n{lines('join')}"
            f"\n\n✅ Принято: <b>{s['approved']}</b>\n{lines('approved')}"
            f"\n\n➖ Выходов: <b>{s['left']}</b>\n{lines('left')}"
            f"\n\n{self._moderation_block(s)}"
        )

    def _month_text(self) -> str:
        s = self.storage.period(30)
        return (
            f"🗓 <b>Месяц (последние 30 дней)</b>\n\n"
            f"➕ Заявок подано: <b>{s['join']}</b>\n"
            f"✅ Принято (подписались): <b>{s['approved']}</b>\n"
            f"➖ Вышло из канала: <b>{s['left']}</b>\n\n"
            f"{self._moderation_block(s)}"
        )

    def _overview_text(self) -> str:
        periods = (self.storage.period(1), self.storage.period(7), self.storage.period(30), self.storage.period(None))
        delay = f"{APPROVE_DELAY // 60} мин" if APPROVE_DELAY >= 60 else f"{APPROVE_DELAY} сек"

        def block(kind: str) -> str:
            labels = ("Сегодня", "Неделя", "Месяц", "Всё время")
            return "\n".join(f"  {label}: <b>{p[kind]}</b>" for label, p in zip(labels, periods))

        return (
            f"📊 <b>Статистика канала</b>\n\n"
            f"<b>Заявки:</b>\n{block('join')}\n\n"
            f"<b>Принято (авто, через {delay}):</b>\n{block('approved')}\n\n"
            f"<b>Выходы из канала:</b>\n{block('left')}\n\n"
            f"⏳ Сейчас ждут одобрения: <b>{self.storage.pending_count()}</b>\n\n"
            f"{self._moderation_block(periods[0], title='Модерация чата сегодня')}"
        )

    def _moderation_block(self, s: dict[str, int], title: str = "Модерация чата") -> str:
        if self.moderator.group_id is None:
            return "🛡 <b>Модерация чата:</b> чат не найден"
        text = (
            f"🛡 <b>{title}</b> ({escape(self.moderator.group_title or str(self.moderator.group_id))}):\n"
            f"  🔗 Удалено ссылок: <b>{s['mod_link']}</b>\n"
            f"  🚫 Стоп-слова: <b>{s['mod_stopword']}</b>\n"
            f"  📢 От имени канала: <b>{s['mod_channel']}</b>\n"
            f"  🌊 Флуд: <b>{s['mod_flood']}</b>\n"
            f"  🔇 Мутов: <b>{s['mod_mute']}</b>"
        )
        if self.moderator.missing_rights:
            text += f"\n\n⚠️ <b>В чате у бота нет прав:</b> {', '.join(self.moderator.missing_rights)}"
        return text
