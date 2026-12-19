"""Enrich Djinni listings with the JobPosting JSON-LD from their own page (official structured data).

One fetch per listing per content version, newest first, at most `limit` per run so the backlog drains
over several runs instead of stretching one. The shared Fetcher keeps the >=3 s per-host spacing.
"""
import json
import re
from collections import Counter

from psycopg.types.json import Jsonb

from collector.http import RateLimited

_LD_JSON = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)


def extract_job_posting(html: str) -> dict | None:
    """First JobPosting object in the page's JSON-LD blocks, or None (also for malformed blocks)."""
    for block in _LD_JSON.findall(html):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for obj in data if isinstance(data, list) else [data]:
            if isinstance(obj, dict) and obj.get("@type") == "JobPosting":
                return obj
    return None


def pending(conn, source: str, limit: int):
    with conn.cursor() as cur:
        cur.execute(
            "select l.external_id, l.url, l.current_hash from listings l "
            "where l.source = %s and not exists (select 1 from listing_details d where d.source = l.source "
            "and d.external_id = l.external_id and d.for_content_hash = l.current_hash) "
            "order by l.first_seen_at desc, l.external_id limit %s", (source, limit))
        return cur.fetchall()


def enrich(conn, fetcher, run_id: int, source: str = "djinni", limit: int = 60) -> Counter:
    stats = Counter()
    for external_id, url, content_hash in pending(conn, source, limit):
        try:
            status, body = fetcher.get(url)
        except RateLimited:
            stats["rate_limited"] += 1
            break
        except OSError:
            stats["network_error"] += 1  # not stored: retried on the next run
            continue
        posting = extract_job_posting(body) if status == 200 else None
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(
                "insert into listing_details(source, external_id, run_id, for_content_hash, http_status, json_ld) "
                "values (%s,%s,%s,%s,%s,%s) on conflict do nothing",
                (source, external_id, run_id, content_hash, status, Jsonb(posting) if posting else None))
        stats["with_json_ld" if posting else "no_json_ld"] += 1
    return stats
