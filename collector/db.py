"""Postgres access: migrations, config sync, append-only ingest."""
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
ALLOWED = ("approved", "approved_limited")


def connect(url: str, **kwargs) -> psycopg.Connection:
    # prepare_threshold=None: the Neon pooled endpoint (pgbouncer) rejects server-side prepared statements
    return psycopg.connect(url, prepare_threshold=None, **kwargs)


def migrate(conn) -> list[str]:
    applied = []
    with conn.cursor() as cur:
        cur.execute("create table if not exists schema_migrations("
                    "version text primary key, applied_at timestamptz not null default now())")
        cur.execute("select version from schema_migrations")
        done = {row[0] for row in cur.fetchall()}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in done:
                cur.execute(path.read_text())
                cur.execute("insert into schema_migrations(version) values (%s)", (path.name,))
                applied.append(path.name)
    conn.commit()
    return applied


def sync_config(conn, sources, queries):
    """Code is the source of truth for urls and limits; the DB keeps `permission_status` and `enabled`."""
    with conn.cursor() as cur:
        for s in sources:
            cur.execute(
                "insert into source_registry(source, host, permission_status, notes) values (%s,%s,%s,%s) "
                "on conflict (source) do update set host = excluded.host, notes = excluded.notes",
                (s.name, s.host, s.permission_status, s.notes))
        limits = {s.name: s.expected_limit for s in sources}
        for q in queries:  # parents come before children in config order
            cur.execute(
                "insert into source_queries(query_id, source, url, parent_query_id, expected_limit) "
                "values (%s,%s,%s,%s,%s) on conflict (query_id) do update set "
                "url = excluded.url, parent_query_id = excluded.parent_query_id, expected_limit = excluded.expected_limit",
                (q.query_id, q.source, q.url, q.parent, limits[q.source]))
    conn.commit()


def runnable_queries(conn):
    """Enabled queries of sources whose permission_status allows collection, as (query_id, source, url, parent, limit)."""
    with conn.cursor() as cur:
        cur.execute(
            "select q.query_id, q.source, q.url, q.parent_query_id, q.expected_limit "
            "from source_queries q join source_registry s using (source) "
            "where q.enabled and s.permission_status = any(%s) order by q.query_id", (list(ALLOWED),))
        return cur.fetchall()


def start_run(conn, trigger) -> int:
    with conn.cursor() as cur:
        cur.execute("insert into collection_runs(trigger) values (%s) returning run_id", (trigger,))
        run_id = cur.fetchone()[0]
    conn.commit()
    return run_id


def finish_run(conn, run_id, ok, seen, new, changed, error=None):
    with conn.cursor() as cur:
        cur.execute(
            "update collection_runs set finished_at = now(), status = %s, items_seen = %s, items_new = %s, "
            "items_changed = %s, error = %s where run_id = %s",
            ("ok" if ok else "failed", seen, new, changed, error, run_id))
    conn.commit()


def record_query_run(cur, run_id, query_id, http_status, count, limit, saturated, coverage, error):
    cur.execute(
        "insert into query_runs(run_id, query_id, http_status, response_count, source_limit, is_saturated, "
        "coverage_status, error) values (%s,%s,%s,%s,%s,%s,%s,%s)",
        (run_id, query_id, http_status, count, limit, saturated, coverage, error))


def ingest_item(cur, run_id, query_id, item) -> str:
    """Upsert the listing, append a raw row when the text is new. Returns 'new', 'changed' or 'unchanged'."""
    cur.execute(
        "insert into listings(source, external_id, url, title, company_slug, published_at, current_hash, first_query_id) "
        "values (%s,%s,%s,%s,%s,%s,%s,%s) "
        "on conflict (source, external_id) do update set last_seen_at = now(), url = excluded.url, "
        "title = excluded.title, published_at = coalesce(excluded.published_at, listings.published_at), "
        "last_content_changed_at = case when listings.current_hash is distinct from excluded.current_hash "
        "then now() else listings.last_content_changed_at end, current_hash = excluded.current_hash "
        "returning (xmax = 0)",
        (item.source, item.external_id, item.url, item.title, item.company_slug, item.published_at,
         item.content_hash, query_id))
    is_insert = cur.fetchone()[0]
    cur.execute(
        "insert into raw_items(source, external_id, run_id, query_id, raw_payload_hash, content_hash, payload) "
        "values (%s,%s,%s,%s,%s,%s,%s) on conflict (source, external_id, content_hash) do nothing returning id",
        (item.source, item.external_id, run_id, query_id, item.raw_payload_hash, item.content_hash, item.raw_xml))
    inserted = cur.fetchone() is not None
    return "new" if is_insert else "changed" if inserted else "unchanged"
