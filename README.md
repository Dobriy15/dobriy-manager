# tg-channel-join-bot

Telegram bot that automatically approves join requests to a private channel and moderates the channel's discussion group.

## Features

### Join requests

- When someone requests to join the channel, the bot DMs them a welcome video note and a message with a link button.
- After a configurable delay (3 minutes by default) the request is approved automatically.
- Requests are processed concurrently, so a burst of simultaneous requests doesn't form a queue.
- Approval works even if the user has disabled video notes or blocked the bot.
- A user who left the channel and requests to join again is handled as a new one.
- Pending approvals and statistics are stored in SQLite and survive restarts.

### Group moderation

Applies to regular members only. Group admins, bot admins (`ADMIN_IDS`), anonymous admins and posts from the linked channel are never touched.

- **Links**: messages with links are deleted. This covers plain and hidden links, `t.me/...` without a scheme, links in captions, inline buttons and forwards from other channels. Links listed in `ALLOWED_LINKS` and `KICK_URL` are allowed.
- **Stop words**: messages containing a stop word are deleted. Matching ignores case and punctuation and catches Latin look-alike letters mixed into Cyrillic words.
- **Flood**: more than `FLOOD_MESSAGES` messages in `FLOOD_SECONDS`, or the same text 3 times in a minute, gets the messages deleted and the user muted.
- **Repeat offenders**: 3 deleted messages within an hour lead to a mute.
- **Escalating mutes**: 10 minutes, then 1 hour, then 24 hours. The counter resets after 24 hours.
- **Posting as a channel**: messages sent on behalf of another channel are deleted and that channel is banned from the group.
- Edited messages are checked too.

### Welcome message with chat rules

When someone joins the discussion group, the bot posts a short line that mentions them, with a "Rules" button underneath. Pressing the button shows the rules in a pop-up that only the person who pressed it can see. The line is deleted after 2 minutes. Members who join within one minute are added to the same line, so a wave of new members does not flood the chat. Welcome lines still waiting to be deleted are cleaned up after a restart.

Telegram limits pop-ups to 200 characters, so the rules must fit into that. Change them with `/setrules` in a private chat with the bot.

### Admin panel

Open it with `/start` or `/stats` in a private chat with the bot. Only users from `ADMIN_IDS` have access.

- **Main screen**: bot status and today's summary for the channel, the chat and moderation, plus a pause button.
- **Channel**: current subscriber count, join requests, auto-approved (with conversion rate), failed approvals, pending approvals, leaves, net balance and undelivered welcome messages. The 7-day view includes a daily breakdown.
- **Chat**: current member count, messages, active members, messages per member, joins, leaves, the busiest hour and the top 5 most active members.
- **Moderation**: deletions by reason (links, channel reposts, stop words, flood, posting as a channel), mutes and the top 5 violators.
- **Settings**: toggle buttons for every feature (see below), the approval delay (instant, 1, 3, 5 or 10 minutes), the chat rules and the stop word list.

Statistics are available for today, 7 days, 30 days and all time. Days and hours use the `TIMEZONE` setting.

### Toggles

| Toggle | When off |
|---|---|
| Bot | Paused: no welcome messages, no approvals and no moderation. Statistics are still collected |
| Auto-approve | Requests are left for manual approval. Requests already waiting are not approved either |
| Welcome message | No DM to new requesters |
| Chat welcome | No welcome line with the rules for new members of the chat |
| Chat moderation | All moderation is off |
| Links / Channel reposts / Stop words / Flood / Posting as a channel | That check is off |
| Mute for violations | Violating messages are still deleted, but nobody is muted |

Settings are stored in the database and survive restarts.

### Admin commands

| Command | Description |
|---|---|
| `/start`, `/stats` | Open the admin panel |
| `/words` | List stop words |
| `/addword <phrase>` | Add a stop word |
| `/delword <phrase>` | Remove a stop word |
| `/rules` | Show the chat rules |
| `/setrules <text>` | Change the chat rules (up to 200 characters, line breaks allowed) |

Send the bot a video note as an admin to get its `file_id` for `.env`.

### Reliability

- A watchdog checks the connection to the Telegram API every minute. After 5 failed checks in a row it exits the process, and Docker (`restart: always`) starts it again. This recovers the bot automatically if its HTTP connection pool gets stuck or the network drops.
- If an approval cannot be sent because of network errors, the request stays in the queue and is approved after the restart instead of being dropped.
- Cancelling a pending approval (for example, when an admin approves the request manually) never interrupts a request that is already being sent to Telegram.

## Stack

Python 3.11, [python-telegram-bot](https://python-telegram-bot.org/) 21 (long polling, AIORateLimiter), SQLite, Docker.

## Project structure

| File | Purpose |
|---|---|
| `bot.py` | Entry point: logging, handlers, startup and shutdown |
| `config.py` | Settings from `.env` |
| `storage.py` | SQLite: stats, settings, chat activity, pending approvals, stop words, violators, mute strikes |
| `join_requests.py` | Join request handling and delayed approval |
| `moderation.py` | Group moderation |
| `admin.py` | Admin panel: statistics screens, toggles and commands |
| `welcome.py` | Welcome line with the chat rules for new group members |
| `import_log_stats.py` | Imports stats from old log files |

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather).
2. Add it as an admin:
   - to the **channel**, with the "Add members" permission;
   - to the **discussion group**, with the "Delete messages" and "Ban users" permissions.
3. Copy `.env.example` to `.env` and fill it in:

   | Variable | Description |
   |---|---|
   | `BOT_TOKEN` | Bot token |
   | `CHANNEL_ID` | Channel id (`-100...`) |
   | `ADMIN_IDS` | Comma-separated admin user ids |
   | `KICK_URL` | URL for the button in the welcome message. Always allowed in the group |
   | `VIDEO_NOTE_FILE_ID` | Video note `file_id` (optional) |
   | `APPROVE_DELAY_SECONDS` | Initial approval delay in seconds, default 180. Can be changed later in the admin panel |
   | `TIMEZONE` | Time zone for daily and hourly statistics, default `Europe/Warsaw` |
   | `GROUP_ID` | Group to moderate (optional). Defaults to the channel's linked discussion group |
   | `ALLOWED_LINKS` | Comma-separated link prefixes anyone may post, e.g. `youtube.com/@me,t.me/mychannel` |
   | `FLOOD_MESSAGES` / `FLOOD_SECONDS` | Flood threshold, default 5 messages per 10 seconds |

4. Run:

   ```bash
   docker compose up -d --build
   docker compose logs -f
   ```

   Without Docker: `pip install -r requirements.txt && python bot.py`

On startup the bot logs whether moderation is active. If permissions are missing in the group, the bot warns in the log and in `/stats`, and re-checks automatically when its permissions change.

The database and logs are stored in `data/`. Logs are rotated (10 MB x 5 files).

## Importing stats from old logs

```bash
docker compose run --rm bot python import_log_stats.py data/old-bot.log
```
