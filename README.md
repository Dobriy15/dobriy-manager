# Dobriy Manager

Telegram bot for streamers. One shared bot serves many streamers: it approves join requests to their channels, greets new subscribers with the streamer's own message and links, moderates the channel's chat and shows how the channel grows. Every streamer sets it up and manages it from the bot, in their own language.

## Features

### For streamers

- **Self-service setup**: send `/start`, pick a language, add the bot to your channel and chat with one tap each. Telegram asks for the right admin rights; the bot checks them and tells you what is missing.
- **Join requests**: welcome message in DM (your text, up to 3 link buttons, a video message), automatic approval after a delay you choose (instant to 10 minutes). The approval queue survives restarts.
- **Chat moderation** (regular members only, admins are never touched):
  - links, hidden links, `t.me` links, links in captions and buttons, reposts from other channels;
  - stop words (case, punctuation and Latin look-alike letters are handled);
  - flood: more than 5 messages in 10 seconds or the same text 3 times in a minute;
  - posting on behalf of another channel: message deleted, channel banned;
  - escalating mutes: 10 minutes, 1 hour, 24 hours.
- **Rules for newcomers** (optional): a short welcome line in the chat with a "Rules" button that opens the rules in a pop-up; the line deletes itself after 2 minutes.
- **Statistics** for today, 7 days, 30 days and all time: channel growth, chat activity, busiest hour, most active members, moderation actions and top violators.
- **Everything is editable from the bot**: welcome text, buttons, video message, rules, stop words, allowed links, every moderation toggle, approval delay, pause.
- **Languages**: English, Russian, Ukrainian, Spanish, German, French and Italian, separately for the streamer's panel and for subscribers.

### Reliability

- A watchdog checks the connection to the Telegram API every minute and restarts the process after 5 failed checks in a row.
- Approvals that fail because of network errors stay in the queue and are retried after a restart.
- Requests to Telegram are rate-limited and processed concurrently.

## Stack

Python 3.11, [python-telegram-bot](https://python-telegram-bot.org/) 21, SQLAlchemy 2 (async), PostgreSQL (SQLite for local development and tests), Docker.

## Project structure

| Path | Purpose |
|---|---|
| `bot.py` | Entry point |
| `dobriy/main.py` | Application: logging, handlers, startup, shutdown, watchdog |
| `dobriy/config.py` | Settings from the environment and limits |
| `dobriy/db.py` | Database schema |
| `dobriy/repo.py` | Data access, cached per client |
| `dobriy/tenants.py` | Connecting channels and chats to streamers, admin rights checks |
| `dobriy/join_requests.py` | Join requests, welcome message, delayed approval |
| `dobriy/moderation.py` | Chat moderation |
| `dobriy/welcome.py` | Rules for newcomers in the chat |
| `dobriy/panel.py` | Streamer panel: statistics, settings and editing |
| `dobriy/i18n.py`, `dobriy/locales/` | Translations |
| `tests/test_dobriy.py` | End-to-end tests against a fake Telegram API |

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather).
2. Copy `.env.example` to `.env` and fill it in:

   | Variable | Description |
   |---|---|
   | `BOT_TOKEN` | Bot token |
   | `OWNER_IDS` | Comma-separated Telegram ids of the service owners (full access to every client) |
   | `POSTGRES_PASSWORD` | Password for the bundled PostgreSQL |
   | `TIMEZONE` | Time zone for daily and hourly statistics, default `Europe/Warsaw` |

3. Run:

   ```bash
   docker compose up -d --build
   docker compose logs -f bot
   ```

Without Docker the bot uses SQLite in `data/dobriy.db`: `pip install -r requirements.txt && python bot.py`.

## Tests

```bash
python tests/test_dobriy.py
python tests/test_dobriy.py "postgresql+asyncpg://user:password@localhost/dobriy_test"
```

The first command runs the suite on SQLite, the second on PostgreSQL. The test database is wiped.
