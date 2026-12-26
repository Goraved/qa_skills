"""The prepared corpus as one row in the database, so a cold start reads it instead of rebuilding it.

`python -m corpus_ui.snapshot` runs after collection, skills and deduplication. The site only reads: when the row does
not describe the data (or the code that shaped it) as it is now, it computes in memory and writes nothing.
"""

import hashlib
import json
import os
import sys
import zlib
from datetime import datetime
from pathlib import Path

from collector import db, dedup, skills, storage
from corpus_ui import ai_role, data, stats

MAX_BYTES = 8 * 1024 * 1024  # a snapshot bigger than this is not worth its place in the database
_CODE = hashlib.sha256(
    b"".join(
        Path(m).read_bytes()
        for m in (
            ai_role.__file__,
            data.__file__,
            dedup.__file__,
            skills.__file__,
            stats.__file__,
            stats.REVIEWED_FILE,
            __file__,
        )
    )
).hexdigest()[:12]
_FINGERPRINT = (
    "select concat_ws(':', "
    "(select max(run_id) from collection_runs), "
    "(select count(*) from collection_runs where status = 'ok'), "
    "(select max(analysis_id) from vacancy_text_analysis), "
    "(select max(id) from listing_details), "
    "(select max(id) from vacancy_metric_observations), "
    "(select match_run_id from vacancy_match_latest), "
    "(select dict_version from skill_dictionary_versions order by loaded_at desc limit 1))"
)


def pack(v):
    """JSON-safe form that unpack() turns back into exactly the same types."""
    if isinstance(v, dict):
        return {k: pack(x) for k, x in v.items()}
    if isinstance(v, list):
        return [pack(x) for x in v]
    if isinstance(v, tuple):
        return {"~t": [pack(x) for x in v]}
    if isinstance(v, set):
        return {"~s": sorted(v)}
    if isinstance(v, datetime):
        return {"~d": v.isoformat()}
    return v


def unpack(v):
    if isinstance(v, list):
        return [unpack(x) for x in v]
    if not isinstance(v, dict):
        return v
    if "~t" in v:
        return tuple(unpack(x) for x in v["~t"])
    if "~s" in v:
        return set(v["~s"])
    if "~d" in v:
        return datetime.fromisoformat(v["~d"])
    return {k: unpack(x) for k, x in v.items()}


def fingerprint(conn) -> str:
    market = "select max(observed_at)::text from market_series" if data.has_market(conn) else "select null"
    return f"{_CODE}:{conn.execute(_FINGERPRINT).fetchone()[0]}:{conn.execute(market).fetchone()[0]}"


def save(conn) -> int:
    """Store the current corpus; -> compressed size in bytes (0 = too big, nothing stored)."""
    mark = fingerprint(conn)
    corpus = data.load(conn)
    corpus.pop("storage", None)  # measured live, it changes without new data
    body = zlib.compress(json.dumps(pack(corpus), ensure_ascii=False).encode(), 9)
    if len(body) > MAX_BYTES:
        return 0
    conn.execute(
        "insert into report_cache(key, fingerprint, body) values ('corpus', %s, %s) on conflict (key) do update "
        "set fingerprint = excluded.fingerprint, body = excluded.body, created_at = now()",
        (mark, body),
    )
    conn.commit()
    return len(body)


def stored(conn, mark) -> dict | None:
    """The stored corpus if it describes the data as `mark`, a fingerprint(), does; otherwise None."""
    if conn.execute("select to_regclass('report_cache') is not null").fetchone()[0]:
        row = conn.execute("select fingerprint, body from report_cache where key = 'corpus'").fetchone()
        if row and row[0] == mark:
            corpus = unpack(json.loads(zlib.decompress(row[1])))
            corpus["storage"] = storage.status(conn)
            return corpus
    return None


def load(conn) -> dict:
    """The stored corpus when it is current, otherwise data.load()."""
    return stored(conn, fingerprint(conn)) or data.load(conn)


def main() -> int:
    with db.connect(os.environ["DATABASE_URL"]) as conn:
        db.migrate(conn)
        size = save(conn)
    print(f"snapshot: {size / 1024:.0f} KB" if size else "snapshot too big, not stored")
    return 0


if __name__ == "__main__":
    sys.exit(main())
