import json
from datetime import date

import pytest

from collector import config, db, health, market
from collector.feeds import FeedError
from corpus_ui import data, export, trends
from tests.collector.helpers import FakeFetcher
from tests.collector.test_ui import _client

TODAY = date(2026, 12, 26)


def dou_page(points, category="", **filters):
    def select(name, chosen, values):
        options = "".join(f'<option value="{v}"{" selected" if v == chosen else ""}>x</option>' for v in values)
        return f'<select name="{name}">{options}</select>'

    body = "".join(
        f"{{'date': '{m}', 'vacancies': {v}, 'vacancies_email': {e}, 'feedbacks': {f}}}," for m, v, e, f in points
    )
    others = "".join(select(k, v, ["", v]) for k, v in filters.items())
    return select("category", category, ["", "QA", "Front%20End"]) + others + f"<script>[{body}]</script>"


def djinni_page(category):
    points = [{"month": "2026-11-01T00:00:00", "jobs": 40, "applies_per_job": 78.26, "median": 0, "lower_bound": 1000}]
    blob = json.dumps(json.dumps(points))[1:-1]
    return (
        f'<input type="hidden" name="category" value="{category}"><script>JSON.parse("{blob}");'
        'const data = { applies: 900, pokes: 30 };</script><div id="candidates_card">'
        '<span class="fs-1" data-format="int"> 2394</span></div><div id="jobs_card">'
        '<span class="fs-1" data-format="int"> 65</span></div>'
    )


def test_dou_month_and_applications_only_over_vacancies_answered_on_the_site():
    points = market.parse_dou(dou_page([("Oct 26", 100, 40, 480), ("Nov 26", 90, 0, 0)]))
    assert points == [
        ("vacancies", date(2026, 10, 1), 100),
        ("applications_per_vacancy", date(2026, 10, 1), 12.0),
        ("vacancies", date(2026, 11, 1), 90),
    ]
    with pytest.raises(FeedError):
        market.parse_dou("<html></html>")


def test_djinni_skips_zeros_and_reads_todays_cards():
    found = {m: (d, v) for m, d, v in market.parse_djinni(djinni_page("qa_manual"), TODAY)}
    month = date(2026, 11, 1)
    assert found == {
        "vacancies_with_applications": (month, 40),
        "applications_per_vacancy": (month, 78.3),
        "offered_salary_low": (month, 1000),
        "candidates_now": (TODAY, 2394),
        "vacancies_now": (TODAY, 65),
        "applications_30d_now": (TODAY, 900),
        "offers_30d_now": (TODAY, 30),
    }


def test_djinni_expectations_and_a_double_filter():
    bands = json.dumps(json.dumps([{"bin": "<$500", "count": 177, "salary_min": 0, "salary_max": 500}]))[1:-1]
    page = (
        djinni_page("qa_manual")
        + f'<script>const data = JSON.parse("{bands}")\nconst avgRange =[1200.0, 2600.0]</script>'
    )
    found = {m: v for m, _d, v in market.parse_djinni(page, TODAY)}
    assert found["candidates_expecting_0_now"] == 177
    assert (found["expected_salary_low_now"], found["expected_salary_high_now"]) == (1200, 2600)
    with pytest.raises(FeedError):  # the bands alone are not the monthly history
        market.parse_djinni(f'<script>JSON.parse("{bands}")</script>', TODAY)

    slice_ = "city=remote&company_type=deftech"
    url = f"{market.DOU}?category=QA&{slice_}"
    half = dou_page([("Nov 26", 9, 1, 1)], "QA", city="remote", company_type="")
    with pytest.raises(FeedError, match="was not applied"):  # one of the two filters was ignored
        market.fetch(FakeFetcher({url: (200, half)}), "dou", "QA", slice_, TODAY)
    both = dou_page([("Nov 26", 9, 1, 1)], "QA", city="remote", company_type="deftech")
    assert market.fetch(FakeFetcher({url: (200, both)}), "dou", "QA", slice_, TODAY)[1][0][2] == 9


def test_a_page_that_ignored_the_filter_is_refused():
    """Both sites answer an unknown filter with the unfiltered page and status 200."""
    whole = dou_page([("Nov 26", 9000, 10, 10)])
    fetcher = FakeFetcher({f"{market.DOU}?category=QA": (200, whole)})
    with pytest.raises(FeedError, match="was not applied"):
        market.fetch(fetcher, "dou", "QA", "", TODAY)
    right = dou_page([("Nov 26", 300, 10, 10)], "QA", exp="0-1")
    fetcher = FakeFetcher({f"{market.DOU}?category=QA&exp=0-1": (200, right)})
    assert market.fetch(fetcher, "dou", "QA", "exp=0-1", TODAY)[1][0] == ("vacancies", date(2026, 11, 1), 300)
    assert market.categories(right) == ["QA", "Front End"]


def test_one_bad_page_loses_only_itself_and_a_restated_month_replaces_the_old(conn, monkeypatch):
    monkeypatch.setattr(market, "DJINNI_CATEGORIES", ("", "qa_manual"))
    monkeypatch.setattr(market, "DJINNI_SLICES", {})
    pages = {market.DJINNI: (200, djinni_page("")), f"{market.DJINNI}?category=qa_manual": (500, "")}
    rows, failed = market.collect_source(FakeFetcher(pages), "djinni", TODAY)
    assert failed == 1 and {r[1] for r in rows} == {""}

    db.sync_config(conn, config.SOURCES, [])
    assert market.due(conn) == ["djinni", "dou"]
    market.save(conn, rows)
    market.save(conn, [("djinni", "", "", "candidates_now", TODAY, 7)])
    values = {(r[3], r[4]): r[5] for r in data.market_series(conn)}
    assert values["candidates_now", "2026-12-26"] == 7 and len(values) == len(rows)
    assert market.due(conn) == ["dou"]  # Djinni was read a moment ago
    assert health.check_market(conn) == ["no market figures of dou yet"]
    conn.execute("update market_series set observed_at = now() - interval '4 days'")
    assert health.check_market(conn) == [
        "market figures of djinni are 96 h old (limit 72 h)",
        "no market figures of dou yet",
    ]


def months(category, slice_, now, before):
    """A year-on-year pair as the site gives it: the last three full months and the same three a year earlier."""
    return [
        ("dou", category, slice_, "vacancies", f"{y}-{m:02d}-01", float(v))
        for y, v in ((2026, now), (2025, before))
        for m in (9, 10, 11)
    ]


SERIES = [
    *months("", "", 200, 200),
    *months("", trends.DEFENCE, 80, 20),
    *months("QA", "", 60, 100),
    *months("QA", trends.DEFENCE, 20, 10),
    *months("QA", "exp=0-1", 10, 40),
    *months("QA", "exp=1-3", 10, 15),
    *months("QA", "exp=3-5", 10, 15),
    *months("QA", "exp=5plus", 30, 30),
    *months("", "exp=0-1", 20, 30),
    *[p for s in ("1-3", "3-5", "5plus") for p in months("", f"exp={s}", 20, 30)],
    *months("Ruby", "", 30, 5),
    ("djinni", "qa_manual", "", "candidates_now", "2026-12-26", 300.0),
    ("djinni", "qa_manual", "", "vacancies_now", "2026-12-26", 10.0),
    *months("", "city=remote", 100, 160),
    *months("", "city=remote&company_type=deftech", 10, 2),
    *months("QA", "city=remote", 30, 70),
    *months("QA", "city=remote&company_type=deftech", 2, 1),
    *[("djinni", "qa_manual", "", "vacancies_with_applications", f"2026-{m}-01", 30.0) for m in ("09", "10", "11")],
    *[
        ("djinni", "qa_manual", f"exp={y}", "candidates_now", "2026-12-26", v)
        for y, v in zip("01235", (10, 10, 10, 20, 50), strict=True)
    ],
    *[("djinni", "qa_manual", f"exp={y}", "vacancies_with_applications", "2026-11-01", 30.0) for y in "01235"],
    *[
        ("djinni", "qa_manual", f"work_format={f}", "applications_per_vacancy", f"2026-{m}-01", 9.0)
        for f, _n in trends.FORMATS
        for m in ("09", "10", "11")
    ],
    *[
        ("djinni", "qa_manual", f"work_format={f}", "vacancies_with_applications", f"2026-{m}-01", 30.0)
        for f, _n in trends.FORMATS
        for m in ("09", "10", "11")
    ],
    *[
        (*("djinni", c, "", f"candidates_expecting_{low}_now", "2026-12-26"), 25.0)
        for c in ("qa_manual", "qa_automation")
        for low in (0, 500, 1000, 7000)
    ],
    *[("djinni", "qa_manual", f"work_format={f}", "candidates_now", "2026-12-26", 9.0) for f, _n in trends.FORMATS],
    ("djinni", "qa_automation", "", "candidates_now", "2026-12-26", 90.0),
    ("djinni", "qa_automation", "", "vacancies_now", "2026-12-26", 10.0),
]


def test_a_year_is_the_same_months_and_defence_is_told_apart():
    y = trends.year(SERIES)
    assert (y["now"], y["before"]) == (
        ["2026-09-01", "2026-10-01", "2026-11-01"],
        ["2025-09-01", "2025-10-01", "2025-11-01"],
    )
    assert y["market"]["all"]["pct"] == 0 and y["market"]["defence"]["pct"] == 300
    assert y["market"]["rest"]["pct"] == -33  # 540 -> 360: a flat market that shrank outside defence
    assert y["qa"]["all"]["pct"] == -40 and y["qa"]["rest"]["pct"] == -56
    assert [c["category"] for c in y["categories"]] == ["QA"]  # 15 vacancies a year ago are too few for a percentage
    assert y["so_far"]["market"] is None  # January to August are missing, so nothing is said about the whole year
    (qa,) = y["watch"]
    assert qa["rest"] == -56 and qa["junior"] == [16.7, 40.0]  # now, a year ago
    assert {e["name"]: e["share"] for e in y["experience"]}["5+ років"] == 50.0


def test_a_missing_month_gives_no_year_instead_of_a_wrong_one():
    assert trends.year([p for p in SERIES if p[4] != "2025-10-01"]) is None
    whole = trends.year([p for p in SERIES if p[1:5] != ("QA", "", "vacancies", "2026-11-01")])
    assert whole["market"]["all"]["pct"] == 0 and whole["categories"] == [] and whole["qa"]["all"]["pct"] is None
    no_defence = trends.year([p for p in SERIES if p[2] != trends.DEFENCE or p[4] != "2026-11-01"])
    assert no_defence["qa"]["all"]["pct"] == -40 and no_defence["qa"]["rest"]["pct"] is None
    assert no_defence["watch"][0]["rest"] is None and no_defence["market"]["defence_share"] == [None, None]
    assert trends.year([p for p in SERIES if p[2] != "exp=1-3"])["experience"] == []
    assert trends.year([]) is None and trends.findings([]) == [] and trends.balance([]) == []


def test_remote_work_is_counted_without_defence_too():
    qa = trends.year(SERIES)["remote"]["qa"]
    assert qa["share"] == [50.0, 70.0] and qa["rest_share"] == [70.0, 76.7]  # (30-2)/(60-20), (70-1)/(100-10)
    lost = [p for p in SERIES if p[2] != "city=remote&company_type=deftech"]
    assert trends.year(lost)["remote"] == {"market": None, "qa": None}
    assert trends.shares(SERIES, {"qa": "QA"}, "city=remote")["qa"][0] == 70.0


def test_candidates_against_vacancies():
    (fit,) = trends.qa_fit(SERIES)  # nothing is known about automation by experience
    assert [x["a"] for x in fit["years"]] == [10.0, 10.0, 10.0, 20.0, 50.0]
    assert {x["vacancies"] for x in fit["years"]} == {10}  # one month of three had such vacancies: 30 / 3
    assert fit["bands"] == {0: 50.0, 1000: 25.0, 5000: 25.0}
    assert trends.qa_fit([p for p in SERIES if p[2] != "exp=2"]) == []
    stale = [(*p[:4], "2026-12-20", p[5]) if p[2] == "exp=5" and p[3] == "candidates_now" else p for p in SERIES]
    assert trends.qa_fit(stale) == []  # one cut from another day is not mixed with the rest


def test_a_new_month_on_the_base_page_alone_is_not_a_month_without_vacancies():
    january = [("djinni", "qa_manual", f"exp={y}", "candidates_now", "2027-01-02", 9.0) for y in "0123"]  # exp=5 failed
    new = [("djinni", "qa_manual", "", "vacancies_with_applications", "2026-12-01", 30.0), *january]
    (fit,) = trends.qa_fit(SERIES + new)
    assert fit["day"] == "2026-12-26" and fit["years"] == trends.qa_fit(SERIES)[0]["years"]


def test_the_site_loads_a_week_of_daily_snapshots_and_every_month(conn):
    db.sync_config(conn, config.SOURCES, [])
    old, new = date(2026, 12, 1), date(2026, 12, 26)
    market.save(conn, [("djinni", "", "", "candidates_now", d, 5) for d in (old, new)])
    market.save(conn, [("dou", "", "", "vacancies", date(2023, 12, 1), 5)])
    assert {(r[3], r[4]) for r in data.market_series(conn)} == {
        ("candidates_now", "2026-12-26"),
        ("vacancies", "2023-12-01"),
    }


def test_shares_by_experience_are_of_all_vacancies_and_a_lost_total_is_not_a_zero():
    y = trends.year(SERIES)
    assert [x["share"] for x in y["experience"]] == [16.7, 16.7, 16.7, 50.0] and y["experience"][0]["market"] == [
        10.0,
        15.0,
    ]
    lost = trends.year([p for p in SERIES if p[1:4] != ("", "", "vacancies")])
    assert not lost or all(x["market"] is None for x in lost["experience"])


def test_findings_name_both_sums():
    found = {f["key"]: f for f in trends.findings(SERIES)}
    assert (found["qa_year"]["value"], found["qa_year"]["n"], found["qa_year"]["of"]) == ("−40%", 180, 300)
    old = found["experience_year"]
    assert (old["value"], old["n"], old["of"], old["basis"]) == (
        "50.0%",
        90,
        180,
        "90 із 180 вакансій; рік тому 90 із 300",
    )
    assert found["candidates"]["value"] == "30.0"
    mean = found["format_applications"]
    assert (mean["value"], mean["n"], mean["of"]) == ("9.0", None, None) and "30 віддалених" in mean["basis"]


def test_pages_and_files_work_with_the_figures_without_them_and_without_the_table(conn, tmp_path, monkeypatch):
    from corpus_ui import app as ui

    client = _client(conn, tmp_path, monkeypatch)
    pages = [
        "/",
        "/ai",
        "/trends",
        "/llms.txt",
        "/report.pdf",
        "/export",
        "/export/all.zip",
        "/export/market_series.csv",
    ]
    urls = [f"{p}?scope=all" for p in pages] + [f"/table/{t}.csv?scope=all" for t in export.TABLES]

    def check():
        for url in urls:
            assert client.get(url).status_code == 200, url

    check()  # the table is there and empty, as on the day of the deployment
    db.sync_config(conn, config.SOURCES, [])
    market.save(conn, SERIES)
    ui._cache["value"]["market"] = data.market_series(conn)
    check()
    assert "−40%" in client.get("/trends").get_data(as_text=True)
    assert "40,0% → 16,7%" in client.get("/ai?scope=all").get_data(as_text=True)
    assert "QA: all,180,300,-40" in client.get("/table/market_year.csv").get_data(as_text=True)
    for lost in range(len(SERIES)):  # any page of the sites may fail on any day
        ui._cache["value"]["market"] = [p for p in SERIES if p[1:3] != SERIES[lost][1:3]]
        for url in ("/trends?scope=all", "/ai?scope=all", "/table/market_year.csv?scope=all"):
            page = client.get(url)
            assert page.status_code == 200 and "None" not in page.get_data(as_text=True), (url, SERIES[lost])
    conn.execute("drop table market_series")  # the site can be deployed before the collector migrates
    conn.commit()
    ui._cache["value"]["market"] = data.market_series(conn)
    assert ui._cache["value"]["market"] == [] and health.check_market(conn) == []
    check()
