from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from dobriy.i18n import t

Screen = tuple[str, InlineKeyboardMarkup]


def fmt(number: int) -> str:
    return f"{number:,}".replace(",", " ")


def percent(part: int, total: int) -> str:
    return f"{part * 100 / total:.0f}%" if total else "0%"


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def delay_label(lang: str, seconds: int) -> str:
    return t(lang, "delay_now") if seconds == 0 else t(lang, "delay_min", n=seconds // 60)


def parse_button(text: str) -> dict | None:
    name, sep, url = text.partition("|")
    name, url = name.strip(), url.strip()
    if not sep or not name or not url.startswith(("https://", "http://")) or len(name) > 40:
        return None
    return {"text": name, "url": url}
