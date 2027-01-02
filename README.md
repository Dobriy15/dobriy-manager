# Dobriy Manager

Bot: [@DobriyManagerBot](https://t.me/DobriyManagerBot)

Telegram bot for any channel owner: bloggers and creators, businesses and shops, news and media, communities and streamers. One shared bot serves many channels: it approves join requests, greets new subscribers with the owner's own message and links, moderates the channel's chat, publishes posts, tracks which ads bring subscribers, sells access to a private channel for Telegram Stars and shows how the channel grows. Every owner sets it up and manages it from the bot, in their own language.

## Features

### For channel owners

- **Self-service setup**: send `/start`, pick a language, add the bot to your channel and chat with one tap each. Telegram asks for the right admin rights; the bot checks them and tells you what is missing.
- **Channel type**: on the first start the owner picks what the channel is (streams, blog, business, media, community, other). The menu follows it: stream tools are shown to streamers only. It can be changed in the settings.
- **Sources and ads**: a separate invite link for every ad or placement. For each link the bot shows join requests, joins, leaves, how many people stayed, the ad cost and the cost per subscriber and per remaining subscriber. Links can be revoked.
- **Paid access**: the owner picks a private channel and creates Telegram Stars subscription links with a monthly price. Telegram charges subscribers every 30 days and removes those who stop paying; the bot counts paying subscribers and new subscriptions with their income.
- **Auto-funnel**: up to 7 messages (any text, photo, video, video message or file with an optional link button) sent to people who subscribed to the channel's bot, right away or after 1 hour to 14 days. Subscribers come from a button in the welcome message or a link in a post; `/stop` unsubscribes.
- **Broadcasts**: a message to everyone subscribed to the channel's bot, or only to those who subscribed in the last 7 or 30 days, or who came from a specific ad link. Preview, send now or on schedule, progress and delivery count; users who blocked the bot are marked and skipped.
- **Suggested posts**: subscribers send news, photos and ideas through a link or a button the bot posts in the channel. Each suggestion comes to the owner and the team with Publish, Decline and Block buttons; the author is told about the decision. Up to 5 suggestions a day per person.
- **RSS auto-posting**: up to 5 RSS or Atom feeds; new items are posted to the channel with the title, the beginning of the text and a Read button, checked every 10 minutes. Only public hosts are fetched.
- **Team**: one-time invite links for editors (posts, broadcasts, funnel, giveaways, sources, suggested posts) and moderators (chat moderation and suggested posts). Subscription, payments, paid access, connection and the team stay with the owner.
- **Repeating and self-deleting posts**: any scheduled post can repeat every day or every week and delete itself 1 hour to 2 days after publishing.
- **Join requests**: welcome message in DM (your text, up to 3 link buttons, a video message), automatic approval after a delay you choose (instant to 10 minutes). The approval queue survives restarts.
- **Approve all with one tap**: join requests that arrive while the bot is paused, the subscription has ended or automatic approval is off are remembered. The main screen shows how many are waiting and an "Approve all requests" button; the bot approves them in the background (about 1 200 a minute) and sends the result. Telegram does not let bots list old requests, so only requests the bot has received are covered: the process must not be down for more than 24 hours, otherwise Telegram drops the queued updates.
- **Chat moderation** (regular members only, admins are never touched):
  - links, hidden links, `t.me` links, links in captions and buttons, reposts from other channels;
  - stop words (case, punctuation and Latin look-alike letters are handled);
  - flood: more than 5 messages in 10 seconds or the same text 3 times in a minute;
  - posting on behalf of another channel: message deleted, channel banned;
  - escalating mutes: 10 minutes, 1 hour, 24 hours.
- **Posts and stream announcements**: any message sent to the bot (text, photo, video, video message, file) becomes a post with an optional link button. Publish it to the channel, the chat or both, now or on a schedule (in an hour, in 3 hours, tomorrow, or any date within 60 days), optionally pinned in the chat. A saved announcement template with a "Watch the stream" button goes out to channel and chat with one tap.
- **Stream announcements on autopilot** (channel type "Streams"): link Twitch, YouTube and Kick by channel link or name. When a stream starts, the bot posts an announcement with the stream preview to the channel and the chat, pins it in the chat, and after the stream replaces it with "The stream is over" and a link to the recording. The announcement text can be customised with `{title}`, `{game}` and `{platforms}`.
- **Multistream**: one announcement for every platform that is live, with a "Watch on ..." button for each; a platform that goes live later is added to the same post. Extra links (VK Video, TikTok and others) can be added as buttons.
- **Stream schedule**: streams by weekday and time, entered as lines like `Mon 20:00 Ranked games` or imported from the Twitch schedule. On a stream day the bot posts "Stream today" to the channel and reminds subscribers 15 minutes before the start; the week's schedule can be posted with one tap.
- **Videos and clips**: new YouTube uploads are posted to the channel with a "Watch" button; every Monday the channel gets the five most watched Twitch clips of the week.
- **Stream statistics**: every stream with its date, platforms, duration, peak viewers and the join requests it brought (during the stream and 2 hours after), plus totals and the average per stream.
- **Chat for subscribers**: a private chat or channel only for paying Twitch subscribers. A viewer opens the streamer's link, signs in with Twitch inside Telegram, the bot checks the subscription and gives a one-time invite. Anyone who joins without it is removed, and the bot rechecks subscriptions every 6 hours and removes those that ended.
- **Giveaways**: a giveaway post in the channel with a "Join" button and a live counter. Prize, number of winners (1, 3 or 5), duration (1 hour to 7 days) and conditions: subscribed to the channel, wrote in the chat during the last 30 days. Winners are drawn with a cryptographic random generator, conditions are checked again at the draw, results go to the channel and to the owner.
- **Raid protection**: when 10 or more people join the chat within a minute, the bot closes the chat for 10 minutes, checks every newcomer with a captcha, tells the owner and reopens the chat by itself; the owner can reopen it earlier with one tap.
- **Captcha for newcomers** (optional): a new chat member is muted until they tap "I am not a bot"; whoever does not tap within 2 minutes is removed. Pending checks survive restarts.
- **Rules for newcomers** (optional): a short welcome line in the chat with a "Rules" button that opens the rules in a pop-up; the line deletes itself after 2 minutes.
- **Statistics** for today, 7 days, 30 days and all time: channel growth, chat activity, busiest hour, most active members, moderation actions and top violators.
- **Analytics**: conversion of join requests into subscribers, welcome delivery rate, retention of new subscribers (left within a day, within a week), the hour and weekday with the most join requests, messages per active member, how many chat newcomers wrote at least once, captcha success, raids stopped and posts published.
- **Charts as pictures**: daily join requests and unsubscribes, cumulative subscriber growth, join requests by hour; for the chat, messages and active members by day and messages by hour.
- **Weekly report**: every Monday morning the owner gets the week's channel growth, chat activity, moderation and most active members, compared with the week before.
- **Everything is editable from the bot**: welcome text, buttons, video message, rules, stop words, allowed links, every moderation toggle, approval delay, pause.
- **Languages**: English, Russian, Ukrainian, Spanish, German, French and Italian, separately for the owner's panel and for subscribers. The bot's description, short description and command menu are published to Telegram in every language on startup, so nothing has to be filled in by hand in BotFather.

### Subscription

- Paid in Telegram Stars, the only currency Telegram allows for digital services in bots.
- Free trial: 7 days for an owner's first channel.
- Plans: 1 month for 1 580 Stars as a Telegram Stars subscription that renews every 30 days; 6 months for 8 050 Stars and 12 months for 14 200 Stars as one payment. One subscription covers one channel and its chat.
- The owner turns auto-renewal off and on from the bot. Buying a long plan turns an active auto-renewal off automatically; paid days add up.
- Without an active subscription the bot behaves as paused: join requests wait for manual review and the chat is not moderated. Settings and statistics are kept.
- Reminders 3 days and 1 day before the end of the free trial or a paid period, when access ends and 3 days after that, each sent once with a Subscribe button. Trial reminders have their own texts.
- Free access: the service owner adds Telegram IDs in `/admin` → Free access (or toggles it on a client card). Those people use every feature for all their channels with no trial, payments or reminders, and get a message when access is granted or removed.
- `/paysupport` and `/terms`, which Telegram requires from bots that accept payments.

### Referral program

Every owner has a personal link in "Invite a friend". A channel owner who starts the bot through it gets 7 extra days of free trial; after their first payment the inviter gets 30 days of subscription. Each invited owner is rewarded once.

### Owner panel

`/admin`, only for `OWNER_IDS`: number of clients by status (trial, paid, auto-renewal, ended), revenue in Stars for today, 30 days and all time with an estimate in USD, a paged client list with a card per client, gift days (+7, +30), a payment list with Stars refunds that also remove the refunded days, and a message to all clients with a preview and confirmation. Owners can open any client's panel.

### Reliability

- A watchdog checks the connection to the Telegram API every minute and restarts the process after 5 failed checks in a row.
- Approvals that fail because of network errors stay in the queue and are retried after a restart.
- Requests to Telegram are rate-limited and processed concurrently.

## Architecture

```mermaid
flowchart LR
    TG[Telegram Bot API] <--> BOT[bot<br/>python-telegram-bot]
    BOT --> PG[(PostgreSQL 16<br/>dobriy)]
    MIG[migrate<br/>Alembic] --> PG
    subgraph Airflow 3
        SCH[scheduler] --- API[api-server]
        SCH --- DP[dag-processor]
    end
    SCH -- analytics_marts --> AN[(analytics schema)]
    SCH -- db_backup --> BK[/backups/]
    SCH -- data_retention --> PG
    PG --- AN
    BOT -- /metrics --> PROM[Prometheus]
    NE[node-exporter] --> PROM
    PE[postgres-exporter] --> PROM
    PROM --> GF[Grafana]
    AN -- read-only role --> GF
```

| Service | What it does |
|---|---|
| `bot` | The Telegram bot. Long polling, so it needs no open ports. Exposes Prometheus metrics on 9100 inside the Docker network. |
| `db` | PostgreSQL 16. Databases `dobriy` (bot) and `airflow` (Airflow metadata), roles `airflow` and `grafana` (read-only, `analytics` schema only). |
| `migrate` | Applies Alembic migrations and exits. The bot starts only after it succeeds. |
| `airflow-*` | Airflow 3 with LocalExecutor: `api-server` (UI and API), `scheduler`, `dag-processor`. |
| `prometheus`, `node-exporter`, `postgres-exporter` | Metrics of the bot, the server and the database, 30 days kept. |
| `grafana` | Dashboards, provisioned from the repository. |

### Data pipelines

| DAG | Schedule | What it does |
|---|---|---|
| `analytics_marts` | hourly | Rebuilds the `analytics` schema from the raw bot tables: `daily_tenant_metrics`, `platform_daily`, `tenant_overview`, `hourly_activity`. Idempotent upserts over the last 3 days. |
| `db_backup` | daily 03:17 | `pg_dump` in custom format, verified with `pg_restore --list`, written to `BACKUP_DIR`, kept 14 days. |
| `data_retention` | weekly | Deletes per-member activity older than 180 days, hourly counters older than 400 days, old strikes; trims Airflow metadata older than 30 days. |

### Dashboards

- **Dobriy Manager: Business** (home dashboard): clients, active clients, revenue in Stars and USD, paying and trial clients, auto-renewals, join requests, net subscriber growth, chat activity, messages by hour, moderation, and a table of all clients. A "Client" selector switches between the whole platform and a single client.
- **Dobriy Manager: Operations**: bot health, Telegram updates by type, bot events, errors, watchdog failures, pending approvals, CPU, memory, disk and PostgreSQL.

Dashboards are generated by `infra/grafana/build_dashboards.py`; CI fails if the JSON in the repository is out of date. Alert rules live in `infra/prometheus/alerts.yml`: bot down, no updates, Telegram API unreachable, approval failures, PostgreSQL down, disk and memory almost full.

## Stack

Python 3.11, [python-telegram-bot](https://python-telegram-bot.org/) 21, SQLAlchemy 2 (async), Alembic, PostgreSQL 16, Apache Airflow 3.4, Prometheus, Grafana 12, Docker Compose, Terraform (Hetzner Cloud), GitHub Actions.

## Project structure

| Path | Purpose |
|---|---|
| `dobriy/__main__.py` | Entry point: `python -m dobriy` |
| `dobriy/main.py` | Application: logging, handlers, startup, shutdown, watchdog |
| `dobriy/config.py` | Settings from the environment and limits |
| `dobriy/db.py` | Database schema |
| `dobriy/migrate.py` | Applies migrations: `python -m dobriy.migrate` |
| `dobriy/metrics.py` | Prometheus metrics |
| `dobriy/billing.py` | Telegram Stars payments, subscriptions, refunds, reminders, `/paysupport`, `/terms` |
| `dobriy/owner.py` | Owner panel: clients, revenue, gifts, refunds, messages to all clients |
| `dobriy/captcha.py` | Captcha for newcomers in the chat |
| `dobriy/digest.py` | Weekly report to channel owners |
| `dobriy/posts.py` | Posts, scheduled posts and stream announcements |
| `dobriy/links.py` | Tracked invite links for ads and sources |
| `dobriy/paid.py` | Paid access to a private channel with Telegram Stars subscription links |
| `dobriy/audience.py` | Bot subscribers, auto-funnel and broadcasts |
| `dobriy/suggest.py` | Suggested posts from subscribers |
| `dobriy/rss.py` | RSS and Atom auto-posting |
| `dobriy/team.py` | Editors and moderators of a channel |
| `dobriy/platforms.py` | Twitch, Kick and YouTube API clients, token encryption |
| `dobriy/streams.py` | Live detection, announcements, schedule, YouTube uploads, clips, stream statistics |
| `dobriy/vip.py` | Private chat for Twitch subscribers |
| `dobriy/giveaways.py` | Giveaways |
| `dobriy/antiraid.py` | Raid protection for the chat |
| `dobriy/charts.py` | Statistics charts rendered as PNG |
| `dobriy/ui.py` | Shared helpers for panel screens |
| `dobriy/profile.py` | Publishes the bot description and command menu in every language |
| `dobriy/repo.py` | Data access, cached per client |
| `dobriy/tenants.py` | Connecting channels and chats to owners, roles, admin rights checks |
| `dobriy/join_requests.py` | Join requests, welcome message, delayed approval |
| `dobriy/moderation.py` | Chat moderation |
| `dobriy/welcome.py` | Rules for newcomers in the chat |
| `dobriy/panel.py` | Streamer panel: statistics, settings and editing |
| `dobriy/i18n.py`, `dobriy/locales/` | Translations |
| `migrations/` | Alembic migrations |
| `airflow/` | Airflow image, DAGs and their SQL |
| `infra/postgres/` | Roles and databases created on the first start of PostgreSQL |
| `infra/prometheus/` | Scrape config and alert rules |
| `infra/grafana/` | Data sources, dashboard provisioning and the dashboard generator |
| `infra/terraform/` | Hetzner Cloud server, volume and firewall |
| `.github/workflows/` | CI and deployment |
| `scripts/gen_env.py` | Creates `.env` with random secrets |
| `tests/` | End-to-end bot tests against a fake Telegram API, DAG tests |

## Local development

Python 3.11 or newer. The bot runs locally on SQLite, without Docker:

```bash
make dev
make env
```

Put the bot token into `BOT_TOKEN` in `.env` and your Telegram id into `OWNER_IDS`, then:

```bash
make run
```

The database is `data/dobriy.db`, the log is `data/bot.log`. Stop the bot with Ctrl+C.

```bash
make test
make test PG_URL=postgresql+asyncpg://user:password@localhost/dobriy
make lint
```

The whole stack with PostgreSQL, Airflow and Grafana runs locally with Docker: `make up`. It needs about 4 GB of free memory.

## Configuration

`make env` copies `.env.example` to `.env` and fills every secret with a random value. Fill in the rest:

| Variable | Description |
|---|---|
| `BOT_TOKEN` | Bot token from [@BotFather](https://t.me/BotFather) |
| `OWNER_IDS` | Comma-separated Telegram ids of the service owners: owner panel, access to every client, free access for their own channels |
| `SUPPORT_CONTACT` | Where clients write about payments, shown in `/paysupport`, for example `@dobriy_support` |
| `TIMEZONE` | Time zone for daily and hourly statistics, default `Europe/Warsaw` |
| `IMAGE_TAG` | Image version to run; set by the deploy workflow |
| `BACKUP_DIR` | Where database dumps are written, default `./backups` |
| `POSTGRES_PASSWORD`, `AIRFLOW_DB_PASSWORD`, `GRAFANA_DB_PASSWORD` | Database passwords |
| `AIRFLOW_ADMIN_USER`, `AIRFLOW_ADMIN_PASSWORD` | Airflow UI login |
| `AIRFLOW_FERNET_KEY`, `AIRFLOW_API_SECRET_KEY`, `AIRFLOW_JWT_SECRET` | Airflow secrets |
| `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD` | Grafana login |
| `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET` | Twitch application for live detection, schedule, clips and the subscriber chat |
| `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET` | Kick application for live detection |
| `YOUTUBE_API_KEY` | YouTube Data API key for live streams and new videos |
| `TOKEN_KEY` | Encryption key for viewers' Twitch tokens, generated by `make env`. Changing it signs every viewer out |

Platform keys are optional: a platform without keys is shown to streamers as unavailable, everything else keeps working.

### Streaming platform keys

- **Twitch**: open the [Twitch developer console](https://dev.twitch.tv/console/apps), register an application with the OAuth redirect URL `http://localhost` and the client type "Confidential", then copy the client ID and create a client secret. The subscriber chat signs viewers in with the device code flow, so the application needs no public web address.
- **Kick**: in [Kick settings](https://kick.com/settings/developer) create an application in the Developer tab and copy its client ID and secret.
- **YouTube**: in the [Google Cloud console](https://console.cloud.google.com/apis/library/youtube.googleapis.com) enable the YouTube Data API v3 and create an API key under Credentials. The bot reads the public feed of each channel and asks the API only about the newest videos, so the default quota of 10,000 units per day covers hundreds of channels.

Limits of the platforms: YouTube channel memberships and Kick subscriptions cannot be checked by a bot, so the subscriber chat works with Twitch only; Kick has no public API for recordings and clips, so Kick streams end without a recording link.

`.env` is never committed and never leaves the server.

## Production

### 1. Server

The server is described in `infra/terraform`: an Ubuntu 24.04 server (`cx33` by default: 4 vCPU, 8 GB), a data volume mounted at `/srv/dobriy` that holds Docker data, the database and backups, a firewall that only lets SSH in, optional Hetzner daily backups, and cloud-init that installs Docker, hardens SSH and creates the `dobriy` user.

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
export TF_VAR_hcloud_token=...
terraform init
terraform apply
```

`admin_cidrs` limits SSH to your networks. GitHub-hosted runners have no fixed addresses, so to deploy from GitHub Actions either set `admin_cidrs = ["0.0.0.0/0", "::/0"]` (SSH stays key-only and fail2ban is on) or use a self-hosted runner.

The Terraform state holds the server details; keep it out of git. For a team, store it in an S3-compatible bucket such as Hetzner Object Storage with the `s3` backend.

### 2. First start

```bash
ssh dobriy@SERVER
cd /srv/dobriy/app
git clone https://github.com/Dobriy15/dobriy-manager.git .
make env
nano .env
make up
```

Afterwards every push to `main` that passes CI is deployed automatically.

### 3. Continuous deployment

| Workflow | Trigger | What it does |
|---|---|---|
| `CI` | push, pull request | Ruff lint and format, migrations up, check, down and up on PostgreSQL, end-to-end tests on SQLite and PostgreSQL, Airflow DAG import and a real `analytics_marts` run, `terraform validate`, `promtool check config`, dashboards in sync, `docker compose config`, image builds |
| `Deploy` | CI succeeded on `main`, or manual | Builds and pushes both images to GHCR tagged with the commit, copies the stack files to the server, pulls, restarts and waits until the bot reports healthy |

Repository settings → Environments → `production`, secrets:

| Secret | Value |
|---|---|
| `DEPLOY_HOST` | Server IP from `terraform output ipv4` |
| `DEPLOY_USER` | `dobriy` |
| `DEPLOY_SSH_KEY` | Private key of a deploy key whose public part is in `~dobriy/.ssh/authorized_keys` |
| `DEPLOY_KNOWN_HOSTS` | Output of `ssh-keyscan SERVER` |

### 4. Web interfaces

Grafana, Airflow and Prometheus listen on `127.0.0.1` only. Open them through an SSH tunnel:

```bash
ssh -N -L 3000:127.0.0.1:3000 -L 8080:127.0.0.1:8080 -L 9090:127.0.0.1:9090 dobriy@SERVER
```

Then Grafana is at http://localhost:3000, Airflow at http://localhost:8080 and Prometheus at http://localhost:9090.

### 5. Backups and restore

Dumps are written daily to `BACKUP_DIR` on the data volume. `make backup` makes one now. To restore:

```bash
make restore FILE=backups/dobriy-20260101T031700.dump
```

For protection against losing the whole server, keep Hetzner backups on and copy the dumps off the server, for example to a Hetzner Storage Box.

### 6. Database migrations

Change `dobriy/db.py`, then generate and review a migration:

```bash
DATABASE_URL=postgresql+asyncpg://... alembic revision --autogenerate -m "what changed"
```

Migrations run automatically before the bot starts.

## License

Private project. All rights reserved.
