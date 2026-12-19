import json

import pytest

from collector import db
from collector.config import Query, Source
from collector.feeds import FeedError, parse_response
from collector.run import DbSink, collect
from tests.collector.helpers import FakeFetcher


def doc(i, **kw):
    base = {
        "id": i,
        "name": f"QA Engineer {i}",
        "date": "2026-12-19T14:01:00.82",
        "hot": True,
        "salaryFrom": 0,
        "salaryTo": 0,
        "cityName": "Київ",
        "notebookId": 77,
        "companyName": "Acme",
        "shortDescription": "\t\t Test   automation <b>pytest</b>",
    }
    return {**base, **kw}


def body(ids, **kw):
    return json.dumps(
        {
            "took": 1,
            "start": 0,
            "count": len(ids),
            "total": len(ids),
            "errorMessage": None,
            "documents": [doc(i, **kw) for i in ids],
        },
        ensure_ascii=False,
    )


def test_parse_robota_fields():
    (item,) = parse_response("robota", body([11399026]))
    assert (item.source, item.external_id, item.company_slug) == ("robota", "11399026", "77")
    assert item.url == "https://api.rabota.ua/vacancy?id=11399026"
    assert item.title == "QA Engineer 11399026"
    # the API's date has unknown meaning and no time zone: not published_at, not UTC
    assert item.published_at is None
    assert (item.source_date_raw, item.source_date_semantics) == ("2026-12-19T14:01:00.82", "unknown")
    assert item.source_date_value.isoformat() == "2026-12-19T14:01:00.820000"
    assert item.source_date_value.tzinfo is None and item.observation == {"payload": {"date": item.source_date_raw}}


def test_refresh_fields_do_not_change_hash_but_text_and_salary_do():
    base = parse_response("robota", body([1]))[0]
    refreshed = parse_response("robota", body([1], date="2026-12-20T09:00:00", hot=False))[0]
    edited = parse_response("robota", body([1], shortDescription="now with Playwright"))[0]
    paid = parse_response("robota", body([1], salaryFrom=2000))[0]
    assert base.content_hash == refreshed.content_hash and base.raw_payload_hash != refreshed.raw_payload_hash
    assert len({base.content_hash, edited.content_hash, paid.content_hash}) == 3


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        '{"message": "The request is invalid."}',
        '{"documents": [], "errorMessage": "boom"}',
        '{"documents": [{"name": "x"}]}',
    ],
)
def test_parse_robota_rejects_unexpected_responses(bad):
    with pytest.raises(FeedError):
        parse_response("robota", bad)


def test_page_chain_stops_at_first_short_page(conn):
    sources = [Source("robota", "api.rabota.ua", 2, "limited", "test")]
    queries = [
        Query(f"robota:qa:p{n}", "robota", f"https://rb/p{n}", f"robota:qa:p{n - 1}" if n else None) for n in range(4)
    ]
    db.sync_config(conn, sources, queries)
    f = FakeFetcher(
        {
            "https://rb/p0": (200, body([1, 2])),
            "https://rb/p1": (200, body([3, 4])),
            "https://rb/p2": (200, body([5])),
            "https://rb/p3": (200, body([6, 7])),
        }
    )
    run_id = db.start_run(conn, "test")
    sink = DbSink(conn, run_id)
    assert collect(f, queries, {"robota": 2}, sink)
    assert f.calls == ["https://rb/p0", "https://rb/p1", "https://rb/p2"]  # p3 never requested
    assert sink.totals["new"] == 5
