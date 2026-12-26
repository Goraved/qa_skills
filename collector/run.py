"""Entry point: `python -m collector.run [--dry-run] [--only SOURCE]`. Exit code 1 means the corpus is not healthy."""

import argparse
import os
import sys
import threading
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

from collector import config, db, details, storage
from collector.feeds import FeedError
from collector.http import Fetcher, RateLimited
from collector.lists import fetch_query


class DrySink:
    """Prints what would be stored; touches no database."""

    def __init__(self):
        self.totals = Counter()

    def record(self, q, status, items, limit, saturated, error):
        self.totals["seen"] += len(items)
        print(
            f"{q.query_id:42} http={status} items={len(items):3} limit={limit} saturated={saturated} "
            f"{'ERROR ' + error if error else ''}"
        )


class DbSink:
    def __init__(self, conn, run_id):
        self.conn, self.run_id = conn, run_id
        self.totals = Counter()

    def record(self, q, status, items, limit, saturated, error):
        coverage = ("partial" if items else "failed") if error else "saturated" if saturated else "complete"
        with self.conn.transaction(), self.conn.cursor() as cur:
            for item in items:
                self.totals[db.ingest_item(cur, self.run_id, q.query_id, item)] += 1
            db.record_query_run(cur, self.run_id, q.query_id, status, len(items), limit, saturated, coverage, error)
        self.totals["seen"] += len(items)
        print(f"{q.query_id:42} http={status} items={len(items):3} saturated={saturated} {error or ''}")


def collect(fetcher, queries, limits, sink) -> bool:
    """Run root queries, expand a query's children only if it came back saturated. True if all healthy.

    Each source has its own host, so sources run side by side; inside one source requests stay one after another
    with the fetcher's pause. Writes to the sink are serialised.
    """
    by_source = defaultdict(list)
    for q in queries:
        by_source[q.source].append(q)
    writing = threading.Lock()
    with ThreadPoolExecutor(max_workers=len(by_source) or 1) as pool:
        results = pool.map(lambda own: _collect_source(fetcher, own, limits, sink, writing), by_source.values())
        return all(list(results))


def _collect_source(fetcher, queries, limits, sink, writing) -> bool:
    children, queue = defaultdict(list), deque()
    for q in queries:
        (children[q.parent].append(q) if q.parent else queue.append(q))
    ok = True
    while queue:
        q = queue.popleft()
        status, items, error, blocked = None, [], None, False
        try:
            status, items, error = fetch_query(fetcher, q)
        except RateLimited:
            blocked, error = True, "rate limited (429), source skipped for this run"
        except (OSError, FeedError) as exc:
            error = str(exc)[:300]
        if q.parent is None and not error and not items:
            error = "root query returned 0 items (feed changed or empty)"
        limit = q.limit or limits[q.source]
        saturated = len(items) >= limit
        with writing:
            sink.record(q, status, items, limit, saturated, error)
        # a failing child slice or list page is a coverage gap, not a failed run: the RSS stays the baseline
        ok &= error is None or q.parent is not None or q.kind != "feed"
        if blocked:
            break
        if saturated:
            queue.extend(children[q.query_id])
    return ok


def enrich_sources(url, fetcher, run_id, sources) -> dict:
    """Detail pages of each source on its own connection, one host at a time per source."""

    def one(source):
        with db.connect(url) as conn:
            return source, dict(details.enrich(conn, fetcher, run_id, source))

    with ThreadPoolExecutor(max_workers=len(sources) or 1) as pool:
        return dict(pool.map(one, sources))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="fetch and parse only, no database")
    ap.add_argument("--only", choices=[s.name for s in config.SOURCES])
    ap.add_argument("--trigger", default=os.environ.get("GITHUB_EVENT_NAME", "manual"))
    args = ap.parse_args(argv)
    limits = {s.name: s.expected_limit for s in config.SOURCES}
    pick = lambda q: args.only in (None, q.source)
    fetcher = Fetcher()

    if args.dry_run:
        queries = [
            q
            for q in config.QUERIES
            if pick(q) and next(s for s in config.SOURCES if s.name == q.source).owner_decision in db.ALLOWED
        ]
        sink = DrySink()
        return 0 if collect(fetcher, queries, limits, sink) else 1

    conn = db.connect(os.environ["DATABASE_URL"])
    db.migrate(conn)
    db.sync_config(conn, config.SOURCES, config.QUERIES)
    queries = [
        q
        for q in (
            config.Query(i, s, u, p, k, lim if k != "feed" else None)
            for i, s, u, p, lim, k in db.runnable_queries(conn)
        )
        if pick(q)
    ]
    # the dataset is rebuilt once a day and one read costs ~0.7 GB; a failed read is retried by the next run
    queries = [q for q in queries if q.kind != "ats_dataset" or not db.completed_within(conn, q.query_id, 20)]
    run_id = db.start_run(conn, args.trigger)
    sink, ok, error = DbSink(conn, run_id), False, None
    try:
        ok = collect(fetcher, queries, limits, sink)
        conn.commit()  # the detail workers use their own connections and must see the new listings
        # only sources that passed the permission gate and --only
        wanted = [source for source in details.EXTRACTORS if any(q.source == source for q in queries)]
        for source, counts in enrich_sources(os.environ["DATABASE_URL"], fetcher, run_id, wanted).items():
            print(f"{source} details:", counts)
    except Exception as exc:
        error = repr(exc)[:500]
        conn.rollback()
        raise
    finally:
        t = sink.totals
        db.finish_run(conn, run_id, ok, t["seen"], t["new"], t["changed"], error)
    print(f"run {run_id}: seen={t['seen']} new={t['new']} changed={t['changed']} ok={ok}")
    storage.record(conn)
    space = storage.status(conn)
    print(
        f"storage: {space['level']}, {storage.mb(space['bytes'])} of {storage.mb(space['limit'])} ({space['share']}%)"
    )
    # running out of space must turn the run red before writes start failing
    return 0 if ok and space["level"] != "critical" else 1


if __name__ == "__main__":
    sys.exit(main())
