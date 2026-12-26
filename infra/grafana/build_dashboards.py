import json
from itertools import count
from pathlib import Path

OUT = Path(__file__).resolve().parent / "dashboards"
PROMETHEUS = {"type": "prometheus", "uid": "prometheus"}
ANALYTICS = {"type": "grafana-postgresql-datasource", "uid": "analytics"}
CLIENT_FILTER = "(${client} = 0 OR tenant_id = ${client})"


class Layout:
    def __init__(self) -> None:
        self.ids = count(1)
        self.x = 0
        self.y = 0
        self.row_height = 0

    def place(self, width: int, height: int) -> dict:
        if self.x + width > 24:
            self.x, self.y, self.row_height = 0, self.y + self.row_height, 0
        pos = {"x": self.x, "y": self.y, "w": width, "h": height}
        self.x += width
        self.row_height = max(self.row_height, height)
        return pos

    def row(self, title: str) -> dict:
        self.x, self.y, self.row_height = 0, self.y + self.row_height, 0
        panel = {"type": "row", "title": title, "id": next(self.ids), "collapsed": False}
        panel["gridPos"] = {"x": 0, "y": self.y, "w": 24, "h": 1}
        self.y += 1
        return panel


def prom(expr: str, legend: str = "") -> dict:
    return {"datasource": PROMETHEUS, "expr": expr, "legendFormat": legend, "refId": "A"}


def sql(query: str, fmt: str = "time_series") -> dict:
    return {
        "datasource": ANALYTICS,
        "rawQuery": True,
        "editorMode": "code",
        "format": fmt,
        "rawSql": query,
        "refId": "A",
    }


def total(column: str, source: str) -> str:
    return f"SELECT coalesce(sum({column}), 0) AS value {source}"


def panel(layout: Layout, kind: str, title: str, targets: list, width: int, height: int, **extra) -> dict:
    data = {
        "type": kind,
        "title": title,
        "id": next(layout.ids),
        "gridPos": layout.place(width, height),
        "datasource": targets[0]["datasource"],
        "targets": [dict(target, refId=chr(65 + i)) for i, target in enumerate(targets)],
    }
    data.update(extra)
    return data


def stat(layout: Layout, title: str, target: dict, unit: str = "short", width: int = 4) -> dict:
    return panel(
        layout,
        "stat",
        title,
        [target],
        width,
        4,
        fieldConfig={"defaults": {"unit": unit, "color": {"mode": "fixed", "fixedColor": "text"}}, "overrides": []},
        options={"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "none", "graphMode": "area"},
    )


def series(
    layout: Layout, title: str, targets: list, unit: str = "short", width: int = 12, stacked: bool = False
) -> dict:
    custom = {"lineWidth": 2, "fillOpacity": 10, "showPoints": "never"}
    if stacked:
        custom.update({"stacking": {"mode": "normal"}, "drawStyle": "bars", "fillOpacity": 80})
    return panel(
        layout,
        "timeseries",
        title,
        targets,
        width,
        8,
        fieldConfig={"defaults": {"unit": unit, "custom": custom}, "overrides": []},
        options={"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
    )


def dashboard(uid: str, title: str, panels: list, time_from: str, variables: list | None = None) -> dict:
    return {
        "uid": uid,
        "title": title,
        "tags": ["dobriy-manager"],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "editable": False,
        "graphTooltip": 1,
        "refresh": "1m",
        "time": {"from": time_from, "to": "now"},
        "templating": {"list": variables or []},
        "annotations": {"list": []},
        "panels": panels,
    }


def operations() -> dict:
    lay = Layout()
    panels = [
        lay.row("Bot"),
        stat(lay, "Bot up", prom('max(up{job="bot"})'), "bool_yes_no"),
        stat(lay, "Connected channels", prom('sum(dobriy_connected_chats{kind="channel"})')),
        stat(lay, "Connected chats", prom('sum(dobriy_connected_chats{kind="group"})')),
        stat(lay, "Pending approvals", prom("sum(dobriy_pending_approvals)")),
        stat(lay, "Updates per minute", prom("sum(rate(dobriy_updates_total[5m])) * 60")),
        stat(lay, "Errors in 24h", prom("sum(increase(dobriy_telegram_errors_total[24h]))")),
        series(
            lay,
            "Telegram updates by type",
            [prom("sum by (type) (rate(dobriy_updates_total[5m])) * 60", "{{type}}")],
            "short",
        ),
        series(
            lay,
            "Bot events by kind",
            [prom("sum by (kind) (increase(dobriy_events_total[15m]))", "{{kind}}")],
            stacked=True,
        ),
        series(
            lay,
            "Errors and watchdog failures",
            [
                prom("sum by (kind) (increase(dobriy_telegram_errors_total[15m]))", "{{kind}}"),
                prom("sum(increase(dobriy_watchdog_failures_total[15m]))", "watchdog"),
            ],
        ),
        series(
            lay,
            "Bot process",
            [
                prom('process_resident_memory_bytes{job="bot"}', "memory"),
            ],
            "bytes",
        ),
        lay.row("Server"),
        series(
            lay, "CPU usage", [prom('1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m]))', "cpu")], "percentunit", 8
        ),
        series(
            lay,
            "Memory available",
            [prom("node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes", "available")],
            "percentunit",
            8,
        ),
        series(
            lay,
            "Disk free",
            [
                prom(
                    'node_filesystem_avail_bytes{mountpoint="/",fstype!="rootfs"}'
                    ' / node_filesystem_size_bytes{mountpoint="/",fstype!="rootfs"}',
                    "{{mountpoint}}",
                )
            ],
            "percentunit",
            8,
        ),
        lay.row("PostgreSQL"),
        stat(lay, "PostgreSQL up", prom("max(pg_up)"), "bool_yes_no"),
        stat(lay, "Database size", prom('pg_database_size_bytes{datname="dobriy"}'), "bytes"),
        stat(lay, "Connections", prom("sum(pg_stat_activity_count)")),
        stat(lay, "Airflow DB size", prom('pg_database_size_bytes{datname="airflow"}'), "bytes", 12),
        series(lay, "Connections by state", [prom("sum by (state) (pg_stat_activity_count)", "{{state}}")]),
        series(
            lay,
            "Transactions per second",
            [
                prom('rate(pg_stat_database_xact_commit{datname="dobriy"}[5m])', "commit"),
                prom('rate(pg_stat_database_xact_rollback{datname="dobriy"}[5m])', "rollback"),
            ],
        ),
    ]
    return dashboard("dobriy-operations", "Dobriy Manager: Operations", panels, "now-24h")


def business() -> dict:
    lay = Layout()
    client = {
        "name": "client",
        "label": "Client",
        "type": "query",
        "datasource": ANALYTICS,
        "query": (
            "SELECT 'All clients' AS __text, 0 AS __value UNION ALL "
            "SELECT coalesce(channel_title, group_title, 'Client ' || tenant_id) || ' #' || tenant_id, tenant_id "
            "FROM analytics.tenant_overview"
        ),
        "refresh": 1,
        "current": {"text": "All clients", "value": "0"},
        "includeAll": False,
        "multi": False,
        "sort": 0,
    }
    daily = "FROM analytics.daily_tenant_metrics WHERE $__timeFilter(day) AND " + CLIENT_FILTER
    panels = [
        lay.row("Platform"),
        stat(lay, "Clients", sql("SELECT count(*) AS value FROM analytics.tenant_overview", "table")),
        stat(
            lay,
            "Active clients, 7 days",
            sql(
                "SELECT count(*) AS value FROM analytics.tenant_overview WHERE last_activity_day > current_date - 7",
                "table",
            ),
        ),
        stat(
            lay,
            "Bot paused",
            sql("SELECT count(*) AS value FROM analytics.tenant_overview WHERE NOT bot_enabled", "table"),
        ),
        stat(lay, "Join requests", sql(total("join_requests", daily), "table")),
        stat(lay, "Net growth", sql(total("net_growth", daily), "table")),
        stat(lay, "Moderation actions", sql(total("moderation_actions", daily), "table")),
        series(
            lay,
            "Clients over time",
            [
                sql(
                    'SELECT day::timestamp AS time, tenants_total AS "Clients", tenants_active AS "Active" '
                    "FROM analytics.platform_daily WHERE $__timeFilter(day) ORDER BY 1"
                )
            ],
            width=24,
        ),
        lay.row("Revenue"),
        stat(
            lay,
            "Paying clients",
            sql("SELECT count(*) AS value FROM analytics.tenant_overview WHERE access = 'paid'", "table"),
        ),
        stat(
            lay,
            "In free trial",
            sql("SELECT count(*) AS value FROM analytics.tenant_overview WHERE access = 'trial'", "table"),
        ),
        stat(
            lay,
            "Auto-renewal on",
            sql("SELECT count(*) AS value FROM analytics.tenant_overview WHERE auto_renew", "table"),
        ),
        stat(
            lay,
            "Revenue, Stars",
            sql(
                "SELECT coalesce(sum(revenue_stars), 0) AS value FROM analytics.platform_daily "
                "WHERE $__timeFilter(day)",
                "table",
            ),
        ),
        stat(
            lay,
            "Revenue, USD",
            sql(
                "SELECT round(coalesce(sum(revenue_stars), 0) * 0.013) AS value FROM analytics.platform_daily "
                "WHERE $__timeFilter(day)",
                "table",
            ),
            "currencyUSD",
        ),
        stat(
            lay,
            "Ended, not renewed",
            sql("SELECT count(*) AS value FROM analytics.tenant_overview WHERE access = 'expired'", "table"),
        ),
        series(
            lay,
            "Revenue per day, Stars",
            [
                sql(
                    'SELECT day::timestamp AS time, revenue_stars AS "Stars" '
                    "FROM analytics.platform_daily WHERE $__timeFilter(day) ORDER BY 1"
                )
            ],
            stacked=True,
        ),
        series(
            lay,
            "Paying and trial clients",
            [
                sql(
                    'SELECT day::timestamp AS time, paying_clients AS "Paying", trial_clients AS "Trial" '
                    "FROM analytics.platform_daily WHERE $__timeFilter(day) ORDER BY 1"
                )
            ],
        ),
        lay.row("Channel growth"),
        series(
            lay,
            "Join requests and approvals",
            [
                sql(
                    'SELECT day::timestamp AS time, sum(join_requests) AS "Join requests", '
                    'sum(approved) AS "Approved", sum(approve_failed) AS "Failed" ' + daily + " GROUP BY 1 ORDER BY 1"
                )
            ],
            stacked=True,
        ),
        series(
            lay,
            "Net subscriber growth",
            [
                sql(
                    'SELECT day::timestamp AS time, sum(approved) AS "Joined", -sum(left_channel) AS "Left", '
                    'sum(net_growth) AS "Net" ' + daily + " GROUP BY 1 ORDER BY 1"
                )
            ],
        ),
        lay.row("Chat activity"),
        series(
            lay,
            "Messages and active members",
            [
                sql(
                    'SELECT day::timestamp AS time, sum(messages) AS "Messages", '
                    'sum(active_users) AS "Active members" ' + daily + " GROUP BY 1 ORDER BY 1"
                )
            ],
        ),
        panel(
            lay,
            "barchart",
            "Messages by hour, last 30 days",
            [
                sql(
                    "SELECT lpad(hour::text, 2, '0') || ':00' AS hour, sum(messages_30d) AS messages "
                    "FROM analytics.hourly_activity WHERE " + CLIENT_FILTER + " GROUP BY hour ORDER BY hour",
                    "table",
                )
            ],
            12,
            8,
            options={"xField": "hour", "legend": {"showLegend": False}, "showValue": "never"},
        ),
        series(
            lay,
            "Chat members joined and left",
            [
                sql(
                    'SELECT day::timestamp AS time, sum(chat_joins) AS "Joined chat", '
                    'sum(chat_left) AS "Left chat" ' + daily + " GROUP BY 1 ORDER BY 1"
                )
            ],
        ),
        series(
            lay,
            "Moderation",
            [
                sql(
                    'SELECT day::timestamp AS time, sum(moderation_actions) AS "Removed messages", '
                    'sum(mutes) AS "Mutes" ' + daily + " GROUP BY 1 ORDER BY 1"
                )
            ],
            stacked=True,
        ),
        lay.row("Clients"),
        panel(
            lay,
            "table",
            "Clients, last 30 days",
            [
                sql(
                    'SELECT tenant_id AS "ID", channel_title AS "Channel", group_title AS "Chat", lang AS "Lang", '
                    'bot_enabled AS "Running", access AS "Access", access_until AS "Until", '
                    'auto_renew AS "Auto-renewal", stars_total AS "Stars paid", '
                    'join_requests_30d AS "Join requests", approved_30d AS "Approved", '
                    'left_channel_30d AS "Left", messages_30d AS "Messages", '
                    'moderation_actions_30d AS "Moderation", last_activity_day AS "Last activity", '
                    'created_at AS "Since" FROM analytics.tenant_overview WHERE '
                    + CLIENT_FILTER
                    + " ORDER BY join_requests_30d DESC, messages_30d DESC",
                    "table",
                )
            ],
            24,
            10,
            options={"showHeader": True, "cellHeight": "sm"},
        ),
    ]
    return dashboard("dobriy-business", "Dobriy Manager: Business", panels, "now-30d", [client])


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for name, board in (("operations", operations()), ("business", business())):
        (OUT / f"{name}.json").write_text(json.dumps(board, indent=2, ensure_ascii=False) + "\n")
        print(f"{name}.json: {sum(1 for p in board['panels'] if p['type'] != 'row')} panels")


if __name__ == "__main__":
    main()
