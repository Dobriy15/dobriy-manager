import os
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
DB_PATH = DATA_DIR / "bot.db"

PATTERN = re.compile(
    r"^(\d{4}-\d{2}-\d{2}) [\d:,]+ \| INFO \| "
    r"(JOIN REQUEST|APPROVED(?: \(delayed\))?|MEMBER LEFT) \|"
)
KINDS = {"JOIN REQUEST": "join", "APPROVED": "approved", "APPROVED (delayed)": "approved", "MEMBER LEFT": "left"}


def main(paths: list[str]) -> None:
    if not paths:
        sys.exit("Usage: python import_log_stats.py <bot.log> [more logs...]")

    counts: Counter[tuple[str, str]] = Counter()
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = PATTERN.match(line)
                if m:
                    counts[(m.group(1), KINDS[m.group(2)])] += 1

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS stats ("
        " day TEXT NOT NULL, kind TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0,"
        " PRIMARY KEY (day, kind))"
    )
    with conn:
        conn.executemany(
            "INSERT INTO stats (day, kind, count) VALUES (?, ?, ?)"
            " ON CONFLICT(day, kind) DO UPDATE SET count = excluded.count",
            [(day, kind, n) for (day, kind), n in counts.items()],
        )
    conn.close()

    totals = Counter()
    for (_, kind), n in counts.items():
        totals[kind] += n
    days = len({day for day, _ in counts})
    print(
        f"Imported {days} days: {totals['join']} requests, "
        f"{totals['approved']} approved, {totals['left']} left -> {DB_PATH}"
    )


if __name__ == "__main__":
    main(sys.argv[1:])
