from prometheus_client import Counter, Gauge, start_http_server
from telegram import Update
from telegram.ext import ContextTypes

UPDATE_TYPES = (
    "message",
    "edited_message",
    "callback_query",
    "chat_join_request",
    "chat_member",
    "my_chat_member",
)

UPDATES = Counter("dobriy_updates_total", "Telegram updates received", ["type"])
EVENTS = Counter("dobriy_events_total", "Bot events recorded in statistics", ["kind"])
TELEGRAM_ERRORS = Counter("dobriy_telegram_errors_total", "Errors from the Telegram API", ["kind"])
WATCHDOG_FAILURES = Counter("dobriy_watchdog_failures_total", "Failed Telegram API health checks")
PENDING_APPROVALS = Gauge("dobriy_pending_approvals", "Join requests waiting for approval in this process")
CONNECTED_CHATS = Gauge("dobriy_connected_chats", "Channels and chats connected to the bot", ["kind"])


def serve(port: int) -> None:
    if port:
        start_http_server(port)


async def count_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    kind = next((name for name in UPDATE_TYPES if getattr(update, name, None) is not None), "other")
    UPDATES.labels(kind).inc()
