import io
import json
import urllib.request
from email.message import Message

import pytest

from collector import config, db
from collector.config import Query, Source
from collector.feeds import FeedError
from collector.http import Fetcher
from collector.lists import _count, fetch_dou_list, fetch_query, parse_djinni_list, parse_dou_list
from collector.run import DbSink, collect
from tests.collector.helpers import FakeFetcher, djinni_card, dou_li, headers, make_feed

SOURCES = [Source("dou", "jobs.dou.ua", 3, "limited", "test"), Source("djinni", "djinni.co", 3, "limited", "test")]
LIMITS = {"dou": 3, "djinni": 3}
LIST_URL = "https://jobs.dou.ua/vacancies/?category=QA"
XHR_URL = "https://jobs.dou.ua/vacancies/xhr-load/?category=QA"


def page(*ids, total=None):
    n = total if total is not None else len(ids)
    return (200, f"<h1>{n} вакансій в категорії QA</h1><ul>{''.join(dou_li(i) for i in ids)}</ul>", headers("tok123"))


def batch(*ids, last=False):
    return 200, json.dumps({"html": "".join(dou_li(i) for i in ids), "last": last, "num": len(ids)})


def run_once(conn, fetcher, queries):
    db.sync_config(conn, SOURCES, queries)
    run_id = db.start_run(conn, "test")
    ok = collect(fetcher, queries, LIMITS, DbSink(conn, run_id))
    return ok, run_id


def count(conn, table):
    return conn.execute(f"select count(*) from {table}").fetchone()[0]


def test_djinni_badges_with_a_modifier_class_are_read():
    badge = '<span class="badge badge-job-tag badge-job-tag--deftech"> 🪖 DefTech </span>'
    (item,) = parse_djinni_list(
        djinni_card(1).replace('<div class="job-item__tags">', f'<div class="job-item__tags">{badge}')
    )
    assert item.observation["payload"]["company_tags"] == ["🪖 DefTech", "Продуктова компанія"]


def test_djinni_card_metrics_and_fields():
    (item,) = parse_djinni_list(djinni_card(11))
    o = item.observation
    assert (item.external_id, item.url, item.title) == (
        "11",
        "https://djinni.co/jobs/11-qa-engineer/",
        "QA Engineer 11",
    )
    assert (o["views"], o["applications"], o["applications_window_days"], o["salary_level"]) == (279, 76, None, 2)
    assert o["source_updated_raw"] == "12:32 19.12.2026" and o["source_updated_label"] == "оновлено 8 год. тому"
    assert o["payload"] == {
        "work_format": "Тільки віддалено",
        "location": "Україна",
        "experience": "3 роки досвіду",
        "english": "Англійська - B2",
        "domain": "Fintech",
        "company": "Acme",
        "company_tags": ["Продуктова компанія"],
    }
    assert "Full text for 11" in item.description and item.from_list


def test_djinni_counts_keep_window_and_refuse_rounded_numbers():
    o = parse_djinni_list(djinni_card(1, views="1 234 перегляди", apps="9 відгуків за 30 днів"))[0].observation
    assert (o["views"], o["applications"], o["applications_window_days"]) == (1234, 9, 30)
    o = parse_djinni_list(djinni_card(2, views="1.2k переглядів", apps=None, level=None))[0].observation
    assert (o["views"], o["applications"], o["salary_level"]) == (None, None, None)
    assert o["views_raw"] == "1.2k переглядів"
    assert _count("5 відгуків") == 5


def test_djinni_card_without_title_is_a_parser_error():
    with pytest.raises(FeedError):
        parse_djinni_list('<div id="job-item-5"><p>layout changed</p></div>')


def test_dou_list_item_fields():
    (item,) = parse_dou_list(dou_li(7, city="Львів", salary=None))
    assert (item.external_id, item.company_slug, item.url) == (
        "7",
        "acme",
        "https://jobs.dou.ua/companies/acme/vacancies/7/",
    )
    assert item.observation["payload"] == {
        "company": "Acme",
        "city": "Львів",
        "salary_raw": None,
        "date_label": "17 грудня",
    }


def test_fetch_dou_list_walks_batches_with_loaded_count():
    f = FakeFetcher({LIST_URL: page(1, 2, total=5), XHR_URL: [batch(3, 4), batch(5, last=True)]})
    status, items, note = fetch_dou_list(f, LIST_URL)
    assert (status, [i.external_id for i in items], note) == (200, ["1", "2", "3", "4", "5"], None)
    posts = [c for c in f.calls if isinstance(c, tuple)]
    assert [p[1] for p in posts] == [b"csrfmiddlewaretoken=tok123&count=2", b"csrfmiddlewaretoken=tok123&count=4"]
    # Django rejects the POST (403) unless the cookie travels with the matching header
    assert all(h["Cookie"] == "csrftoken=tok123" and h["X-CSRFToken"] == "tok123" for h in f.sent_headers[1:])


def test_fetch_dou_list_reports_count_mismatch():
    f = FakeFetcher({LIST_URL: page(1, 2, total=5), XHR_URL: [batch(3, last=True)]})
    _, items, note = fetch_dou_list(f, LIST_URL)
    assert len(items) == 3 and note == "expected 5 vacancies, collected 3"


def test_fetch_dou_list_without_cookie_fails_loudly():
    f = FakeFetcher({LIST_URL: (200, page(1)[1])})
    with pytest.raises(FeedError, match="csrftoken"):
        fetch_dou_list(f, LIST_URL)


def test_list_item_keeps_text_of_known_listing_and_adds_observation(conn):
    feed = Query("dou:all", "dou", "https://dou/root")
    lst = Query("dou:list", "dou", LIST_URL, kind="dou_list", limit=10**6)
    f = FakeFetcher({feed.url: (200, make_feed("dou", [1, 2])), LIST_URL: page(1, 2, 3), XHR_URL: [batch(last=True)]})
    ok, _ = run_once(conn, f, [feed, lst])
    assert ok and count(conn, "listings") == 3
    # 1 and 2 came from the feed: their stored hash/text is untouched by the list's different snippet
    feed_hash = conn.execute("select current_hash from listings where external_id = '1'").fetchone()[0]
    assert conn.execute("select count(*) from raw_items where external_id = '1'").fetchone()[0] == 1
    assert feed_hash == conn.execute("select content_hash from raw_items where external_id = '1'").fetchone()[0]
    # all three have an observation with the list's city/salary; 3 was unknown and is inserted from the list
    rows = conn.execute(
        "select external_id, payload->>'city', payload->>'salary_raw' from vacancy_metric_observations order by 1"
    ).fetchall()
    assert rows == [("1", "Київ", "$1000–2000"), ("2", "Київ", "$1000–2000"), ("3", "Київ", "$1000–2000")]


def test_one_observation_per_run_and_listing(conn):
    a = Query("djinni_list:a", "djinni", "https://dj/a", kind="djinni_list", limit=15)
    b = Query("djinni_list:b", "djinni", "https://dj/b", kind="djinni_list", limit=15)
    f = FakeFetcher({a.url: (200, djinni_card(9)), b.url: (200, djinni_card(9))})
    run_once(conn, f, [a, b])
    assert count(conn, "vacancy_metric_observations") == 1
    run_once(conn, f, [a, b])  # next run: a new observation of the same listing
    assert count(conn, "vacancy_metric_observations") == 2 and count(conn, "listings") == 1


def test_failing_list_is_a_gap_not_a_failed_run(conn):
    feed = Query("dou:all", "dou", "https://dou/root")
    lst = Query("dou:list", "dou", LIST_URL, kind="dou_list", limit=10**6)
    f = FakeFetcher({feed.url: (200, make_feed("dou", [1])), LIST_URL: (403, "")})
    ok, _ = run_once(conn, f, [feed, lst])
    assert ok
    assert conn.execute("select coverage_status, error from query_runs where query_id = 'dou:list'").fetchone() == (
        "failed",
        "HTTP 403",
    )


def test_count_mismatch_is_recorded_as_partial(conn):
    lst = Query("dou:list", "dou", LIST_URL, kind="dou_list", limit=10**6)
    f = FakeFetcher({LIST_URL: page(1, 2, total=9), XHR_URL: [batch(last=True)]})
    run_once(conn, f, [lst])
    assert conn.execute("select coverage_status, response_count, error from query_runs").fetchone() == (
        "partial",
        2,
        "expected 9 vacancies, collected 2",
    )


def test_djinni_list_pages_chain_only_while_page_is_full(conn):
    p1 = Query("djinni_list:qa:p1", "djinni", "https://dj/p1", kind="djinni_list", limit=2)
    p2 = Query("djinni_list:qa:p2", "djinni", "https://dj/p2", "djinni_list:qa:p1", "djinni_list", 2)
    p3 = Query("djinni_list:qa:p3", "djinni", "https://dj/p3", "djinni_list:qa:p2", "djinni_list", 2)
    f = FakeFetcher(
        {p1.url: (200, djinni_card(1) + djinni_card(2)), p2.url: (200, djinni_card(3)), p3.url: (200, djinni_card(4))}
    )
    run_once(conn, f, [p1, p2, p3])
    assert f.calls == [p1.url, p2.url]  # page 2 was not full, so page 3 never ran
    assert count(conn, "listings") == 3


def test_djinni_hardware_qa_category_is_read_by_feed_and_by_list():
    urls = {q.query_id: q.url for q in config.QUERIES}
    for query_id in ("djinni:qa-hardware", "djinni_list:qa-hardware:p1"):
        assert "primary_keyword=QA%20Hardware%20%2F%20Embedded" in urls[query_id]


def test_djinni_list_pages_are_asked_and_accepted_in_ukrainian_only():
    urls = [q.url for q in config.QUERIES if q.kind == "djinni_list"]
    assert urls and all(url.endswith("&lang=uk") for url in urls)
    assert parse_djinni_list('<html lang="uk">' + djinni_card(1))
    with pytest.raises(FeedError, match="served in 'en'"):
        parse_djinni_list('<html lang="en">' + djinni_card(1))


def test_djinni_redirect_past_the_last_page_yields_nothing(monkeypatch):
    class Redirected(io.BytesIO):
        status, headers = 200, Message()

        def geturl(self):
            return "https://djinni.co/jobs/"

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Redirected(djinni_card(1).encode()))
    q = Query("djinni_list:qa:p2", "djinni", "https://djinni.co/jobs/?page=2", "djinni_list:qa:p1", "djinni_list", 10)
    assert fetch_query(Fetcher(min_interval=0), q) == (200, [], None)
