from collector import db
from collector.config import Query, Source
from collector.run import DbSink, collect
from tests.collector.helpers import FakeFetcher, RateLimited, make_feed

SOURCES = [Source("dou", "jobs.dou.ua", 3, "limited", "test"), Source("djinni", "djinni.co", 3, "limited", "test")]
LIMITS = {"dou": 3, "djinni": 3}
ROOT = Query("dou:all", "dou", "https://dou/root")
CHILD = Query("dou:child", "dou", "https://dou/child", "dou:all")
DJ_ROOT = Query("djinni:qa", "djinni", "https://dj/root")


def run_once(conn, fetcher, queries):
    db.sync_config(conn, SOURCES, queries)
    run_id = db.start_run(conn, "test")
    sink = DbSink(conn, run_id)
    ok = collect(fetcher, queries, LIMITS, sink)
    db.finish_run(conn, run_id, ok, sink.totals["seen"], sink.totals["new"], sink.totals["changed"])
    return ok, sink.totals


def count(conn, table):
    return conn.execute(f"select count(*) from {table}").fetchone()[0]


def test_rerun_is_idempotent(conn):
    f = FakeFetcher({ROOT.url: (200, make_feed("dou", [1, 2]))})
    ok, t1 = run_once(conn, f, [ROOT])
    ok2, t2 = run_once(conn, f, [ROOT])
    assert ok and ok2
    assert (t1["new"], t2["new"], t2["changed"], t2["seen"]) == (2, 0, 0, 2)
    assert count(conn, "listings") == 2 and count(conn, "raw_items") == 2


def test_changed_text_appends_history_without_duplicating_listing(conn):
    run_once(conn, FakeFetcher({ROOT.url: (200, make_feed("dou", [1]))}), [ROOT])
    _, t = run_once(conn, FakeFetcher({ROOT.url: (200, make_feed("dou", [1], desc="<p>new text</p>"))}), [ROOT])
    assert t["changed"] == 1
    assert count(conn, "listings") == 1 and count(conn, "raw_items") == 2


def test_children_run_only_when_parent_saturated(conn):
    full = FakeFetcher({ROOT.url: (200, make_feed("dou", [1, 2, 3])), CHILD.url: (200, make_feed("dou", [3, 4]))})
    run_once(conn, full, [ROOT, CHILD])
    assert full.calls == [ROOT.url, CHILD.url]
    short = FakeFetcher({ROOT.url: (200, make_feed("dou", [1, 2]))})
    run_once(conn, short, [ROOT, CHILD])
    assert short.calls == [ROOT.url]
    sat = conn.execute("select query_id, is_saturated, coverage_status from query_runs order by id").fetchall()
    assert sat[0] == ("dou:all", True, "saturated") and sat[-1] == ("dou:all", False, "complete")


def test_empty_root_fails_the_run(conn):
    ok, _ = run_once(conn, FakeFetcher({ROOT.url: (200, make_feed("dou", []))}), [ROOT])
    assert not ok
    assert conn.execute("select status from collection_runs").fetchone()[0] == "failed"


def test_failing_child_is_a_gap_but_failing_root_fails(conn):
    f = FakeFetcher({ROOT.url: (200, make_feed("dou", [1, 2, 3])), CHILD.url: (500, "")})
    ok, _ = run_once(conn, f, [ROOT, CHILD])
    assert ok
    assert conn.execute("select coverage_status from query_runs where query_id = 'dou:child'").fetchone()[0] == "failed"
    ok, _ = run_once(conn, FakeFetcher({ROOT.url: (503, "")}), [ROOT])
    assert not ok


def test_rate_limit_skips_source_but_other_source_still_runs(conn):
    f = FakeFetcher({ROOT.url: RateLimited("429"), DJ_ROOT.url: (200, make_feed("djinni", [7]))})
    ok, t = run_once(conn, f, [ROOT, CHILD, DJ_ROOT])
    assert not ok and t["new"] == 1
    assert CHILD.url not in f.calls


def test_owner_decision_gates_collection(conn):
    db.sync_config(conn, SOURCES, [ROOT, DJ_ROOT])
    conn.execute("update source_registry set owner_decision = 'pending' where source = 'dou'")
    conn.commit()
    assert [r[0] for r in db.runnable_queries(conn)] == ["djinni:qa"]


def test_prohibited_source_never_runs_even_if_owner_accepted_risk(conn):
    db.sync_config(conn, SOURCES, [ROOT, DJ_ROOT])
    conn.execute("update source_registry set permission_status = 'prohibited' where source = 'djinni'")
    conn.commit()
    assert [r[0] for r in db.runnable_queries(conn)] == ["dou:all"]


def test_collection_method_is_stored_per_query(conn):
    lst = Query("dou:list", "dou", "https://dou/list", kind="dou_list")
    db.sync_config(conn, SOURCES, [ROOT, lst])
    rows = dict(conn.execute("select query_id, collection_method from source_queries").fetchall())
    assert rows == {"dou:all": "rss", "dou:list": "undocumented_endpoint"}


def test_sources_run_side_by_side_but_one_host_stays_in_order():
    import threading

    meet = threading.Barrier(2, timeout=5)

    class Fetch(FakeFetcher):
        def request(self, url, data=None, headers=None):
            if url in (ROOT.url, DJ_ROOT.url):
                meet.wait()  # breaks unless both sources are being fetched at the same moment
            return super().request(url, data, headers)

    f = Fetch(
        {
            ROOT.url: (200, make_feed("dou", [1, 2, 3])),
            CHILD.url: (200, make_feed("dou", [4])),
            DJ_ROOT.url: (200, make_feed("djinni", [7])),
        }
    )

    seen = []

    class Sink:
        def record(self, q, *_):
            seen.append(q.query_id)

    assert collect(f, [ROOT, CHILD, DJ_ROOT], LIMITS, Sink())
    assert [q for q in seen if q.startswith("dou")] == ["dou:all", "dou:child"]  # the child waits for its parent
    assert sorted(seen) == ["djinni:qa", "dou:all", "dou:child"]
