import json
from datetime import UTC, datetime

import pytest

from collector import ats, config, db
from collector.feeds import FeedError

NOW = datetime(2026, 12, 26, tzinfo=UTC)
FRESH = "2026-12-25T10:00:00+00:00"


def dataset(path, *rows):
    """A Parquet file with the columns the query reads; `rows` override the defaults of a Kyiv QA vacancy."""
    duckdb = pytest.importorskip("duckdb")
    base = {
        "uuid": "u1",
        "url": "https://jobs.example.com/1",
        "title": "Senior QA Engineer",
        "company": "Acme",
        "country_iso": "UA",
        "location": "Kyiv, Ukraine",
        "workplace_type": "remote",
        "is_remote": True,
        "posted_at": "2026-12-20T08:00:00+00:00",
        "fetched_at": FRESH,
        "description": "Test the API. Write to hr@example.com",
        "is_stale": False,
    }
    records = [{**base, **r} for r in rows]
    source = path.with_suffix(".json")
    source.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records), encoding="utf-8")
    types = ", ".join(f"{k}: '{'BOOLEAN' if k.startswith('is_') else 'VARCHAR'}'" for k in base)
    with duckdb.connect() as con:
        con.execute(f"copy (select * from read_json('{source}', columns={{{types}}})) to '{path}' (format parquet)")
    return str(path)


def test_only_live_ukrainian_software_qa_rows_become_items(tmp_path):
    url = dataset(
        tmp_path / "jobs.parquet",
        {},
        {"uuid": "u2", "country_iso": "PL"},
        {"uuid": "u3", "is_stale": True},
        {"uuid": "u4", "title": "Quality technician"},
        {"uuid": "u5", "title": "Lead Data Quality Engineer"},
        {"uuid": "u6", "url": "http://jobs.example.com/6"},
        {"uuid": "u7", "title": "AQA Engineer", "workplace_type": None, "location": "Ukraine", "posted_at": None},
    )
    status, items, note = ats.fetch(url, now=NOW)
    assert (status, note) == (200, None)
    assert [i.external_id for i in items] == ["u1", "u7"]
    first, second = items
    assert first.observation["payload"] == {"company": "Acme", "city": "Київ", "work_format": "Тільки віддалено"}
    assert first.published_at == datetime(2026, 12, 20, 8, tzinfo=UTC)
    assert "hr@example.com" not in first.raw_xml + first.description and first.redaction_count == 1
    assert json.loads(first.raw_xml)["company"] == "Acme"  # deduplication and skills read the stored record
    # "Ukraine" alone is not a city; is_remote says remote when the employer names no format
    assert second.observation["payload"] == {"company": "Acme", "work_format": "Тільки віддалено"}
    assert second.published_at is None


def test_a_frozen_or_unreadable_dataset_is_an_error_of_this_query(tmp_path):
    old = dataset(tmp_path / "old.parquet", {"fetched_at": "2026-12-01T00:00:00+00:00"})
    with pytest.raises(FeedError, match="not been refreshed"):
        ats.fetch(old, now=NOW)
    with pytest.raises(FeedError, match="ats:"):
        ats.fetch(str(tmp_path / "missing.parquet"), now=NOW)


def test_the_dataset_is_not_read_again_while_the_last_read_is_fresh(conn):
    db.sync_config(conn, config.SOURCES, config.QUERIES)
    run_id = db.start_run(conn, "manual")
    with conn.cursor() as cur:
        db.record_query_run(cur, run_id, "ats:ua-qa", 200, 0, 1, False, "failed", "boom")
    assert not db.completed_within(conn, "ats:ua-qa", 20)
    with conn.cursor() as cur:
        db.record_query_run(cur, run_id, "ats:ua-qa", 200, 5, 1_000_000, False, "complete", None)
    assert db.completed_within(conn, "ats:ua-qa", 20)
