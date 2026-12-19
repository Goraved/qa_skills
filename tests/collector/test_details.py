import json

from collector import db, details
from collector.config import Query, Source
from collector.run import DbSink, collect
from tests.collector.helpers import FakeFetcher, RateLimited, make_feed
from tests.collector.test_run import count, run_once

ROOT = Query("djinni:qa", "djinni", "https://dj/root")
LD = '<script type="application/ld+json">{"@type": "JobPosting", "title": "QA", "industry": "saas"}</script>'


def page(ld=LD):
    return f"<html><head>{ld}</head><body>x</body></html>"


def url(i):
    return f"https://djinni.co/jobs/{i}-qa-engineer/"


def seed(conn, ids, desc="<p>text</p>"):
    run_once(conn, FakeFetcher({ROOT.url: (200, make_feed("djinni", ids, desc=desc))}), [ROOT])


def test_extract_job_posting():
    assert details.extract_job_posting(page())["industry"] == "saas"
    assert details.extract_job_posting(
        page('<script type="application/ld+json">[{"@type":"X"},{"@type":"JobPosting","a":1}]</script>')
    ) == {"@type": "JobPosting", "a": 1}


def test_extract_ignores_missing_wrong_or_malformed_blocks():
    assert details.extract_job_posting("<html></html>") is None
    assert (
        details.extract_job_posting(page('<script type="application/ld+json">{"@type":"BreadcrumbList"}</script>'))
        is None
    )
    broken = '<script type="application/ld+json">{not json</script>' + LD
    assert details.extract_job_posting(page(broken))["title"] == "QA"


def test_enrich_stores_json_ld_once_per_content_version(conn):
    seed(conn, [1, 2])
    f = FakeFetcher({url(1): (200, page()), url(2): (200, page())})
    assert details.enrich(conn, f, run_id=1)["with_payload"] == 2
    assert details.enrich(conn, f, run_id=1) == {}  # nothing pending: no refetch
    assert len(f.calls) == 2 and count(conn, "listing_details") == 2
    seed(conn, [1], desc="<p>changed text</p>")  # content changed -> fetched again
    details.enrich(conn, FakeFetcher({url(1): (200, page())}), run_id=1)
    assert count(conn, "listing_details") == 3


def test_page_without_json_ld_is_stored_as_unknown_and_not_retried(conn):
    seed(conn, [1])
    f = FakeFetcher({url(1): (200, "<html>no data</html>")})
    assert details.enrich(conn, f, run_id=1)["no_payload"] == 1
    assert conn.execute("select http_status, payload from listing_details").fetchone() == (200, None)
    details.enrich(conn, f, run_id=1)
    assert len(f.calls) == 1


def test_http_error_is_recorded_network_error_is_retried(conn):
    seed(conn, [1, 2])
    f = FakeFetcher({url(1): (404, ""), url(2): OSError("boom")})
    stats = details.enrich(conn, f, run_id=1)
    assert stats["no_payload"] == 1 and stats["network_error"] == 1
    assert conn.execute("select external_id, http_status from listing_details").fetchall() == [("1", 404)]
    assert len(details.pending(conn, "djinni", 10)) == 1  # the failed one stays pending


def test_rate_limit_stops_enrichment(conn):
    seed(conn, [1, 2, 3])
    f = FakeFetcher({url(i): RateLimited("429") for i in (1, 2, 3)})
    assert details.enrich(conn, f, run_id=1)["rate_limited"] == 1
    assert len(f.calls) == 1 and count(conn, "listing_details") == 0


def test_limit_caps_requests_per_run(conn):
    seed(conn, [1, 2, 3])
    f = FakeFetcher({url(i): (200, page()) for i in (1, 2, 3)})
    details.enrich(conn, f, run_id=1, limit=2)
    assert len(f.calls) == 2 and len(details.pending(conn, "djinni", 10)) == 1


def test_extract_robota_drops_personal_contact_fields():
    body = (
        '{"id": 5, "name": "QA", "description": "<p>full text</p>", "isActive": true, "contactPerson": "Jane Roe",'
        ' "contactPhone": "+380000", "contactPhoto": "x.png", "socials": ["jane@example.com"], "contactUrl": "https://acme.test"}'
    )
    got = details.extract_robota(body)
    assert got == {
        "id": 5,
        "name": "QA",
        "description": "<p>full text</p>",
        "isActive": True,
        "contactUrl": "https://acme.test",
    }


def test_extract_robota_rejects_non_vacancy_bodies():
    assert details.extract_robota("not json") is None
    assert details.extract_robota('{"message": "The request is invalid."}') is None


def test_enrich_robota_stores_vacancy_without_personal_fields(conn):
    rb = Query("robota:qa:p0", "robota", "https://rb/p0")
    sources = [Source("robota", "api.rabota.ua", 20, "limited", "test")]
    db.sync_config(conn, sources, [rb])
    run_id = db.start_run(conn, "test")
    sink = DbSink(conn, run_id)
    search = json.dumps({"errorMessage": None, "documents": [{"id": 9, "name": "QA", "notebookId": 1}]})
    collect(FakeFetcher({rb.url: (200, search)}), [rb], {"robota": 20}, sink)
    detail = FakeFetcher(
        {"https://api.rabota.ua/vacancy?id=9": (200, '{"id": 9, "description": "full", "socials": ["a@b.c"]}')}
    )
    assert details.enrich(conn, detail, run_id, source="robota")["with_payload"] == 1
    assert conn.execute("select payload from listing_details").fetchone()[0] == {"id": 9, "description": "full"}
