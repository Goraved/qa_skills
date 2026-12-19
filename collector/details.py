"""Enrich listings with the full record from their own page/API: Djinni JobPosting JSON-LD, robota.ua vacancy JSON.

One fetch per listing per content version, newest first, at most `limit` per run so the backlog drains
over several runs instead of stretching one. The shared Fetcher keeps the >=3 s per-host spacing.
"""

import json
import re
from collections import Counter

from psycopg.types.json import Jsonb

from collector import redact
from collector.http import RateLimited

_LD_JSON = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)
# Recruiter's personal contact data is not needed for market analysis, so it is dropped before storing.
_PERSONAL_FIELDS = ("contactPerson", "contactPhoto", "contactPhone", "socials")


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


def extract_robota(body: str) -> dict | None:
    """The vacancy object from api.rabota.ua/vacancy?id=, without personal contact fields."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict) or "id" not in data:
        return None
    return {k: v for k, v in data.items() if k not in _PERSONAL_FIELDS}


EXTRACTORS = {"djinni": extract_job_posting, "robota": extract_robota}


def pending(conn, source: str, limit: int):
    with conn.cursor() as cur:
        cur.execute(
            "select l.external_id, l.url, l.current_hash from listings l "
            "where l.source = %s and not exists (select 1 from listing_details d where d.source = l.source "
            "and d.external_id = l.external_id and d.for_content_hash = l.current_hash) "
            "order by l.first_seen_at desc, l.external_id limit %s",
            (source, limit),
        )
        return cur.fetchall()


def enrich(conn, fetcher, run_id: int, source: str = "djinni", limit: int = 60) -> Counter:
    extract, stats = EXTRACTORS[source], Counter()
    for external_id, url, content_hash in pending(conn, source, limit):
        try:
            status, body = fetcher.get(url)
        except RateLimited:
            stats["rate_limited"] += 1
            break
        except OSError:
            stats["network_error"] += 1  # not stored: retried on the next run
            continue
        payload = extract(body) if status == 200 else None
        payload, redacted = redact.redact_obj(payload) if payload else (None, 0)
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(
                "insert into listing_details(source, external_id, run_id, for_content_hash, http_status, payload, "
                "redaction_version, redaction_count) values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                (
                    source,
                    external_id,
                    run_id,
                    content_hash,
                    status,
                    Jsonb(payload) if payload else None,
                    redact.VERSION,
                    redacted,
                ),
            )
        stats["with_payload" if payload else "no_payload"] += 1
    return stats
