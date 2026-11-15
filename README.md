# tg-channel-join-bot

Telegram bot that automatically approves join requests to a private channel.

## Features

- When someone requests to join the channel, the bot DMs them a welcome video note and a message with a link button.
- After a configurable delay (3 minutes by default) the request is approved automatically.
- Requests are processed concurrently, so a burst of simultaneous requests doesn't form a queue.
- Approval works even if the user has disabled video notes or blocked the bot.
- A user who left the channel and requests to join again is handled as a new one.
- Pending approvals and statistics are stored in SQLite and survive restarts.
- Admin commands `/start` and `/stats`: requests, approvals and leaves for today, week, month and all time.
- Send the bot a video note as an admin to get its `file_id` for `.env`.

## Stack

Python 3.11, [python-telegram-bot](https://python-telegram-bot.org/) 21 (long polling, AIORateLimiter), SQLite, Docker.

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) and add it to the channel as an admin with the "Add members" permission.
2. Copy `.env.example` to `.env` and fill it in:

   | Variable | Description |
   |---|---|
   | `BOT_TOKEN` | Bot token |
   | `CHANNEL_ID` | Channel id (`-100...`) |
   | `ADMIN_IDS` | Comma-separated admin user ids |
   | `KICK_URL` | URL for the button in the welcome message |
   | `VIDEO_NOTE_FILE_ID` | Video note `file_id` (optional) |
   | `APPROVE_DELAY_SECONDS` | Approval delay in seconds, default 180 |

3. Run:

   ```bash
   docker compose up -d --build
   docker compose logs -f
   ```

   Without Docker: `pip install -r requirements.txt && python bot.py`

The database and logs are stored in `data/`. Logs are rotated (10 MB x 5 files).

## Importing stats from old logs

```bash
docker compose run --rm bot python import_log_stats.py data/old-bot.log
```
