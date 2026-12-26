"""Corpus health check: `python -m collector.health`. Exit 1 = collection is stale or degraded.

Runs on its own schedule, so a silently skipped or failing collect job still turns red.
"""

import os
import statistics
import sys

from collector import db, market, storage

MAX_AGE_HOURS = 14  # collect runs 3x/day (~7 h apart); 14 h = two missed runs
MIN_DROP_RATIO = 0.5  # latest ok run saw < half of the recent median
HISTORY = 7
MARKET_MAX_AGE_HOURS = 72  # read once a day; the sites drop their oldest month, so a long gap loses data


def check(conn) -> list[str]:
    """Return a list of problems; empty list = healthy."""
    with conn.cursor() as cur:
        cur.execute(
            "select extract(epoch from now() - max(finished_at)) / 3600 from collection_runs where status = 'ok'"
        )
        age = cur.fetchone()[0]
        cur.execute(
            "select items_seen from collection_runs where status = 'ok' order by run_id desc limit %s", (HISTORY + 1,)
        )
        seen = [row[0] for row in cur.fetchall()]
    if age is None:
        return ["no successful collection run yet"]
    problems = []
    if age > MAX_AGE_HOURS:
        problems.append(f"last successful run finished {age:.1f} h ago (limit {MAX_AGE_HOURS} h)")
    if seen[0] == 0:
        problems.append("last successful run saw 0 items")
    elif len(seen) > 3:
        median = statistics.median(seen[1:])
        if seen[0] < median * MIN_DROP_RATIO:
            problems.append(f"last run saw {seen[0]} items, recent median is {median:.0f}")
    return problems


def check_space(conn) -> list[str]:
    s = storage.status(conn)
    if s["level"] == "warn":
        print(f"WARNING: database is at {s['share']}% of the limit")
    if s["level"] != "critical":
        return []
    return [f"database is at {s['share']}% of the limit ({storage.mb(s['limit'] - s['bytes'])} free)"]


def check_market(conn) -> list[str]:
    """The collect job goes on when the market pages fail, so a lasting failure must turn red here."""
    if not conn.execute("select to_regclass('market_series') is not null").fetchone()[0]:
        return []  # the collect job has not applied the migration yet
    ages = dict(
        conn.execute("select source, extract(epoch from now() - max(observed_at)) / 3600 from market_series group by 1")
    )
    return [
        f"market figures of {source} are {ages[source]:.0f} h old (limit {MARKET_MAX_AGE_HOURS} h)"
        if source in ages
        else f"no market figures of {source} yet"
        for source in market.allowed(conn)
        if ages.get(source, MARKET_MAX_AGE_HOURS + 1) > MARKET_MAX_AGE_HOURS
    ]


def main() -> int:
    conn = db.connect(os.environ["DATABASE_URL"])
    problems = check(conn) + check_space(conn) + check_market(conn)
    for p in problems:
        print(f"UNHEALTHY: {p}")
    if not problems:
        print("healthy")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
