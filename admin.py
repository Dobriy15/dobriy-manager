import logging
from datetime import timedelta
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from config import ADMIN_IDS, APPROVE_DELAY_CHOICES, CHANNEL_ID, RULES_MAX_LENGTH, local_now
from moderation import Moderator
from storage import Storage

logger = logging.getLogger("joinbot")

PERIODS = {"1": (1, "Сегодня"), "7": (7, "7 дней"), "30": (30, "30 дней"), "0": (None, "Всё время")}

TOGGLES = (
    ("auto_approve", "Автоприём заявок"),
    ("welcome", "Приветствие в личке"),
    ("moderation", "Модерация чата"),
    ("mod_links", "Удаление ссылок"),
    ("mod_forwards", "Удаление репостов из каналов"),
    ("mod_stopwords", "Стоп-слова"),
    ("mod_flood", "Антифлуд"),
    ("mod_channels", "Запрет писать от имени канала"),
    ("mod_mute", "Мут за нарушения"),
    ("group_welcome", "Приветствие новичков в чате"),
)
TOGGLE_KEYS = {key for key, _ in TOGGLES} | {"bot_enabled"}


def fmt(number: int) -> str:
    return f"{number:,}".replace(",", " ")


def percent(part: int, total: int) -> str:
    return f"{part * 100 / total:.0f}%" if total else "0%"


def on_off(value: bool) -> str:
    return "вкл" if value else "выкл"


def delay_label(seconds: int) -> str:
    if seconds == 0:
        return "сразу"
    return f"{seconds // 60} мин" if seconds >= 60 else f"{seconds} сек"


def is_bot_admin(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id in ADMIN_IDS


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


class AdminPanel:
    def __init__(self, storage: Storage, moderator: Moderator):
        self.storage = storage
        self.moderator = moderator

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            await update.message.reply_text("Привет! Этот бот обрабатывает заявки в канал.")
            return
        text, keyboard = await self.render("m", context.bot)
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query.from_user.id not in ADMIN_IDS:
            await query.answer("Нет доступа", show_alert=True)
            return

        data = query.data or "m"
        notice = self.apply_action(data)
        await query.answer(notice or None)
        screen = {"pause": "m", "delay": "set"}.get(data, "set" if data.startswith("t:") else data)
        text, keyboard = await self.render(screen, context.bot)
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                raise

    def apply_action(self, data: str) -> str:
        if data == "pause" or data == "t:bot_enabled":
            enabled = self.storage.toggle("bot_enabled")
            logger.info(f"ADMIN | bot {'enabled' if enabled else 'paused'}")
            return "Бот запущен" if enabled else "Бот на паузе"
        if data.startswith("t:") and data[2:] in TOGGLE_KEYS:
            key = data[2:]
            enabled = self.storage.toggle(key)
            logger.info(f"ADMIN | {key} -> {enabled}")
            return f"{dict(TOGGLES)[key]}: {on_off(enabled)}"
        if data == "delay":
            current = int(self.storage.setting("approve_delay"))
            choices = list(APPROVE_DELAY_CHOICES)
            following = choices[(choices.index(current) + 1) % len(choices)] if current in choices else choices[0]
            self.storage.set_setting("approve_delay", str(following))
            logger.info(f"ADMIN | approve_delay -> {following}")
            return f"Задержка приёма: {delay_label(following)}"
        return ""

    async def render(self, screen: str, bot: Bot) -> tuple[str, InlineKeyboardMarkup]:
        kind, _, period = screen.partition(":")
        if kind == "ch":
            return await self._channel_screen(bot, period)
        if kind == "gr":
            return await self._group_screen(bot, period)
        if kind == "md":
            return self._moderation_screen(period)
        if kind == "set":
            return self._settings_screen()
        if kind == "words":
            return self._words_screen()
        if kind == "rulesview":
            return self._rules_screen()
        return self._main_screen()

    def _main_screen(self) -> tuple[str, InlineKeyboardMarkup]:
        s = self.storage.period(1)
        enabled = self.storage.enabled("bot_enabled")
        deleted = s["mod_link"] + s["mod_forward"] + s["mod_stopword"] + s["mod_channel"] + s["mod_flood"]
        auto = self.storage.enabled("auto_approve")
        delay = delay_label(int(self.storage.setting("approve_delay")))
        lines = [
            "<b>Панель управления</b>",
            "",
            f"Бот: {'работает' if enabled else 'на паузе'}",
            f"Автоприём заявок: {on_off(auto)}{f', через {delay}' if auto and delay != 'сразу' else ''}",
            f"Модерация чата: {on_off(self.storage.enabled('moderation'))}",
            "",
            "<b>Сегодня</b>",
            f"Канал: заявок {fmt(s['join'])}, принято {fmt(s['approved'])}, вышло {fmt(s['left'])}",
            f"Чат: сообщений {fmt(s['grp_msg'])}, писали {fmt(self.storage.active_users(1))} чел.",
            f"Модерация: удалено {fmt(deleted)}, мутов {fmt(s['mod_mute'])}",
        ]
        lines += self._warnings()
        keyboard = InlineKeyboardMarkup([
            [button("Канал", "ch:1"), button("Чат", "gr:1")],
            [button("Модерация", "md:1"), button("Настройки", "set")],
            [button("Поставить на паузу" if enabled else "Запустить бота", "pause")],
            [button("Обновить", "m")],
        ])
        return "\n".join(lines), keyboard

    async def _channel_screen(self, bot: Bot, period: str) -> tuple[str, InlineKeyboardMarkup]:
        days, label = PERIODS.get(period, PERIODS["1"])
        s = self.storage.period(days)
        title = escape(self.moderator.channel_title or "канала")
        balance = s["approved"] - s["left"]
        lines = [
            f"<b>Канал {title}</b>",
            f"Период: {label}",
            f"Подписчиков сейчас: {await self._member_count(bot, CHANNEL_ID)}",
            "",
            f"Заявок подано: {fmt(s['join'])}",
            f"Принято автоматически: {fmt(s['approved'])} ({percent(s['approved'], s['join'])})",
            f"Не принято (отозвали или уже в канале): {fmt(s['approve_failed'])}",
            f"Ждут одобрения сейчас: {fmt(self.storage.pending_count())}",
            f"Вышло из канала: {fmt(s['left'])}",
            f"Принято минус вышло: {'+' if balance > 0 else ''}{fmt(balance)}",
            f"Приветствие не доставлено: {fmt(s['welcome_failed'])}",
        ]
        if days == 7:
            lines += ["", "<b>По дням</b> (заявки / принято / вышло)"]
            for offset in range(7):
                day = local_now() - timedelta(days=offset)
                key = day.strftime("%Y-%m-%d")
                counts = (self.storage.day_count(key, kind) for kind in ("join", "approved", "left"))
                lines.append(f"{day.strftime('%d.%m')}:  " + " / ".join(fmt(c) for c in counts))
        return "\n".join(lines), self._period_keyboard("ch", period)

    async def _group_screen(self, bot: Bot, period: str) -> tuple[str, InlineKeyboardMarkup]:
        days, label = PERIODS.get(period, PERIODS["1"])
        if self.moderator.group_id is None:
            return "Чат не найден: у канала нет привязанного чата и не задан GROUP_ID", self._period_keyboard("gr", period)
        s = self.storage.period(days)
        active = self.storage.active_users(days)
        peak = self.storage.peak_hour(days)
        title = escape(self.moderator.group_title or "чата")
        lines = [
            f"<b>Чат {title}</b>",
            f"Период: {label}",
            f"Участников сейчас: {await self._member_count(bot, self.moderator.group_id)}",
            "",
            f"Сообщений: {fmt(s['grp_msg'])}",
            f"Писали в чат: {fmt(active)} чел.",
            f"В среднем на человека: {s['grp_msg'] / active:.1f}" if active else "В среднем на человека: 0",
            f"Вступило: {fmt(s['grp_join'])}",
            f"Вышло: {fmt(s['grp_left'])}",
            f"Самый активный час: {peak:02d}:00–{(peak + 1) % 24:02d}:00" if peak is not None else "Самый активный час: нет данных",
        ]
        lines += self._ranking("Самые активные", self.storage.top_users(days))
        return "\n".join(lines), self._period_keyboard("gr", period)

    def _moderation_screen(self, period: str) -> tuple[str, InlineKeyboardMarkup]:
        days, label = PERIODS.get(period, PERIODS["1"])
        s = self.storage.period(days)
        lines = [
            "<b>Модерация чата</b>",
            f"Период: {label}",
        ]
        if not (self.storage.enabled("moderation") and self.storage.enabled("bot_enabled")):
            lines.append("Сейчас модерация выключена")
        lines += [
            "",
            f"Удалено за ссылки: {fmt(s['mod_link'])}",
            f"Удалено репостов из каналов: {fmt(s['mod_forward'])}",
            f"Удалено за стоп-слова: {fmt(s['mod_stopword'])}",
            f"Случаев флуда: {fmt(s['mod_flood'])}",
            f"Сообщений от имени каналов: {fmt(s['mod_channel'])} (каналы забанены)",
            f"Выдано мутов: {fmt(s['mod_mute'])}",
        ]
        lines += self._ranking("Чаще всего нарушали", self.storage.top_violators(days))
        lines += self._warnings()
        return "\n".join(lines), self._period_keyboard("md", period)

    def _settings_screen(self) -> tuple[str, InlineKeyboardMarkup]:
        enabled = self.storage.enabled("bot_enabled")
        delay = delay_label(int(self.storage.setting("approve_delay")))
        rows = [[button(f"Бот: {'работает' if enabled else 'на паузе'}", "t:bot_enabled")]]
        for key, title in TOGGLES:
            rows.append([button(f"{title}: {on_off(self.storage.enabled(key))}", f"t:{key}")])
            if key == "auto_approve":
                rows.append([button(f"Задержка приёма: {delay}", "delay")])
        rows.append([button("Правила чата", "rulesview")])
        rows.append([button("Список стоп-слов", "words")])
        rows.append([button("Назад", "m")])
        text = (
            "<b>Настройки</b>\n\n"
            "Нажми на пункт, чтобы включить или выключить.\n"
            "На паузе бот не принимает заявки и не модерирует чат, но статистика продолжает считаться."
        )
        return text, InlineKeyboardMarkup(rows)

    def _words_screen(self) -> tuple[str, InlineKeyboardMarkup]:
        words = self.storage.stopwords()
        body = "\n".join(escape(word) for word in words) if words else "Список пуст"
        text = (
            f"<b>Стоп-слова ({len(words)})</b>\n\n{body}\n\n"
            "Добавить: /addword фраза\n"
            "Удалить: /delword фраза"
        )
        return text, InlineKeyboardMarkup([[button("Назад", "set")]])

    def _rules_screen(self) -> tuple[str, InlineKeyboardMarkup]:
        rules = self.storage.setting("rules")
        text = (
            f"<b>Правила чата</b>\n\n"
            f"Новичок видит их во всплывающем окне по кнопке под приветствием. "
            f"Приветствие удаляется из чата через 2 минуты.\n\n"
            f"{escape(rules)}\n\n"
            f"Изменить: /setrules текст (до {RULES_MAX_LENGTH} символов, сейчас {len(rules)})"
        )
        return text, InlineKeyboardMarkup([[button("Назад", "set")]])

    def _period_keyboard(self, kind: str, current: str) -> InlineKeyboardMarkup:
        current = current if current in PERIODS else "1"
        periods = [
            button(f"[{label}]" if key == current else label, f"{kind}:{key}")
            for key, (_, label) in PERIODS.items()
        ]
        return InlineKeyboardMarkup([periods[:2], periods[2:], [button("Назад", "m")]])

    def _warnings(self) -> list[str]:
        if not self.moderator.missing_rights:
            return []
        return ["", f"<b>Внимание:</b> у бота нет прав в чате: {', '.join(self.moderator.missing_rights)}"]

    @staticmethod
    def _ranking(title: str, rows: list[tuple[str, int]]) -> list[str]:
        if not rows:
            return []
        return ["", f"<b>{title}</b>"] + [
            f"{place}. {escape(name)} — {fmt(count)}" for place, (name, count) in enumerate(rows, 1)
        ]

    @staticmethod
    async def _member_count(bot: Bot, chat_id: int) -> str:
        try:
            return fmt(await bot.get_chat_member_count(chat_id))
        except TelegramError as e:
            logger.warning(f"Could not get member count of {chat_id}: {e}")
            return "нет данных"

    async def video_note(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        file_id = update.message.video_note.file_id
        await update.message.reply_text(
            f"<b>file_id кружка получен</b>\n\n"
            f"<code>{file_id}</code>\n\n"
            f"Добавь в .env строку:\n"
            f"<code>VIDEO_NOTE_FILE_ID={file_id}</code>\n\n"
            f"Затем перезапусти бота.",
            parse_mode=ParseMode.HTML,
        )
        logger.info(f"Video note file_id: {file_id}")

    async def words(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        text, keyboard = self._words_screen()
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)

    async def rules(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        text, keyboard = self._rules_screen()
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)

    async def set_rules(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        parts = (update.message.text or "").split(maxsplit=1)
        rules = parts[1].strip() if len(parts) > 1 else ""
        if not rules:
            await update.message.reply_text("Напиши текст правил после команды, например:\n/setrules Без ссылок и рекламы.")
            return
        if len(rules) > RULES_MAX_LENGTH:
            await update.message.reply_text(
                f"Слишком длинно: {len(rules)} символов. Telegram показывает во всплывающем окне "
                f"не больше {RULES_MAX_LENGTH}, сократи на {len(rules) - RULES_MAX_LENGTH}."
            )
            return
        self.storage.set_setting("rules", rules)
        logger.info("ADMIN | rules updated")
        await update.message.reply_text(f"Правила обновлены:\n\n{rules}")

    async def add_word(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        word = " ".join(context.args).strip().lower()
        if not word:
            await update.message.reply_text("Напиши фразу после команды, например: /addword пиши в лс")
            return
        added = self.storage.add_stopword(word)
        self.moderator.reload_stopwords()
        await update.message.reply_text(f"Добавлено: {word}" if added else f"Уже в списке: {word}")

    async def delete_word(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_bot_admin(update):
            return
        word = " ".join(context.args).strip().lower()
        if not word:
            await update.message.reply_text("Напиши фразу после команды, например: /delword казино")
            return
        removed = self.storage.remove_stopword(word)
        self.moderator.reload_stopwords()
        await update.message.reply_text(f"Удалено: {word}" if removed else f"Нет в списке: {word}")
