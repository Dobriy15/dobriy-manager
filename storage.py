import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

STAT_KINDS = (
    "join",
    "approved",
    "left",
    "mod_link",
    "mod_stopword",
    "mod_channel",
    "mod_flood",
    "mod_mute",
)


class Storage:
    def __init__(self, path: Path, default_stopwords: tuple[str, ...] = ()):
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
            """
        )
        self._seed_stopwords(default_stopwords)

    def _seed_stopwords(self, words: tuple[str, ...]) -> None:
        if self.conn.execute("SELECT 1 FROM meta WHERE key = 'stopwords_seeded'").fetchone():
            return
        self.conn.executemany(
            "INSERT OR IGNORE INTO stopwords (word) VALUES (?)", [(w,) for w in words]
        )
        self.conn.execute("INSERT INTO meta (key, value) VALUES ('stopwords_seeded', '1')")

    def close(self) -> None:
        self.conn.close()

    def incr(self, kind: str) -> None:
        day = datetime.now().strftime("%Y-%m-%d")
        self.conn.execute(
            "INSERT INTO stats (day, kind, count) VALUES (?, ?, 1)"
            " ON CONFLICT(day, kind) DO UPDATE SET count = count + 1",
            (day, kind),
        )

    def day_count(self, day: str, kind: str) -> int:
        row = self.conn.execute(
            "SELECT count FROM stats WHERE day = ? AND kind = ?", (day, kind)
        ).fetchone()
        return row[0] if row else 0

    def period(self, days: int | None) -> dict[str, int]:
        if days is None:
            rows = self.conn.execute("SELECT kind, SUM(count) FROM stats GROUP BY kind")
        else:
            since = (datetime.now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
            rows = self.conn.execute(
                "SELECT kind, SUM(count) FROM stats WHERE day >= ? GROUP BY kind", (since,)
            )
        result = dict.fromkeys(STAT_KINDS, 0)
        result.update(dict(rows))
        return result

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
        cursor = self.conn.execute("INSERT OR IGNORE INTO stopwords (word) VALUES (?)", (word,))
        return cursor.rowcount > 0

    def remove_stopword(self, word: str) -> bool:
        cursor = self.conn.execute("DELETE FROM stopwords WHERE word = ?", (word,))
        return cursor.rowcount > 0

    def add_strike(self, user_id: int, window: float) -> int:
        now = time.time()
        self.conn.execute("DELETE FROM strikes WHERE at < ?", (now - window,))
        self.conn.execute("INSERT INTO strikes (user_id, at) VALUES (?, ?)", (user_id, now))
        return self.conn.execute(
            "SELECT COUNT(*) FROM strikes WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
