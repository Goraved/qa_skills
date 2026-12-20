"""How much of the database's space is used, how fast it grows and when it runs out.

`python -m collector.storage` prints the report. The collector stores one measurement per day.
The limit is the plan's, read from DB_SIZE_LIMIT_MB (default 1024, the Neon free plan's 1 GB per project).
The host's history retention is billed on top and is not visible from SQL.
"""

import os
import sys
from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from collector import db

WARN, CRITICAL = 0.70, 0.85
MIN_FREE_BYTES = 20 * 1024 * 1024
GROWTH_WINDOW_DAYS = 30


def limit_bytes() -> int:
    return int(float(os.environ.get("DB_SIZE_LIMIT_MB", "1024")) * 1024 * 1024)


def measure(conn) -> tuple[int, dict]:
    total = conn.execute("select pg_database_size(current_database())").fetchone()[0]
    tables = conn.execute(
        "select relname, pg_total_relation_size(oid) from pg_class where relkind = 'r' "
        "and relnamespace = current_schema()::regnamespace"
    ).fetchall()
    return total, dict(tables)


def _has_history(conn) -> bool:
    return conn.execute("select to_regclass('storage_stats') is not null").fetchone()[0]


def record(conn, today=None) -> None:
    total, tables = measure(conn)
    conn.execute(
        "insert into storage_stats(day, db_bytes, tables) values (%s, %s, %s) on conflict (day) do update "
        "set measured_at = now(), db_bytes = excluded.db_bytes, tables = excluded.tables",
        (today or datetime.now(UTC).date(), total, Jsonb(tables)),
    )
    conn.commit()


def status(conn) -> dict:
    """Current size against the limit, growth per day over the stored history and the days left (None = unknown)."""
    total, tables = measure(conn)
    limit = limit_bytes()
    history = []
    if _has_history(conn):  # the site may be deployed before the collector has applied the migration
        history = conn.execute(
            "select day, db_bytes from storage_stats where day > current_date - %s order by day",
            (GROWTH_WINDOW_DAYS,),
        ).fetchall()
    per_day = days_left = None
    if len(history) >= 2:
        (first_day, first), (last_day, last) = history[0], history[-1]
        per_day = (last - first) / (last_day - first_day).days
        days_left = int((limit - total) / per_day) if per_day > 0 else None
    share = total / limit
    free = limit - total
    level = "critical" if share >= CRITICAL or free < MIN_FREE_BYTES else "warn" if share >= WARN else "ok"
    return {
        "bytes": total,
        "limit": limit,
        "share": round(100 * share, 1),
        "level": level,
        "per_day": per_day,
        "days_left": days_left,
        "tables": sorted(tables.items(), key=lambda kv: -kv[1]),
        "history": [(str(d), b) for d, b in history],
    }


def mb(value) -> str:
    return f"{value / 1048576:.1f} MB"


def main() -> int:
    with db.connect(os.environ["DATABASE_URL"]) as conn:
        s = status(conn)
    growth = f"{mb(s['per_day'])}/day, {s['days_left']} days left" if s["per_day"] else "growth unknown (needs 2 days)"
    print(f"{s['level'].upper()}: {mb(s['bytes'])} of {mb(s['limit'])} ({s['share']}%), {growth}")
    for name, size in s["tables"][:8]:
        print(f"  {name:32} {mb(size):>10}")
    return 1 if s["level"] == "critical" else 0


if __name__ == "__main__":
    sys.exit(main())
