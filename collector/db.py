"""Postgres access: migrations, config sync, append-only ingest."""

from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from collector import redact

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
ALLOWED = ("accepted_risk", "approved_by_source")  # owner_decision values that switch collection on


def connect(url: str, **kwargs) -> psycopg.Connection:
    # prepare_threshold=None: the Neon pooled endpoint (pgbouncer) rejects server-side prepared statements
    return psycopg.connect(url, prepare_threshold=None, **kwargs)


def migrate(conn, only=None) -> list[str]:
    """Apply the pending migrations; `only` limits them to those names (restoring an older backup)."""
    applied = []
    with conn.cursor() as cur:
        cur.execute(
            "create table if not exists schema_migrations("
            "version text primary key, applied_at timestamptz not null default now())"
        )
        cur.execute("select version from schema_migrations")
        done = {row[0] for row in cur.fetchall()}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in done and (only is None or path.name in only):
                cur.execute(path.read_text())
                cur.execute("insert into schema_migrations(version) values (%s)", (path.name,))
                applied.append(path.name)
    conn.commit()
    return applied


def sync_config(conn, sources, queries):
    """Code is the source of truth for urls and limits; the DB keeps the access decisions and `enabled`."""
    with conn.cursor() as cur:
        for s in sources:
            cur.execute(
                "insert into source_registry(source, host, permission_status, owner_decision, notes) values (%s,%s,%s,%s,%s) "
                "on conflict (source) do update set host = excluded.host, notes = excluded.notes",
                (s.name, s.host, s.permission_status, s.owner_decision, s.notes),
            )
        limits = {s.name: s.expected_limit for s in sources}
        for q in queries:  # parents come before children in config order
            cur.execute(
                "insert into source_queries(query_id, source, url, parent_query_id, expected_limit, kind, collection_method) "
                "values (%s,%s,%s,%s,%s,%s,%s) on conflict (query_id) do update set url = excluded.url, "
                "parent_query_id = excluded.parent_query_id, expected_limit = excluded.expected_limit, "
                "kind = excluded.kind, collection_method = excluded.collection_method",
                (q.query_id, q.source, q.url, q.parent, q.limit or limits[q.source], q.kind, q.method),
            )
    conn.commit()


def runnable_queries(conn):
    """Enabled queries of sources the owner switched on and the source did not prohibit, as (query_id, source, url, parent, limit, kind)."""
    with conn.cursor() as cur:
        cur.execute(
            "select q.query_id, q.source, q.url, q.parent_query_id, q.expected_limit, q.kind "
            "from source_queries q join source_registry s using (source) "
            "where q.enabled and s.owner_decision = any(%s) and s.permission_status <> 'prohibited' "
            "order by q.query_id",
            (list(ALLOWED),),
        )
        return cur.fetchall()


def completed_within(conn, query_id, hours) -> bool:
    return conn.execute(
        "select exists(select 1 from query_runs where query_id = %s and coverage_status = 'complete' "
        "and requested_at > now() - make_interval(hours => %s))",
        (query_id, hours),
    ).fetchone()[0]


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
            ("ok" if ok else "failed", seen, new, changed, error, run_id),
        )
    conn.commit()


def record_query_run(cur, run_id, query_id, http_status, count, limit, saturated, coverage, error):
    cur.execute(
        "insert into query_runs(run_id, query_id, http_status, response_count, source_limit, is_saturated, "
        "coverage_status, error) values (%s,%s,%s,%s,%s,%s,%s,%s)",
        (run_id, query_id, http_status, count, limit, saturated, coverage, error),
    )


def ingest_item(cur, run_id, query_id, item) -> str:
    """Upsert the listing, append a raw row when the text is new, store the list-page observation if any.

    Returns 'new', 'changed' or 'unchanged'. A list item for a listing we already know only records the sighting
    and the observation: its text may be a differently truncated copy of what the feed gave.
    """
    status = None
    if item.from_list:
        cur.execute(
            "update listings set last_seen_at = now() where source = %s and external_id = %s returning 1",
            (item.source, item.external_id),
        )
        status = "unchanged" if cur.fetchone() else None
    if status is None:
        status = _ingest_listing(cur, run_id, query_id, item)
    if item.observation:
        o = item.observation
        cur.execute(
            "insert into vacancy_metric_observations(source, external_id, run_id, query_id, views_raw, views, "
            "applications_raw, applications, applications_window_days, salary_level, source_updated_raw, "
            "source_updated_label, payload) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "on conflict (run_id, source, external_id) do nothing",
            (
                item.source,
                item.external_id,
                run_id,
                query_id,
                o.get("views_raw"),
                o.get("views"),
                o.get("applications_raw"),
                o.get("applications"),
                o.get("applications_window_days"),
                o.get("salary_level"),
                o.get("source_updated_raw"),
                o.get("source_updated_label"),
                Jsonb(o["payload"]),
            ),
        )
    return status


def _ingest_listing(cur, run_id, query_id, item) -> str:
    cur.execute(
        "insert into listings(source, external_id, url, title, company_slug, published_at, current_hash, first_query_id, "
        "source_date_raw, source_date_value, source_date_semantics) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "on conflict (source, external_id) do update set last_seen_at = now(), url = excluded.url, "
        "title = excluded.title, published_at = coalesce(excluded.published_at, listings.published_at), "
        "source_date_raw = coalesce(excluded.source_date_raw, listings.source_date_raw), "
        "source_date_value = coalesce(excluded.source_date_value, listings.source_date_value), "
        "source_date_semantics = coalesce(excluded.source_date_semantics, listings.source_date_semantics), "
        "last_content_changed_at = case when listings.current_hash is distinct from excluded.current_hash "
        "then now() else listings.last_content_changed_at end, current_hash = excluded.current_hash "
        "returning (xmax = 0)",
        (
            item.source,
            item.external_id,
            item.url,
            item.title,
            item.company_slug,
            item.published_at,
            item.content_hash,
            query_id,
            item.source_date_raw,
            item.source_date_value,
            item.source_date_semantics,
        ),
    )
    is_insert = cur.fetchone()[0]
    cur.execute(
        "insert into raw_items(source, external_id, run_id, query_id, raw_payload_hash, content_hash, payload, "
        "redaction_version, redaction_count) values (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "on conflict (source, external_id, content_hash) do nothing returning id",
        (
            item.source,
            item.external_id,
            run_id,
            query_id,
            item.raw_payload_hash,
            item.content_hash,
            item.raw_xml,
            redact.VERSION,
            item.redaction_count,
        ),
    )
    inserted = cur.fetchone() is not None
    return "new" if is_insert else "changed" if inserted else "unchanged"
