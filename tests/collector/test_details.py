from collector import details
from collector.config import Query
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
    assert details.extract_job_posting(page('<script type="application/ld+json">[{"@type":"X"},{"@type":"JobPosting","a":1}]</script>')) == {"@type": "JobPosting", "a": 1}


def test_extract_ignores_missing_wrong_or_malformed_blocks():
    assert details.extract_job_posting("<html></html>") is None
    assert details.extract_job_posting(page('<script type="application/ld+json">{"@type":"BreadcrumbList"}</script>')) is None
    broken = '<script type="application/ld+json">{not json</script>' + LD
    assert details.extract_job_posting(page(broken))["title"] == "QA"


def test_enrich_stores_json_ld_once_per_content_version(conn):
    seed(conn, [1, 2])
    f = FakeFetcher({url(1): (200, page()), url(2): (200, page())})
    assert details.enrich(conn, f, run_id=1)["with_json_ld"] == 2
    assert details.enrich(conn, f, run_id=1) == {}  # nothing pending: no refetch
    assert len(f.calls) == 2 and count(conn, "listing_details") == 2
    seed(conn, [1], desc="<p>changed text</p>")  # content changed -> fetched again
    details.enrich(conn, FakeFetcher({url(1): (200, page())}), run_id=1)
    assert count(conn, "listing_details") == 3


def test_page_without_json_ld_is_stored_as_unknown_and_not_retried(conn):
    seed(conn, [1])
    f = FakeFetcher({url(1): (200, "<html>no data</html>")})
    assert details.enrich(conn, f, run_id=1)["no_json_ld"] == 1
    assert conn.execute("select http_status, json_ld from listing_details").fetchone() == (200, None)
    details.enrich(conn, f, run_id=1)
    assert len(f.calls) == 1


def test_http_error_is_recorded_network_error_is_retried(conn):
    seed(conn, [1, 2])
    f = FakeFetcher({url(1): (404, ""), url(2): OSError("boom")})
    stats = details.enrich(conn, f, run_id=1)
    assert stats["no_json_ld"] == 1 and stats["network_error"] == 1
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
