import sqlite3
import time
from datetime import timedelta
from pathlib import Path

from config import local_now

STAT_KINDS = (
    "join",
    "approved",
    "approve_failed",
    "welcome_failed",
    "left",
    "grp_msg",
    "grp_join",
    "grp_left",
    "mod_link",
    "mod_forward",
    "mod_stopword",
    "mod_channel",
    "mod_flood",
    "mod_mute",
)


def today() -> str:
    return local_now().strftime("%Y-%m-%d")


def since(days: int) -> str:
    return (local_now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")


class Storage:
    def __init__(self, path: Path, default_stopwords: tuple[str, ...] = (), default_settings: dict[str, str] | None = None):
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS stats (
                day TEXT NOT NULL, kind TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, kind));
            CREATE TABLE IF NOT EXISTS pending (
                user_id INTEGER PRIMARY KEY, username TEXT, approve_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS stopwords (word TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS strikes (user_id INTEGER NOT NULL, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS activity (
                day TEXT NOT NULL, user_id INTEGER NOT NULL, name TEXT NOT NULL,
                messages INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, user_id));
            CREATE TABLE IF NOT EXISTS hours (
                day TEXT NOT NULL, hour INTEGER NOT NULL, count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, hour));
            CREATE TABLE IF NOT EXISTS cleanup (
                chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, delete_at REAL NOT NULL,
                PRIMARY KEY (chat_id, message_id));
            CREATE TABLE IF NOT EXISTS violators (
                day TEXT NOT NULL, user_id INTEGER NOT NULL, name TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, user_id));
            """
        )
        self._defaults = dict(default_settings or {})
        self._seed_stopwords(default_stopwords)

    def _seed_stopwords(self, words: tuple[str, ...]) -> None:
        if self.conn.execute("SELECT 1 FROM meta WHERE key = 'stopwords_seeded'").fetchone():
            return
        self.conn.executemany("INSERT OR IGNORE INTO stopwords (word) VALUES (?)", [(w,) for w in words])
        self.conn.execute("INSERT INTO meta (key, value) VALUES ('stopwords_seeded', '1')")

    def close(self) -> None:
        self.conn.close()

    def setting(self, key: str) -> str:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else self._defaults[key]

    def enabled(self, key: str) -> bool:
        return self.setting(key) == "1"

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))

    def toggle(self, key: str) -> bool:
        value = not self.enabled(key)
        self.set_setting(key, "1" if value else "0")
        return value

    def incr(self, kind: str) -> None:
        self.conn.execute(
            "INSERT INTO stats (day, kind, count) VALUES (?, ?, 1)"
            " ON CONFLICT(day, kind) DO UPDATE SET count = count + 1",
            (today(), kind),
        )

    def day_count(self, day: str, kind: str) -> int:
        row = self.conn.execute("SELECT count FROM stats WHERE day = ? AND kind = ?", (day, kind)).fetchone()
        return row[0] if row else 0

    def period(self, days: int | None) -> dict[str, int]:
        query, params = self._period_filter(days)
        rows = self.conn.execute(f"SELECT kind, SUM(count) FROM stats {query} GROUP BY kind", params)
        result = dict.fromkeys(STAT_KINDS, 0)
        result.update(dict(rows))
        return result

    def record_message(self, user_id: int, name: str) -> None:
        now = local_now()
        day = now.strftime("%Y-%m-%d")
        self.incr("grp_msg")
        self.conn.execute(
            "INSERT INTO activity (day, user_id, name, messages) VALUES (?, ?, ?, 1)"
            " ON CONFLICT(day, user_id) DO UPDATE SET messages = messages + 1, name = excluded.name",
            (day, user_id, name),
        )
        self.conn.execute(
            "INSERT INTO hours (day, hour, count) VALUES (?, ?, 1)"
            " ON CONFLICT(day, hour) DO UPDATE SET count = count + 1",
            (day, now.hour),
        )

    def active_users(self, days: int | None) -> int:
        query, params = self._period_filter(days)
        return self.conn.execute(f"SELECT COUNT(DISTINCT user_id) FROM activity {query}", params).fetchone()[0]

    def top_users(self, days: int | None, limit: int = 5) -> list[tuple[str, int]]:
        return self._top("activity", "messages", days, limit)

    def peak_hour(self, days: int | None) -> int | None:
        query, params = self._period_filter(days)
        row = self.conn.execute(
            f"SELECT hour, SUM(count) AS total FROM hours {query} GROUP BY hour ORDER BY total DESC LIMIT 1", params
        ).fetchone()
        return row[0] if row else None

    def record_violation(self, user_id: int, name: str) -> None:
        self.conn.execute(
            "INSERT INTO violators (day, user_id, name, count) VALUES (?, ?, ?, 1)"
            " ON CONFLICT(day, user_id) DO UPDATE SET count = count + 1, name = excluded.name",
            (today(), user_id, name),
        )

    def top_violators(self, days: int | None, limit: int = 5) -> list[tuple[str, int]]:
        return self._top("violators", "count", days, limit)

    def _top(self, table: str, column: str, days: int | None, limit: int) -> list[tuple[str, int]]:
        query, params = self._period_filter(days)
        return self.conn.execute(
            f"SELECT MAX(name), SUM({column}) AS total FROM {table} {query}"
            f" GROUP BY user_id ORDER BY total DESC LIMIT ?",
            (*params, limit),
        ).fetchall()

    @staticmethod
    def _period_filter(days: int | None) -> tuple[str, tuple]:
        if days is None:
            return "", ()
        return "WHERE day >= ?", (since(days),)

    def add_cleanup(self, chat_id: int, message_id: int, delete_at: float) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO cleanup (chat_id, message_id, delete_at) VALUES (?, ?, ?)",
            (chat_id, message_id, delete_at),
        )

    def remove_cleanup(self, chat_id: int, message_id: int) -> None:
        self.conn.execute("DELETE FROM cleanup WHERE chat_id = ? AND message_id = ?", (chat_id, message_id))

    def all_cleanups(self) -> list[tuple[int, int, float]]:
        return self.conn.execute("SELECT chat_id, message_id, delete_at FROM cleanup").fetchall()

    def add_pending(self, user_id: int, username: str | None, approve_at: float) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO pending (user_id, username, approve_at) VALUES (?, ?, ?)",
            (user_id, username, approve_at),
        )

    def remove_pending(self, user_id: int) -> None:
        self.conn.execute("DELETE FROM pending WHERE user_id = ?", (user_id,))

    def all_pending(self) -> list[tuple[int, str | None, float]]:
        return self.conn.execute("SELECT user_id, username, approve_at FROM pending").fetchall()

    def pending_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM pending").fetchone()[0]

    def stopwords(self) -> list[str]:
        return [row[0] for row in self.conn.execute("SELECT word FROM stopwords ORDER BY word")]

    def add_stopword(self, word: str) -> bool:
        return self.conn.execute("INSERT OR IGNORE INTO stopwords (word) VALUES (?)", (word,)).rowcount > 0

    def remove_stopword(self, word: str) -> bool:
        return self.conn.execute("DELETE FROM stopwords WHERE word = ?", (word,)).rowcount > 0

    def add_strike(self, user_id: int, window: float) -> int:
        now = time.time()
        self.conn.execute("DELETE FROM strikes WHERE at < ?", (now - window,))
        self.conn.execute("INSERT INTO strikes (user_id, at) VALUES (?, ?)", (user_id, now))
        return self.conn.execute("SELECT COUNT(*) FROM strikes WHERE user_id = ?", (user_id,)).fetchone()[0]
