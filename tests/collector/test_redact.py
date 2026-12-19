import json

import pytest

from collector import db
from collector.config import Query, Source
from collector.details import enrich
from collector.feeds import parse_feed, parse_response
from collector.redact import VERSION, redact_obj, redact_text
from collector.run import DbSink, collect
from collector.scrub import scrub
from tests.collector.helpers import FakeFetcher, make_feed
from tests.collector.test_robota import body


@pytest.mark.parametrize(
    "text",
    [
        "Пишіть на hr.team+qa@example.com будь ласка",
        "Телефон: +38 (050) 123-45-67 або 050 123 45 67",
        "дзвоніть +380501234567",
        "(044) 123-45-67",
    ],
)
def test_contacts_are_replaced(text):
    clean, n = redact_text(text)
    assert n >= 1 and "@" not in clean and "123" not in clean and "[" in clean


@pytest.mark.parametrize(
    "text",
    [
        "Зарплата $1000–2000 або від 40 000 грн",
        "2026-12-19 12:32",
        "Досвід 0.5-1 року",
        "id 11399026 lat 50.450100",
        "Python 3.12, 5+ years",
        "ISTQB 2018.1 and 1234567890",
    ],
)
def test_ordinary_numbers_are_kept(text):
    assert redact_text(text) == (text, 0)


def test_redact_obj_touches_strings_only():
    obj = {"id": 380501234567, "phone": 502345678, "text": "mail a@b.co", "list": ["+380 50 111 22 33", 5]}
    clean, n = redact_obj(obj)
    assert n == 2 and clean["id"] == 380501234567 and clean["phone"] == 502345678
    assert clean["text"] == "mail [email]" and clean["list"] == ["[phone]", 5]


def test_feed_item_is_stored_redacted_but_hash_covers_original():
    clean_feed = make_feed("dou", [1], desc="<p>Ping me</p>")
    dirty_feed = make_feed("dou", [1], desc="<p>Ping me: boss@example.com</p>")
    (clean,), (dirty,) = parse_feed("dou", clean_feed), parse_feed("dou", dirty_feed)
    assert "boss@example.com" not in dirty.raw_xml and "[email]" in dirty.raw_xml and dirty.redaction_count == 1
    assert clean.redaction_count == 0 and dirty.raw_payload_hash != clean.raw_payload_hash


def test_robota_snippet_is_redacted_and_numbers_survive():
    (item,) = parse_response("robota", body([5], shortDescription="call 050 123 45 67"))
    stored = json.loads(item.raw_xml)
    assert stored["shortDescription"] == "call [phone]" and stored["id"] == 5 and item.redaction_count == 1


def test_redaction_is_recorded_in_raw_items(conn):
    src = [Source("dou", "jobs.dou.ua", 5, "limited", "t")]
    q = Query("dou:all", "dou", "https://dou/root")
    db.sync_config(conn, src, [q])
    run_id = db.start_run(conn, "t")
    f = FakeFetcher({q.url: (200, make_feed("dou", [1], desc="<p>mail boss@example.com</p>"))})
    collect(f, [q], {"dou": 5}, DbSink(conn, run_id))
    row = conn.execute("select payload, redaction_version, redaction_count from raw_items").fetchone()
    assert "boss@example.com" not in row[0] and row[1:] == (VERSION, 1)


def test_details_payload_is_redacted(conn):
    src = [Source("robota", "api.rabota.ua", 20, "limited", "t")]
    q = Query("robota:qa:p0", "robota", "https://rb/search")
    db.sync_config(conn, src, [q])
    run_id = db.start_run(conn, "t")
    collect(FakeFetcher({q.url: (200, body([77]))}), [q], {"robota": 20}, DbSink(conn, run_id))
    detail = json.dumps({"id": 77, "description": "Contact HR: hr@example.com, 050 123 45 67", "contactPhone": "x"})
    stats = enrich(conn, FakeFetcher({"https://api.rabota.ua/vacancy?id=77": (200, detail)}), run_id, "robota")
    payload, n = conn.execute("select payload, redaction_count from listing_details").fetchone()
    assert stats["with_payload"] == 1 and n == 2 and "hr@example.com" not in json.dumps(payload)
    assert "contactPhone" not in payload


def test_scrub_cleans_rows_stored_before_redaction(conn):
    src = [Source("dou", "jobs.dou.ua", 5, "limited", "t")]
    q = Query("dou:all", "dou", "https://dou/root")
    db.sync_config(conn, src, [q])
    run_id = db.start_run(conn, "t")
    collect(FakeFetcher({q.url: (200, make_feed("dou", [1, 2]))}), [q], {"dou": 5}, DbSink(conn, run_id))
    conn.execute("update raw_items set redaction_version = null, redaction_count = null")
    conn.execute("update raw_items set payload = payload || ' old@example.com' where external_id = '1'")
    conn.commit()
    stats = scrub(conn)
    assert stats["raw_items_redacted"] == 1 and stats["raw_items_clean"] == 1
    assert conn.execute("select count(*) from raw_items where payload like '%old@example.com%'").fetchone()[0] == 0
    assert scrub(conn) == {}  # nothing left to do
