import logging

from telegram import Bot, BotCommand, BotCommandScopeAllPrivateChats
from telegram.error import TelegramError

from dobriy.config import DEFAULT_LANGUAGE, LANGUAGES
from dobriy.i18n import t

logger = logging.getLogger(__name__)

COMMANDS = ("start", "stats", "cancel", "paysupport", "terms")


def commands(lang: str) -> list[BotCommand]:
    return [BotCommand(name, t(lang, f"cmd_{name}")) for name in COMMANDS]


async def publish_language(bot: Bot, lang: str, code: str | None) -> int:
    changed = 0
    description = t(lang, "bot_description")
    if (await bot.get_my_description(language_code=code)).description != description:
        await bot.set_my_description(description, language_code=code)
        changed += 1
    short = t(lang, "bot_short_description")
    if (await bot.get_my_short_description(language_code=code)).short_description != short:
        await bot.set_my_short_description(short, language_code=code)
        changed += 1
    scope = BotCommandScopeAllPrivateChats()
    wanted = commands(lang)
    current = await bot.get_my_commands(scope=scope, language_code=code)
    if [(c.command, c.description) for c in current] != [(c.command, c.description) for c in wanted]:
        await bot.set_my_commands(wanted, scope=scope, language_code=code)
        changed += 1
    return changed


async def publish_profile(bot: Bot) -> None:
    changed = 0
    try:
        changed += await publish_language(bot, DEFAULT_LANGUAGE, None)
        for lang in LANGUAGES:
            changed += await publish_language(bot, lang, lang)
    except TelegramError as e:
        logger.warning(f"Bot profile not updated: {e}")
        return
    logger.info(f"Bot profile checked in {len(LANGUAGES)} languages | {changed} fields updated")
