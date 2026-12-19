from collector.health import check


def add_run(conn, seen, status="ok", hours_ago=1):
    conn.execute(
        "insert into collection_runs(status, items_seen, finished_at, started_at) "
        "values (%s, %s, now() - make_interval(hours => %s), now() - make_interval(hours => %s))",
        (status, seen, hours_ago, hours_ago + 1),
    )
    conn.commit()


def test_no_runs_is_unhealthy(conn):
    assert check(conn) == ["no successful collection run yet"]


def test_failed_runs_do_not_count_as_fresh(conn):
    add_run(conn, 500, status="failed", hours_ago=1)
    assert check(conn) == ["no successful collection run yet"]


def test_healthy(conn):
    for hours in (30, 24, 18, 12, 6, 1):
        add_run(conn, 580, hours_ago=hours)
    assert check(conn) == []


def test_stale_run(conn):
    add_run(conn, 580, hours_ago=20)
    (problem,) = check(conn)
    assert "20" in problem and "limit 14" in problem


def test_zero_items(conn):
    add_run(conn, 0, hours_ago=1)
    assert check(conn) == ["last successful run saw 0 items"]


def test_sharp_drop_vs_median(conn):
    for hours in (30, 24, 18, 12, 6):
        add_run(conn, 580, hours_ago=hours)
    add_run(conn, 200, hours_ago=1)
    (problem,) = check(conn)
    assert "200" in problem and "median is 580" in problem


def test_short_history_does_not_trigger_drop_alert(conn):
    add_run(conn, 580, hours_ago=6)
    add_run(conn, 100, hours_ago=1)
    assert check(conn) == []
