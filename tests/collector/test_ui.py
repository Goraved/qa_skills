import csv
import io
import itertools
import json
import os
import sqlite3
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from collector import db, dedup
from corpus_ui import data, stats
from tests.collector.test_dedup import stored
from tests.collector.test_skills import small_dictionary

NOW = datetime(2026, 12, 19, 12, 0)


def row(source, ext, group, **kw):
    base = {
        "source": source,
        "id": ext,
        "title": "QA Engineer",
        "url": "u",
        "company": "Acme",
        "group": group,
        "levels": [],
        "roles": [],
        "skills": {},
        "ai": {},
        "analysed": True,
        "first_seen": NOW,
        "last_seen": NOW,
        "qa_like": True,
        "salary": None,
        "salary_uah": None,
        "deferment": False,
        "work_format": None,
        "place": None,
        "remote": False,
        "domain": None,
        "experience": None,
        "english": None,
        "views": None,
        "applications": None,
        "window": None,
        "salary_level": None,
        "per_day": None,
        "republished": False,
        "company_type": None,
        "deftech": False,
        "english_text": None,
        "experience_text": None,
        "level_by_experience": None,
        "sections": {},
        "published": None,
        "text_source": None,
        "source_date_raw": None,
    }
    return {**base, **kw}


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Junior QA в Mornhouse, $800–1100, Київ", (800, 1100)),
        ("QA $2 500", (2500, 2500)),
        ("QA $1,000 - $1,500", (1000, 1500)),
        ("QA 1000 грн", None),
        ("QA $5", None),
        (None, None),
        ("$800–400", None),
    ],
)
def test_usd_range(text, expected):
    assert data.usd_range(text) == expected


def test_skill_table_counts_groups_not_listings():
    sk = {"Python": ("language", "requirements", "e")}
    rows = [row("dou", "1", "g1", skills=sk), row("djinni", "2", "g1", skills=sk), row("dou", "3", "g2")]
    t = stats.skill_table(rows)
    assert t["total"] == 2
    assert len(t["rows"]) == 1
    got = {k: t["rows"][0][k] for k in ("skill", "category", "groups", "pct", "by_source")}
    assert got == {
        "skill": "Python",
        "category": "language",
        "groups": 1,
        "pct": 50.0,
        "by_source": {"dou": 1, "djinni": 1},
    }
    assert stats.skill_table(rows, "process")["rows"] == []


def test_a_skill_is_required_when_any_listing_requires_it_and_unclear_is_kept_apart():
    sk = {"Python": ("language", "requirements", "e")}
    part = lambda *p: {"Python": set(p)}
    rows = [
        row("dou", "1", "g1", skills=sk, sections=part("nice_to_have")),
        row("djinni", "2", "g1", skills=sk, sections=part("requirements")),
        row("dou", "3", "g2", skills=sk, sections=part("nice_to_have", "unknown")),
        row("dou", "4", "g3", skills=sk, sections=part("unknown")),
    ]
    r = stats.skill_table(rows)["rows"][0]
    assert (r["groups"], r["required"], r["nice"], r["unclear"]) == (3, 1, 1, 1)


def test_company_filter_keeps_whole_vacancies_and_sees_past_an_agency():
    rows = [
        row("dou", "1", "g1", company_type="agency"),
        row("djinni", "2", "g1", company_type="product"),
        row("dou", "3", "g2", company_type="product", deftech=True),
        row("dou", "4", "g3"),
    ]
    ids = lambda *a: [r["id"] for r in stats.of_type(rows, *a)]
    assert ids("product") == ["1", "2", "3"] and ids("product", True) == ["1", "2"]
    assert ids("agency") == [] and ids("unknown") == ["4"] and ids("", True) == ["1", "2", "4"]


def test_role_comes_from_the_title_first_then_from_what_is_required():
    def role(roles=(), **skills):
        sk = {n.replace("_", " "): (cat, "x", "e") for n, (cat, _p) in skills.items()}
        parts = {n.replace("_", " "): {p} for n, (_c, p) in skills.items()}
        info = stats.group_info([row("dou", "1", "g", roles=list(roles), skills=sk, sections=parts)])
        return stats.roles_of(info["g"])

    must, nice = ("web_automation", "requirements"), ("web_automation", "nice_to_have")
    assert role(["manual"], Playwright=must) == ({"manual"}, "title")
    assert role(Playwright=must) == ({"automation"}, "text")
    assert role(Playwright=nice) == (set(), None)
    assert role(UART=("embedded", "requirements"), UAV=("embedded", "requirements")) == (set(), None)
    assert role(UART=("embedded", "requirements"), Electronics=("embedded", "requirements"))[0] == {"hardware"}


def test_history_skips_unfinished_days_and_later_added_queries_and_turns_to_weeks():
    at = lambda d: datetime(2026, 12, 1, 12, tzinfo=UTC) + timedelta(days=d)
    sk = {"Python": ("language", "requirements", "e")}
    rows = [
        row("dou", "1", "1", first_seen=at(0), last_seen=at(5), skills=sk),
        row("dou", "2", "2", first_seen=at(2), last_seen=at(5)),
        row("ats", "3", "3", first_seen=at(2), last_seen=at(5), skills=sk, added=True),
    ]
    h = stats.skill_history(rows)
    assert h["unit"] == "day" and h["days"][0] == "2026-12-02" and h["days"][-1] == "2026-12-05"
    assert h["total"] == [1, 2, 2, 2] and h["skills"]["Python"] == [1, 1, 1, 1]
    h = stats.skill_history([row("dou", "1", "1", first_seen=at(0), last_seen=at(40), skills=sk)])
    assert h["unit"] == "week" and h["days"][0] == "2026-12-07" and len(h["days"]) == 4
    assert stats.skill_history([])["days"] == []


def test_company_filter_reaches_downloads_also_for_all_listings(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch)
    lines = lambda url: len(client.get(url).get_data(as_text=True).strip().splitlines())
    everything = lines("/export/listings.csv?scope=all")
    assert everything > 1 and lines("/export/listings.csv?scope=all&type=state") == 1
    assert lines("/export/listings.csv?scope=all&type=unknown") <= everything
    page = client.get("/skills?type=state").get_data(as_text=True)
    assert "Лише частина ринку" in page and "type=state" in page


def test_overview_reports_cross_source_share():
    rows = [row("dou", "1", "g1"), row("djinni", "2", "g1"), row("dou", "3", "g2")]
    o = stats.overview(rows)
    dou = next(s for s in o["per_source"] if s["source"] == "dou")
    assert (o["groups"], o["cross_groups"], dou["shared"], dou["shared_pct"]) == (2, 1, 1, 50.0)


def test_market_levels_and_salary_use_stated_values_only():
    rows = [
        row("dou", "1", "g1", levels=[1], salary=(800, 1200)),
        row("dou", "2", "g2", levels=[1], salary=(1000, 1400)),
        row("dou", "3", "g3"),
        row("djinni", "4", "g4", levels=[3], work_format="Тільки віддалено", views=50, applications=3),
    ]
    m = stats.market(rows)
    assert {x["name"]: x["n"] for x in m["levels"]} == {"Junior": 2, "Senior": 1, "не вказано в назві": 1}
    assert m["salary"] == [{"level": "Junior", "n": 2, "median": 1100, "low": 1000, "high": 1200}]
    assert m["work_format"][0]["pct"] == 100.0 and m["popular"][0]["id"] == "4"
    assert m["salary_cover"]["dou"] == (2, 3)


def test_qa_like_rule_does_not_punish_snippet_only_sources():
    assert data.STRONG_QA_TITLE.search("Senior QA Engineer") and data.STRONG_QA_TITLE.search("Software Tester")
    assert not data.STRONG_QA_TITLE.search("Консультант тестувальник по догляду за обличчям")
    assert not data.STRONG_QA_TITLE.search("Менеджер з продажу (Pharma)")


def test_scope_filter():
    rows = [row("dou", "1", "g1"), row("dou", "2", "g2", qa_like=False)]
    assert len(stats.in_scope(rows)) == 1 and len(stats.in_scope(rows, qa_only=False)) == 2


# ------------------------------------------------------------------ deeper analytics
def sk(*names, cat="tool", section="requirements"):
    return {n: (cat, section, "ev") for n in names}


def test_skills_by_level_counts_groups_and_excludes_unlabelled_from_level_columns():
    rows = [
        row("dou", "1", "g1", levels=[1], skills=sk("Python")),
        row("dou", "2", "g2", levels=[3], skills=sk("Python")),
        row("dou", "3", "g3", levels=[3]),
        row("dou", "4", "g4", skills=sk("Python")),
    ]
    t = stats.skills_by_level(rows)
    assert (t["total"], t["unlabelled"]) == (4, 1)
    py = t["rows"][0]
    assert py["pct"] == 75.0
    cells = {lv: c for (lv, _n), c in zip(t["levels"], py["cells"], strict=True)}
    assert cells["Junior"] == {"n": 1, "pct": 100.0} and cells["Senior"] == {"n": 1, "pct": 50.0}
    assert stats.filter_level(rows, "Senior") == [rows[1], rows[2]] and stats.filter_level(rows, None) == rows


def test_group_info_merges_sections_and_levels_across_listings_of_one_group():
    a = row("dou", "1", "g1", levels=[1], skills=sk("Python"), sections={"Python": {"title"}})
    b = row("djinni", "2", "g1", levels=[2], skills=sk("Python"), sections={"Python": {"requirements"}})
    g = stats.group_info([a, b])["g1"]
    assert g["levels"] == {"Junior", "Middle"} and g["skills"]["Python"][1] == {"title", "requirements"}
    assert g["sources"] == {"dou", "djinni"}


def test_stacks_matrix_pairs_and_support_only_among_automation_groups():
    auto = sk("Test automation", "Playwright", "TypeScript")
    rows = [
        row("dou", "1", "g1", skills=auto | sk("Docker", cat="infra")),
        row("dou", "2", "g2", skills=auto),
        row("dou", "3", "g3", skills=sk("Playwright", "Python")),
        row("dou", "4", "g4", skills=sk("Test automation", "Selenium", "Python")),
    ]
    s = stats.stacks(rows)
    assert (s["automation_groups"], s["total"]) == (3, 4)
    pw = next(m for m in s["matrix"] if m["framework"] == "Playwright")
    assert (
        pw["total"] == 2
        and pw["cells"][stats.LANGUAGES.index("TypeScript")] == 2
        and pw["cells"][stats.LANGUAGES.index("Python")] == 0
    )
    assert s["support"] == [{"name": "Docker", "n": 1, "pct": pytest.approx(33.3, abs=0.1)}]
    assert s["pairs"][0]["n"] >= 2


def test_ai_share_by_level_and_source_and_requirement_examples():
    rows = [
        row(
            "dou", "1", "g1", levels=[3], skills=sk("Claude", cat="ai_usage"), ai={"uses": "with Claude", "review": "r"}
        ),
        row("dou", "2", "g2", levels=[3], ai={"tests": "testing AI agents"}),
        row("djinni", "3", "g3", levels=[1], skills=sk("Python")),
        row("djinni", "4", "g4", levels=[1], ai={"context": "an AI company"}),
    ]
    a = stats.ai(rows)
    assert (a["total"], a["uses"], a["uses_pct"]) == (4, 2, 50.0)
    assert {x["name"]: x["pct"] for x in a["levels"]}["Senior"] == 100.0 and {x["name"]: x["pct"] for x in a["levels"]}[
        "Junior"
    ] == 0.0
    assert {x["name"]: x["pct"] for x in a["by_source"]} == {"dou": 100.0, "djinni": 0.0}
    assert [(e["flag"], e["id"]) for e in a["examples"]] == [("review", "1"), ("tests", "2"), ("uses", "1")]
    assert {r["key"]: r["n"] for r in a["roles"]} == {"uses": 1, "tests": 1, "review": 1, "context": 1}
    assert a["silent"] == 1
    assert a["tools"][0]["name"] == "Claude"


def test_companies_skip_unknown_and_count_groups_not_listings():
    rows = [
        row("dou", "1", "g1", company="Acme", skills=sk("Python")),
        row("djinni", "2", "g1", company="Acme", views=100),
        row("dou", "3", "g2", company="Acme"),
        row("dou", "4", "g3", company="?"),
        row("dou", "5", "g4", company="Beta"),
    ]
    c = stats.companies(rows)
    assert [(x["company"], x["groups"], x["listings"]) for x in c] == [("Acme", 2, 3), ("Beta", 1, 1)]
    assert c[0]["views"] == 100 and c[0]["top"] == ["Python"] and c[0]["sources"] == ["djinni", "dou"]


def test_co_skills_lift_is_relative_to_the_whole_sample():
    rows = [
        row("dou", "1", "g1", skills=sk("A", "B")),
        row("dou", "2", "g2", skills=sk("A", "B")),
        row("dou", "3", "g3", skills=sk("B")),
        row("dou", "4", "g4", skills=sk("C")),
    ]
    co, n = stats.co_skills(rows, "A")
    assert n == 2 and co == [{"skill": "B", "n": 2, "pct": 100.0, "lift": pytest.approx(1.3, abs=0.05)}]


def test_competition_never_mixes_30_day_and_all_time_application_counts():
    rows = [
        row("djinni", "1", "g1", views=200, applications=20, window=30, levels=[3]),
        row("djinni", "2", "g2", views=100, applications=2, window=30, levels=[3]),
        row("djinni", "3", "g3", views=100, applications=8, window=30, levels=[3]),
        row("djinni", "4", "g4", views=400, applications=40, window=30, levels=[3]),
        row("djinni", "5", "g5", views=1000, applications=500, window=None),
        row("dou", "6", "g6", views=9, applications=9),
    ]
    c = stats.competition(rows)
    assert c["all"]["n"] == 5 and c["window"]["n"] == 4 and c["alltime"]["n"] == 1
    assert c["window"]["applications"] == 14  # median of 20, 2, 8, 40 is (8+20)/2
    assert c["by_level"][0]["name"] == "Senior" and c["by_level"][0]["n"] == 4
    assert c["top"][0]["id"] == "4" and c["quiet"][0]["id"] == "2"


def test_quality_reports_fill_rates_and_coverage():
    rows = [
        row("dou", "1", "g1", company="?", skills=sk("A"), text_source="feed"),
        row("dou", "2", "g2", levels=[1], salary=(1, 2)),
        row("robota", "3", "g3", text_source="snippet", skills=sk("A", "B")),
    ]
    q = stats.quality(rows, [("dou", "complete", 3), ("dou", "saturated", 1)])
    dou = next(s for s in q["per_source"] if s["source"] == "dou")
    assert (dou["n"], dou["company"], dou["level"], dou["salary"], dou["skills"], dou["avg_skills"]) == (
        2,
        50.0,
        50.0,
        50.0,
        50.0,
        0.5,
    )
    assert q["coverage"] == {"dou": {"complete": 3, "saturated": 1}} and [r["id"] for r in q["empty_skills"]] == ["2"]


# ------------------------------------------------------------------ pages on a real (test) database
def test_every_page_renders_on_the_loaded_corpus(conn, tmp_path, monkeypatch):
    from corpus_ui import app as ui

    stored(conn)
    from collector import skills

    skills.analyze(conn, small_dictionary(tmp_path, "word5"))  # present in the stored test text
    facts = dedup.load_facts(conn)
    members, decisions, _ = dedup.build(facts, set(), set())
    dedup.save(conn, facts, members, decisions)
    loaded = data.load(conn)
    assert len(loaded["rows"]) == 4 and all(r["analysed"] for r in loaded["rows"])
    monkeypatch.setattr(ui, "_cache", {"at": time.time(), "value": loaded})
    client = ui.app.test_client()
    pages = [
        "/",
        "/?scope=all",
        "/skills",
        "/skills?cat=language",
        "/market",
        "/vacancies",
        "/vacancies?q=zeta&source=dou",
        "/vacancy/dou/101",
        "/skills/word5?scope=all",
        "/levels",
        "/stacks",
        "/ai",
        "/companies",
        "/competition",
        "/quality",
        "/export",
        "/levels?scope=all",
    ]
    for url in pages:
        resp = client.get(url)
        assert resp.status_code == 200, url
    assert b"Acme" in client.get("/vacancies?scope=all").data
    assert client.get("/vacancy/dou/nope").status_code == 404
    # every page says when data was last collected, also one that shows no data itself
    finished = conn.execute(
        "update collection_runs set status = 'ok', finished_at = '2026-12-20 10:07:00+00' returning finished_at"
    ).fetchall()[0][0]
    ui._cache["value"] = data.load(conn)
    assert finished.isoformat().encode() in client.get("/guide").data
    assert client.get("/new").status_code == 200
    day = client.get("/new.json?scope=all").get_json()
    assert day["data_as_of"] == finished.isoformat() and {"new", "older", "gone"} <= day.keys()
    assert client.get("/skills/Nothing?scope=all").status_code == 404

    # for scripts and agents: the date is in the page itself, headings do not jump, dropping the tags glues nothing
    for url in [*pages, "/new", "/compare", "/salaries", "/guide", "/report"]:
        main = client.get(url).data.decode().split("<main", 1)[1]
        heads = [int(n) for n in re.findall(r"<h([1-6])", main)]
        assert all(b <= a + 1 for a, b in itertools.pairwise(heads)), (url, heads)
        assert "Дані станом на" in main, url
        assert not re.search(r"</(td|th|li|dt|dd|small|span|b)><[a-z]", main), url
        assert not re.search(r"[^\W\d_]\d+ з \d", re.sub(r"<[^>]+>", "", main)), url  # "Senior36 з 52"
    # and one address leads to everything
    from collector import db  # the raw files read the database itself

    path = conn.execute("show search_path").fetchone()[0].split(",")[0].strip()
    monkeypatch.setattr(
        ui, "connect", lambda: db.connect(os.environ["TEST_DATABASE_URL"], options=f"-c search_path={path}")
    )
    index = client.get("/llms.txt")
    text = index.data.decode()
    assert index.mimetype == "text/plain" and finished.astimezone(UTC).strftime("%d.%m.%Y %H:%M UTC") in text
    listed = re.findall(r"http://localhost(/[^\s)]*)", text)
    assert {"/new.json", "/export/listings.csv", "/table/vacancies.csv", "/companies"} <= set(listed)
    for url in listed:
        resp = client.get(url)
        resp.get_data()
        assert resp.status_code == 200, url
    assert "/llms.txt" in client.get("/robots.txt").data.decode()


# ------------------------------------------------------------------ CSV export

from corpus_ui import export


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, ""),
        (True, "true"),
        ("=SUM(A1)", "'=SUM(A1)"),
        ("-5 грн", "'-5 грн"),
        ("@x", "'@x"),
        ("+380", "'+380"),
        ("QA", "QA"),
        (5, 5),
        (-5, -5),
        (["a", "b"], "a; b"),
        ({"k": "в"}, '{"k": "в"}'),
        (NOW, "2026-12-19T12:00:00"),
    ],
)
def test_cell(value, expected):
    assert export.cell(value) == expected


def test_to_csv_has_bom_and_survives_commas_quotes_and_newlines():
    raw = export.to_csv(["a", "b"], [("x, y", 'he said "hi"\nok'), (None, "=1+1")])
    assert raw.startswith("﻿".encode())
    back = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert back == [["a", "b"], ["x, y", 'he said "hi"\nok'], ["", "'=1+1"]]


def test_parse_period_is_utc_and_end_inclusive():
    start, end = export.parse_period("2026-12-19", "2026-12-19")
    assert (end - start).days == 1 and start.tzinfo is not None
    assert export.parse_period(None, None) == (None, None)
    for bad in (("2026-13-01", None), ("2026-12-20", "2026-12-19"), ("yesterday", None)):
        with pytest.raises(ValueError):
            export.parse_period(*bad)


def test_csv_routes_filter_by_period_source_and_validate(conn, tmp_path, monkeypatch):
    from corpus_ui import app as ui

    stored(conn)
    from collector import skills

    skills.analyze(conn, small_dictionary(tmp_path, "word5"))
    facts = dedup.load_facts(conn)
    members, decisions, _ = dedup.build(facts, set(), set())
    dedup.save(conn, facts, members, decisions)
    path = conn.execute("show search_path").fetchone()[0].split(",")[0].strip()
    url = os.environ["TEST_DATABASE_URL"]
    from collector import db

    monkeypatch.setattr(ui, "connect", lambda: db.connect(url, options=f"-c search_path={path}"))
    monkeypatch.setattr(ui, "_cache", {"at": time.time(), "value": data.load(conn)})
    client = ui.app.test_client()

    def get(name, query=""):
        resp = client.get(f"/export/{name}.csv?{query}")
        assert resp.status_code == 200, (name, query)
        return list(csv.reader(io.StringIO(resp.data.decode("utf-8-sig"))))

    everything = "from=2000-01-01&to=2999-12-31&scope=all"
    assert len(get("listings", everything)) == 1 + 4
    assert len(get("listings", "from=2000-01-01&to=2000-01-02&scope=all")) == 1  # nothing active that long ago
    assert len(get("listings", everything + "&source=djinni")) == 1  # a real source with no rows
    header, first = get("listings", everything)[:2]
    assert header[:3] == ["source", "external_id", "url"] and first[0] == "dou"
    skill_rows = get("skills", everything)
    assert (
        skill_rows[0][6:9] == ["skill", "category", "section"]
        and len(skill_rows) == 1 + 4
        and skill_rows[1][6] == "word5"
    )
    raw = get("raw_items", everything)
    assert len(raw) == 5 and raw[1][-1].startswith("<item>")
    assert (
        len(get("observations", everything)) == 1
        and len(get("groups", everything)) == 5
        and len(get("query_runs", everything)) == 2
    )
    resp = client.get("/export/listings.csv?" + everything)
    assert resp.headers["Content-Disposition"] == 'inline; filename="qa_skills_listings_2000-01-01_2999-12-31.csv"'
    assert resp.mimetype == "text/csv"
    assert client.get("/export/listings.csv?from=nope").status_code == 400
    assert client.get("/export/passwords.csv").status_code == 404
    page = client.get("/export?" + everything)
    assert page.status_code == 200 and "Оголошення".encode() in page.data


# ------------------------------------------------------------------ period, insights, design tokens, new routes
import re
from datetime import timedelta

D = datetime(2026, 12, 19, 12, 0)


def test_filter_period_uses_the_active_interval_not_just_first_seen():
    rows = [
        row("dou", "old", "g1", first_seen=D - timedelta(days=30), last_seen=D - timedelta(days=20)),
        row("dou", "long", "g2", first_seen=D - timedelta(days=30), last_seen=D),
        row(
            "dou",
            "new",
            "g3",
            first_seen=D,
            last_seen=D,
        ),
        row("dou", "aware", "g4", first_seen=D.replace(tzinfo=UTC), last_seen=D.replace(tzinfo=UTC)),
    ]
    ids = lambda s, e: sorted(r["id"] for r in stats.filter_period(rows, s, e))
    day = lambda n: datetime(2026, 12, 19, tzinfo=UTC) + timedelta(days=n)
    assert ids(None, None) == ["aware", "long", "new", "old"]
    assert ids(day(0), day(1)) == ["aware", "long", "new"]  # `old` ended earlier, `long` is still active
    assert ids(day(-25), day(-24)) == ["long", "old"]  # an interval with no new first_seen still counts
    assert ids(day(1), None) == [] and ids(None, day(-40)) == []


def _market(n, **kw):
    return [
        row(
            "dou",
            str(i),
            f"g{i}",
            skills={"Test automation": ("practice", "requirements", "e"), **kw.get("sk", {})},
            levels=kw.get("levels", []),
        )
        for i in range(n)
    ]


def test_insights_are_suppressed_when_the_sample_is_too_small():
    assert stats.insights(_market(stats.MIN_GROUPS - 1)) == []
    found = {f["key"]: f for f in stats.insights(_market(stats.MIN_GROUPS))}
    assert (
        found["automation"]["n"] == found["automation"]["of"] == stats.MIN_GROUPS
        and found["automation"]["value"] == "100.0%"
    )
    assert "level_gap" not in found and "remote" not in found  # no levels, no Djinni metrics
    assert (
        found["salary"]["n"] == 0 and "рано" in found["salary"]["text"]
    )  # missing salaries are reported as a coverage gap, not hidden


def test_insights_level_gap_needs_enough_groups_per_level():
    ai = {"Claude": ("ai", "requirements", "e")}
    senior = [
        row("dou", f"s{i}", f"s{i}", levels=[3], skills={"Test automation": ("p", "requirements", "e"), **ai})
        for i in range(3)
    ]
    junior = [
        row("dou", f"j{i}", f"j{i}", levels=[1], skills={"Test automation": ("p", "requirements", "e")})
        for i in range(3)
    ]
    keys = {f["key"] for f in stats.insights(_market(40) + senior + junior)}
    assert "level_gap" not in keys  # 3 groups per level is below MIN_LEVEL_N


def test_timeline_has_one_point_per_utc_day_and_survives_naive_and_aware_times():
    rows = [
        row("dou", "a", "g1", first_seen=D, last_seen=D + timedelta(days=2)),
        row("dou", "b", "g2", first_seen=(D + timedelta(days=1)).replace(tzinfo=UTC), last_seen=D + timedelta(days=1)),
    ]
    t = stats.timeline(rows)
    assert (
        t["days"] == ["2026-12-19", "2026-12-20", "2026-12-21"] and t["first"] == [1, 1, 0] and t["active"] == [1, 2, 1]
    )
    assert stats.timeline([]) == {"days": [], "first": [], "active": []}


def _lum(hex_):
    c = [int(hex_[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _ratio(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_design_tokens_meet_wcag_aa_contrast_in_both_themes():
    css = Path("public/static/ui.css").read_text(encoding="utf-8")
    tokens = {n: m for n, *m in re.findall(r"--([a-z-]+):light-dark\((#[0-9a-f]{6}),(#[0-9a-f]{6})\)", css)}
    for theme in (0, 1):
        t = {n: v[theme] for n, v in tokens.items()}
        for fg in ("ink", "mut", "acc", "hot", "ok", "warn"):
            for bg in ("bg", "surface", "raised"):
                assert _ratio(t[fg], t[bg]) >= 4.5, (theme, fg, bg, _ratio(t[fg], t[bg]))
        assert _ratio(t["on-acc"], t["acc"]) >= 4.5, (theme, "button text")
        assert _ratio(t["line-strong"], t["bg"]) >= 3, (theme, "control borders")


def _client(conn, tmp_path, monkeypatch, extra_rows=()):
    from collector import db, skills
    from corpus_ui import app as ui

    stored(conn)
    skills.analyze(conn, small_dictionary(tmp_path, "word5"))
    facts = dedup.load_facts(conn)
    members, decisions, _ = dedup.build(facts, set(), set())
    dedup.save(conn, facts, members, decisions)
    path = conn.execute("show search_path").fetchone()[0].split(",")[0].strip()
    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setattr(ui, "connect", lambda: db.connect(url, options=f"-c search_path={path}"))
    loaded = data.load(conn)
    loaded["rows"] = loaded["rows"] + list(extra_rows)
    monkeypatch.setattr(ui, "_cache", {"at": time.time(), "value": loaded})
    return ui.app.test_client()


def test_a_later_added_category_is_announced_and_outside_figures_carry_their_source(conn, tmp_path, monkeypatch):
    from collector import config, db
    from corpus_ui import app as ui

    client = _client(conn, tmp_path, monkeypatch)
    conn.execute("update collection_runs set status = 'ok', finished_at = '2026-12-20 10:07:00+00'")
    assert data.load(conn)["widened"] == []  # nothing from that category yet, so no note
    added = next(q for q in config.QUERIES if q.query_id == "djinni:qa-hardware")
    db.sync_config(conn, [s for s in config.SOURCES if s.name == "djinni"], [added])
    conn.execute(
        "insert into query_runs(run_id, query_id, requested_at, http_status, response_count, source_limit, "
        "is_saturated, coverage_status) values ((select max(run_id) from collection_runs), %s, "
        "'2026-12-22 04:00:00+00', 200, 47, 75, false, 'complete')",
        (added.query_id,),
    )
    ui._cache["value"] = data.load(conn)
    for url in ("/new", "/quality", "/llms.txt"):
        assert "З 22.12.2026 у зборі категорія Djinni" in client.get(url).data.decode(), url
    change = client.get("/new.json").get_json()["coverage_changes"]
    assert [c["first_collected"][:10] for c in change] == ["2026-12-22"]
    for url, source in (("/competition", "blog.djinni.co"), ("/ai", "blog.djinni.co"), ("/llms.txt", "dou.ua/lenta")):
        assert source in client.get(f"{url}?scope=all").data.decode(), url


def test_skill_names_with_a_slash_resolve_and_links_encode_them(conn, tmp_path, monkeypatch):
    extra = row("dou", "slash", "gs", skills={"CI/CD": ("devops", "requirements", "uses CI/CD")})
    client = _client(conn, tmp_path, monkeypatch, [extra])
    assert client.get("/skills/CI/CD?scope=all").status_code == 200
    assert client.get("/skills/CI%2FCD?scope=all").status_code == 200
    assert (
        b'href="/skills/CI/CD' in client.get("/skills?scope=all").data
        or b'href="/skills/CI%2FCD' in client.get("/skills?scope=all").data
    )


def test_period_and_scope_are_carried_in_navigation_and_bad_dates_are_rejected(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch)
    html = client.get("/?scope=all&from=2000-01-01&to=2999-12-31").data.decode()
    assert 'href="/levels?scope=all&amp;from=2000-01-01&amp;to=2999-12-31"' in html
    assert client.get("/?from=nope").status_code == 400
    assert client.get("/?from=2026-12-31&to=2026-01-01").status_code == 400
    empty = client.get("/?scope=all&from=2000-01-01&to=2000-01-02")
    assert empty.status_code == 200 and "Немає оголошень".encode() in empty.data


def test_every_new_page_and_table_csv_renders(conn, tmp_path, monkeypatch):
    from corpus_ui import export

    client = _client(conn, tmp_path, monkeypatch)
    for url in [
        "/salaries",
        "/report",
        "/export?from=2000-01-01&to=2999-12-31",
        "/salaries?scope=all&from=2000-01-01&to=2000-01-02",
    ]:
        assert client.get(url).status_code == 200, url
    for name in export.TABLES:
        resp = client.get(f"/table/{name}.csv?scope=all")
        assert resp.status_code == 200 and resp.mimetype == "text/csv", name
        assert resp.data.startswith(b"\xef\xbb\xbf"), name  # BOM so Excel reads Ukrainian
    assert client.get("/table/passwords.csv").status_code == 404


def test_zip_bundle_has_every_dataset_and_table_plus_a_readme(conn, tmp_path, monkeypatch):
    import zipfile

    from corpus_ui import export

    client = _client(conn, tmp_path, monkeypatch)
    resp = client.get("/export/all.zip?from=2000-01-01&to=2999-12-31&scope=all")
    assert resp.status_code == 200 and resp.mimetype == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(resp.data))
    names = set(z.namelist())
    assert {f"raw/{n}.csv" for n in export.DATASETS} <= names and {f"analytics/{n}.csv" for n in export.TABLES} <= names
    readme = z.read("README.txt").decode()
    assert "2000-01-01" in readme or "весь час" in readme or "01.01.2000" in readme
    assert client.get("/export/all.zip?from=nope").status_code == 400


def test_pdf_report_is_a_pdf_neutral_and_handles_empty_periods(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch)
    full = client.get("/report.pdf?scope=all&from=2000-01-01&to=2999-12-31")
    assert full.status_code == 200 and full.mimetype == "application/pdf" and full.data.startswith(b"%PDF")
    assert full.headers["Content-Disposition"].startswith('attachment; filename="qa_skills_report_')
    empty = client.get("/report.pdf?scope=all&from=2000-01-01&to=2000-01-02")
    assert empty.status_code == 200 and empty.data.startswith(b"%PDF")  # no crash on an empty period
    assert client.get("/report.pdf?from=nope").status_code == 400


def test_exports_never_contain_recruiter_contacts(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch)
    everything = "from=2000-01-01&to=2999-12-31&scope=all"
    blob = b"".join(
        client.get(f"/export/{n}.csv?{everything}").data for n in ("listings", "skills", "groups", "observations")
    )
    assert not re.search(rb"[\w.+-]+@[\w-]+\.[\w.]+", blob), "email-like text leaked into an export"


# ------------------------------------------------------------------ deployment: gate, favicon, entrypoint, dependency lists
def _pinned(name="requirements.txt"):
    """Package name -> version for every `name==x.y` line of a pip requirements file."""
    pins = re.findall(
        r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^\s;]+)", Path(name).read_text(encoding="utf-8"), re.MULTILINE
    )
    return {n.lower().replace("_", "-"): v for n, v in pins}


def test_vercel_requirements_pin_what_pyproject_declares_and_nothing_from_dev():
    import tomllib

    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    declared = {re.split(r"[\[<>=!~ ]", d)[0].lower().replace("_", "-") for d in project["project"]["dependencies"]}
    groups = project["dependency-groups"].values()  # dev includes the collector's own group
    dev = {re.split(r"[\[<>=!~ ]", d)[0].lower() for g in groups for d in g if isinstance(d, str)}
    pins = _pinned()  # Vercel reads requirements.txt only; `uv export` writes it from uv.lock
    assert declared <= pins.keys(), declared - pins.keys()
    assert not dev & pins.keys(), dev & pins.keys()
    assert Path(".python-version").read_text().strip() == "3.15"


def test_templates_have_no_static_inline_styles():
    # djLint's inline-style rule is off (data-driven bars need it), so this keeps hand-written styles out
    bad = [
        f"{p.name}: {m}"
        for p in Path("corpus_ui/templates").glob("*.html")
        for m in re.findall(r'style="([^"]*)"', p.read_text(encoding="utf-8"))
        if "{{" not in m
    ]
    assert not bad, bad


def test_vercel_entrypoint_exposes_the_flask_app():
    import app as entry
    from corpus_ui import app as ui

    assert entry.app is ui.app


def test_favicon_is_served_and_linked():
    from corpus_ui import app as ui

    client = ui.app.test_client()
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200 and resp.mimetype == "image/x-icon" and resp.data[:4] == b"\x00\x00\x01\x00"
    assert client.get("/static/favicon.svg").status_code == 200 and client.get("/static/ui.css").status_code == 200


def test_site_can_be_installed_with_its_name_and_icons(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch)
    page = client.get("/").get_data(as_text=True)
    manifest = json.loads(client.get(re.search(r'rel="manifest" href="([^"]+)"', page)[1]).data)
    assert manifest["short_name"] == "QA SKILLS" and manifest["display"] == "standalone" and manifest["scope"] == "/"
    icons = {i["src"]: i["sizes"] for i in manifest["icons"]}
    icons[re.search(r'rel="apple-touch-icon" href="([^"]+)"', page)[1]] = "180x180"
    assert len(icons) == 4 and any(i.get("purpose") == "maskable" for i in manifest["icons"])
    for src, size in icons.items():
        png = client.get(src).data
        width, height = int.from_bytes(png[16:20]), int.from_bytes(png[20:24])
        assert png[1:4] == b"PNG" and f"{width}x{height}" == size
    worker = client.get("/sw.js")
    assert worker.mimetype == "text/javascript" and "s-maxage" not in worker.headers["Cache-Control"]


def test_public_site_needs_no_login_and_does_not_republish_vacancy_texts(conn, tmp_path, monkeypatch):
    import zipfile

    client = _client(conn, tmp_path, monkeypatch)
    period = "from=2000-01-01&to=2999-12-31&scope=all"

    def header(data):
        return next(csv.reader(io.StringIO(data.decode("utf-8-sig"))))

    local = client.get(f"/export/raw_items.csv?{period}").data
    assert "payload" in header(local) and b"word7" in local  # run locally: the owner gets the full texts

    monkeypatch.setenv("VERCEL", "1")
    for url in ("/", "/export", f"/export/raw_items.csv?{period}"):
        resp = client.get(url)
        resp.get_data()
        assert resp.status_code == 200 and "WWW-Authenticate" not in resp.headers, url
        assert resp.headers["X-Robots-Tag"] == "noindex"
    public = client.get(f"/export/raw_items.csv?{period}").data
    assert "payload" not in header(public) and b"word7" not in public
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/export/all.zip?{period}").data))
    raw = [n for n in z.namelist() if n.startswith("raw/")]
    assert len(raw) == len(export.DATASETS) and not [n for n in raw if b"word7 word8" in z.read(n)]
    skill_csv = client.get(f"/export/skills.csv?{period}").data
    assert "evidence" not in header(skill_csv) and b"word7 word8" not in skill_csv
    assert "без текстів" in client.get("/export").data.decode()


# ------------------------------------------------------------------ navigation, filters, errors
def test_presets_keep_page_filters_and_categories_are_named_in_ukrainian(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch, [row("dou", "lab", "gl", skills=sk("Jira", cat="issue_tracking"))])
    html = client.get("/skills?scope=all&cat=issue_tracking").data.decode()
    assert "Трекери задач" in html and ">issue_tracking</span>" not in html
    assert re.search(r'href="/skills\?scope=all&amp;from=[\d-]{10}&amp;cat=issue_tracking">7 днів', html)
    assert b"issue_tracking" in client.get("/table/skills.csv?scope=all").data  # exports keep the stable keys


def test_every_category_of_the_dictionary_has_a_label():
    from collector import skills
    from corpus_ui import app as ui

    assert skills.CATEGORIES <= ui.CATEGORY_LABELS.keys()


def test_errors_are_pages_of_the_site_and_never_leak_the_connection(monkeypatch):
    import psycopg

    from corpus_ui import app as ui

    client = ui.app.test_client()
    missing = client.get("/no-such-page")
    assert missing.status_code == 404 and "Сторінку не знайдено" in missing.data.decode()
    monkeypatch.setattr(ui, "_cache", {"at": 0, "value": None})
    monkeypatch.delenv("DATABASE_URL", raising=False)
    unset = client.get("/")
    assert unset.status_code == 503 and "DATABASE_URL" in unset.data.decode()

    def down():
        raise psycopg.OperationalError("could not connect to postgresql://user:sECRET@host/db")

    monkeypatch.setattr(ui, "connect", down)
    broken = client.get("/")
    assert broken.status_code == 503 and "Спробувати ще раз" in broken.data.decode() and b"sECRET" not in broken.data


def test_stale_data_is_called_out_on_the_dashboard(conn, tmp_path, monkeypatch):
    from corpus_ui import app as ui

    client = _client(conn, tmp_path, monkeypatch)
    old = datetime.now(UTC) - timedelta(hours=40)
    ui._cache["value"]["runs"] = [(1, "schedule", old, old, "ok", 4)]
    assert "Дані застаріли" in client.get("/?scope=all").data.decode()
    ui._cache["value"]["runs"] = [(2, "schedule", datetime.now(UTC), datetime.now(UTC), "ok", 4)]
    assert "Дані застаріли" not in client.get("/?scope=all").data.decode()


# ------------------------------------------------------------------ streaming exports
def _prepared(conn, tmp_path):
    from collector import skills

    stored(conn)
    skills.analyze(conn, small_dictionary(tmp_path, "word5"))
    facts = dedup.load_facts(conn)
    members, decisions, _ = dedup.build(facts, set(), set())
    dedup.save(conn, facts, members, decisions)
    loaded = data.load(conn)
    return loaded["rows"], {(r["source"], r["id"]) for r in loaded["rows"] if r["qa_like"]}


def test_streamed_rows_equal_loaded_rows_and_are_lazy(conn, tmp_path):
    import inspect

    rows, keys = _prepared(conn, tmp_path)
    for name in export.DATASETS:
        for qa in (None, keys):
            cols, loaded = export.dataset(conn, name, rows, None, None, [], qa)
            conn.commit()
            cols2, lazy = export.dataset(conn, name, rows, None, None, [], qa, stream=True)
            if name != "listings":
                assert inspect.isgenerator(lazy), name  # a server-side cursor, not a fetched list
            assert cols2 == cols and list(lazy) == loaded, (name, qa is None)
            conn.commit()
            assert export.count(conn, name, rows, None, None, [], qa) == len(loaded), (name, qa is None)
            conn.commit()


def test_csv_chunks_join_to_the_same_bytes_and_split_when_large():
    cols, rows = ["a", "b"], [(i, "=x" if i % 2 else 'text, with "quotes"') for i in range(50)]
    whole = export.to_csv(cols, rows)
    chunks = list(export.csv_chunks(cols, rows, size=100))
    assert len(chunks) > 3 and b"".join(chunks) == whole and whole.startswith(b"\xef\xbb\xbf")
    assert b"'=x" in whole  # formula guard still applies


def test_streamed_zip_is_valid_and_its_readme_counts_match(conn, tmp_path, monkeypatch):
    import zipfile

    client = _client(conn, tmp_path, monkeypatch)
    resp = client.get("/export/all.zip?from=2000-01-01&to=2999-12-31&scope=all")
    assert resp.status_code == 200 and resp.is_streamed and "Content-Length" not in resp.headers
    z = zipfile.ZipFile(io.BytesIO(resp.data))
    assert z.testzip() is None
    readme = z.read("README.txt").decode()
    for name in export.DATASETS:
        key = f"raw/{name}.csv"
        n = len(list(csv.reader(io.StringIO(z.read(key).decode("utf-8-sig"))))) - 1
        assert f"{key}: {n}" in readme, (key, n)


def test_streamed_csv_route_matches_the_loaded_dataset(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch)
    resp = client.get("/export/raw_items.csv?from=2000-01-01&to=2999-12-31&scope=all")
    assert resp.is_streamed and resp.mimetype == "text/csv" and resp.data.startswith(b"\xef\xbb\xbf")
    assert len(list(csv.reader(io.StringIO(resp.data.decode("utf-8-sig"))))) == 1 + 4
    page = client.get("/export?from=2000-01-01&to=2999-12-31&scope=all").data.decode()
    assert page.count(">4</td>") >= 3  # counts come from the cheap count query


def test_streamed_download_closes_its_connection_on_success_and_on_failure():
    from corpus_ui import app as ui

    class Conn:
        closed = 0

        def close(self):
            self.closed += 1

    ok = Conn()
    assert b"".join(ui._streamed(lambda: iter([b"a", b"b"]), ok)) == b"ab" and ok.closed == 1
    dropped = Conn()
    gen = ui._streamed(lambda: iter([b"a", b"b"]), dropped)
    next(gen)
    gen.close()  # the client hung up mid-download
    assert dropped.closed == 1
    unread = Conn()
    ui._streamed(lambda: iter([b"a"]), unread).close()  # closed before a single byte was read
    assert unread.closed == 1
    broken = Conn()

    def boom():
        raise RuntimeError("query failed")
        yield b""

    with pytest.raises(RuntimeError):
        ui._streamed(boom, broken)
    assert broken.closed == 1  # a failing query is an error, not a truncated file


def _segments():
    py, sql = {"Python": ("language", "requirements", "e")}, {"SQL": ("database", "requirements", "e")}
    rows = [row("dou", str(i), f"s{i}", company="Acme", levels=[3], skills=py) for i in range(10)]
    rows += [row("dou", str(i), f"j{i}", company="Zeta", levels=[1], skills=sql) for i in range(10, 22)]
    rows += [row("dou", "99", "nolevel", company="?", skills=py)]
    return rows


def test_compare_measures_a_segment_against_the_rest():
    rows = _segments()
    assert stats.segment_values(rows, "company") == [("Zeta", 12), ("Acme", 10)]
    d = stats.compare(rows, "level", "Senior")
    assert (d["n"], d["rest_n"]) == (10, 12)  # the listing without a level is in neither side
    assert d["more"][0] == {
        "skill": "Python",
        "category": "language",
        "n": 10,
        "here": 100.0,
        "rest": 0.0,
        "diff": 100.0,
        "sure": True,
    }
    assert d["less"][0]["skill"] == "SQL" and d["less"][0]["diff"] == -100.0
    assert stats.compare(rows, "company", "Acme")["rest_n"] == 13  # a company is compared with everyone else
    assert not stats.beyond_chance(3, 4, 1, 40) and not stats.beyond_chance(5, 10, 6, 10)


def test_compare_and_company_pages(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch, extra_rows=_segments())
    page = client.get("/compare").get_data(as_text=True)
    assert "Zeta (12)" not in page and "Junior (12)" in page and 'name="v"' in page
    assert "Python" in client.get("/compare?by=level&v=Senior").get_data(as_text=True)
    assert client.get("/compare?by=company&v=nobody").status_code == 200  # falls back to the biggest
    assert client.get("/compare?by=nonsense").status_code == 404
    assert "Що просить ця компанія" in client.get("/companies/Acme").get_data(as_text=True)
    assert client.get("/companies/Nobody").status_code == 404
    # the bar must not repeat by/v as hidden fields, or changing a select would be overruled by the old value
    assert 'type="hidden" name="by"' not in client.get("/compare?by=level&v=Senior").get_data(as_text=True)
    assert "by=level&v=Senior" in client.get("/compare?by=level&v=Senior").get_data(as_text=True).replace("&amp;", "&")


def test_dictionary_covers_every_column_of_every_csv(conn, tmp_path, monkeypatch):
    from corpus_ui import export, guide

    client = _client(conn, tmp_path, monkeypatch)
    rows = data.load(conn)["rows"]
    for name in export.DATASETS:
        columns, table = export.dataset(conn, name, rows, None, None, None)
        assert {len(line) for line in table} <= {len(columns)}, name
        assert list(columns) == export.COLUMN_NAMES[name], name
    for name, build in export.TABLES.items():
        columns, table = build(rows)
        assert {len(line) for line in table} <= {len(columns)}, name  # a header without its value shifts the file
        assert [c for c in columns if not guide.describe(c)] == [], name
    for columns in export.COLUMN_NAMES.values():
        assert all(guide.describe(c) for c in columns)
    page = client.get("/guide").get_data(as_text=True)
    assert "applications_window_days" in page and 'IMPORTDATA("http://localhost/table/skills.csv' in page
    with zipfile.ZipFile(io.BytesIO(client.get("/export/all.zip").data)) as z:
        assert "data_dictionary.csv" in z.namelist()


def test_sql_examples_from_the_guide_run_on_the_exported_files(conn, tmp_path, monkeypatch):
    from corpus_ui import app as ui
    from corpus_ui import guide

    client = _client(conn, tmp_path, monkeypatch)
    for r in ui._cache["value"]["rows"]:
        r["qa_like"] = True  # the fixture's texts name no testing skill, so none would be in the default scope
    base = sqlite3.connect(":memory:")
    for name in ("listings", "skills"):
        header, *rows = list(csv.reader(io.StringIO(client.get(f"/export/{name}.csv").data.decode("utf-8-sig"))))
        base.execute(f"create table {name} ({', '.join(header)})")
        base.executemany(f"insert into {name} values ({','.join('?' * len(header))})", rows)
    results = [base.execute(sql).fetchall() for _title, sql in guide.SQL_EXAMPLES]
    assert results[0] and results[3]


def test_the_site_only_needs_to_read(conn, tmp_path, monkeypatch):
    """Every page and download works under scripts/readonly_role.sql, and the app has no route that changes data."""
    import secrets

    from corpus_ui import app as ui

    assert all(rule.methods <= {"GET", "HEAD", "OPTIONS"} for rule in ui.app.url_map.iter_rules())
    client = _client(conn, tmp_path, monkeypatch)
    path = conn.execute("show search_path").fetchone()[0].split(",")[0].strip()
    role = f"ro_{secrets.token_hex(4)}"
    script = (Path(__file__).parents[2] / "scripts" / "readonly_role.sql").read_text()
    conn.execute(script.replace("qa_skills_ro", role).replace("schema public", f"schema {path}"))
    conn.commit()
    url = os.environ["TEST_DATABASE_URL"]
    reader = lambda: db.connect(
        url, options=f"-c search_path={path} -c role={role} -c default_transaction_read_only=on"
    )
    monkeypatch.setattr(ui, "connect", reader)
    monkeypatch.setattr(ui, "_cache", {"at": 0.0, "value": None})  # the first request must load through this role
    try:
        for page in (
            "/",
            "/skills",
            "/levels",
            "/companies",
            "/compare",
            "/ai",
            "/trends",
            "/quality",
            "/vacancies",
            "/guide",
            "/export?from=2026-01-01",
            "/export/all.zip",
            "/export/raw_items.csv",
            "/report.pdf",
        ):
            response = client.get(page)
            assert response.status_code == 200 and response.data, page
        with reader() as ro, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            ro.execute("delete from listings")
        writable = f"-c search_path={path} -c role={role}"  # even without the read-only default there is no right
        with db.connect(url, options=writable) as ro, pytest.raises(psycopg.errors.InsufficientPrivilege):
            ro.execute("delete from listings")
    finally:
        conn.rollback()
        conn.execute(f"drop owned by {role}")
        conn.execute(f"drop role {role}")
        conn.commit()


def test_every_analysis_page_says_how_to_read_it(conn, tmp_path, monkeypatch):
    from corpus_ui import guide

    client = _client(conn, tmp_path, monkeypatch)
    for name, items in guide.HELP.items():
        page = client.get(f"/{name}").get_data(as_text=True)
        assert page.count("Як це читати") == 1 and items[0][0] in page, name
    page = client.get("/compare?scope=all").get_data(as_text=True)
    assert page.count("Як це читати") == 1  # its own block, not two


def _skilled(*names):
    return {n: ("language", "requirements", "e") for n in names}


def test_remote_is_only_what_the_source_or_title_says():
    assert (
        data.is_remote("Тільки віддалено") and data.is_remote(None, "Київ, віддалено") and data.is_remote("QA (Remote)")
    )
    assert not data.is_remote("Тільки офіс", "Київ", "QA Engineer") and not data.is_remote(None, None)


def test_vacancies_filter_by_level_and_remote_and_show_what_they_ask(conn, tmp_path, monkeypatch):
    mine = [
        row("dou", "901", "a", title="Junior remote QA", levels=[1], remote=True, skills=_skilled("Python", "SQL")),
        row("dou", "902", "b", title="Junior office QA", levels=[1], place="Київ", skills=_skilled("Java")),
        row("dou", "903", "c", title="Senior remote QA", levels=[3], remote=True, skills=_skilled("Go")),
    ]
    client = _client(conn, tmp_path, monkeypatch, extra_rows=mine)
    page = client.get("/vacancies?level=Junior&remote=1").get_data(as_text=True)
    assert "Junior remote QA" in page and "Junior office QA" not in page and "Senior remote QA" not in page
    assert "Що тут просять найчастіше" in page and '/skills/SQL"' in page
    assert "Мій набір навичок" not in page
    assert "remote=1" in page.split('aria-label="Період активності"')[1].split("</div>")[0]  # presets keep the filters
    assert "/vacancies?scope=all&level=Junior" in client.get("/?scope=all").get_data(as_text=True).replace("&amp;", "&")


def test_platform_dummy_postings_are_recognised():
    assert data.DUMMY_TITLE.search("Junior for test3") and data.DUMMY_TITLE.search("Senior for test2")
    assert not data.DUMMY_TITLE.search("Engineer for testing") and not data.DUMMY_TITLE.search("QA for test automation")


def test_flat_vacancies_and_trend_for_bi():
    sk = _skilled("Python")
    later = NOW.replace(day=20)
    rows = [
        row("dou", "1", "g1", company="?", place=None, levels=[3], skills=sk),
        row("djinni", "2", "g1", company="Acme", place="Київ", remote=True, salary=(1000, 2000), last_seen=later),
        row("dou", "3", "g2", first_seen=later, last_seen=later, skills=_skilled("Java")),
    ]
    first, _second = stats.vacancies(rows)
    assert (first["company"], first["place"], first["remote"], first["listings"]) == ("Acme", "Київ", True, 2)
    assert first["salary"] == (1000, 2000) and first["sources"] == ["djinni", "dou"] and first["skills"] == ["Python"]
    assert stats.skill_trend(rows) == [
        ("2026-12-19", "Python", 1, 1, 100.0),
        ("2026-12-20", "Java", 1, 2, 50.0),
        ("2026-12-20", "Python", 1, 2, 50.0),
    ]


def test_excel_variant_and_source_filter_of_table_downloads(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch, extra_rows=[row("djinni", "950", "z", title="Only djinni")])
    plain = client.get("/table/vacancies.csv?scope=all").data.decode("utf-8-sig")
    assert plain.startswith("group_id,title,") and "Only djinni" in plain
    assert "Only djinni" not in client.get("/table/vacancies.csv?scope=all&source=dou").data.decode("utf-8-sig")
    excel = client.get("/table/quality.csv?scope=all&excel=1").data.decode("utf-8-sig")
    assert excel.startswith("source;listings;") and ";100,0;" in excel
    skills_csv = client.get("/export/skills.csv?scope=all&excel=1").data.decode("utf-8-sig")
    assert skills_csv.startswith("source;external_id;group_id;title;")
    assert "&excel=1" in client.get("/export?excel=1").get_data(as_text=True).replace("&amp;", "&")


def test_page_numbers_are_not_shadowed_by_the_menu(conn, tmp_path, monkeypatch):
    """base.html once named its menu `groups`, so pages printed the whole menu where the vacancy count belongs."""
    client = _client(conn, tmp_path, monkeypatch)
    for path in ("/vacancies?scope=all", "/skills/word5?scope=all", "/report?scope=all"):
        page = client.get(path).get_data(as_text=True)
        assert "&#39;Огляд&#39;" not in page and "('Огляд'" not in page, path
    assert "3 вакансій без дублів" in client.get("/vacancies?scope=all").get_data(as_text=True)


def test_every_file_the_stylesheet_points_to_exists():
    """A missing font file would only show as a silent fall back to the system font."""
    static = Path("public/static")
    urls = re.findall(r"url\(([^)#]+)\)", (static / "ui.css").read_text(encoding="utf-8"))
    assert len(urls) == 6 and all((static / u).read_bytes()[:4] == b"wOF2" for u in urls), urls


def test_age_counts_calendar_days_and_stays_unknown_without_a_publication_date():
    assert stats.age_days(datetime(2026, 12, 16, 23, 0), NOW) == 3
    assert stats.age_days(datetime(2026, 12, 19, 23, 0), NOW) == 0  # a date ahead of the clock is "today"
    assert stats.age_days(None, NOW) is None


def test_shares_show_their_denominator_and_mark_a_small_sample():
    from corpus_ui import app as ui

    bars = ui.app.jinja_env.get_template("_m.html").module.bars
    own = str(bars("a", [{"name": "SaaS", "n": 5, "of": 8, "pct": 62.5}]))
    assert "5 з 8 · мала вибірка" in own
    big = str(bars("b", [{"name": "x", "n": 20, "of": 40, "pct": 50.0}]))
    assert "20 з 40" in big and "мала вибірка" not in big
    shared = str(bars("c", [{"name": "x", "n": 3, "pct": 25.0}], 12, "вакансій"))
    assert "Частка з 12 вакансій · мала вибірка" in shared


def test_language_buckets_do_not_overlap_and_add_up_to_the_framework():
    base = ("Test automation", "Playwright")
    asked = [("TypeScript",), ("JavaScript",), ("Python",), ("Python", "TypeScript"), ("Java",), ()]
    rows = [row("dou", str(i), str(i), skills=sk(*base, *langs)) for i, langs in enumerate(asked)]
    (x,) = stats.stacks(rows)["language_split"]
    assert [x[k] for k in stats.LANGUAGE_BUCKETS] == [2, 1, 1, 1, 1] and x["total"] == 6


def test_applications_per_day_uses_the_window_for_older_vacancies():
    published = datetime(2026, 12, 15)
    assert stats.applications_per_day(60, 30, published, NOW) == 2.0  # a 30-day count: the date is a re-publication
    assert stats.republished(30, published, NOW)
    assert stats.applications_per_day(60, None, published, NOW) == 15.0  # all of them since it appeared, 4 days
    assert not stats.republished(None, published, NOW)
    assert stats.applications_per_day(60, None, None, NOW) is None


def test_group_values_keep_both_when_sources_disagree():
    rows = [row("djinni", "1", "g", english="B2"), row("dou", "2", "g", english="B1"), row("robota", "3", "g")]
    assert stats.group_values(rows)["g"]["english"] == {"B2": ["djinni"], "B1": ["dou"]}


def test_changes_tell_new_from_backfill_from_gone():
    as_of = datetime(2026, 12, 25, 12, 0)
    at = lambda day, hour=12: datetime(2026, 12, day, hour)
    rows = [
        row("dou", "backfill", "1", first_seen=at(19), last_seen=at(25)),
        row("dou", "fresh", "2", first_seen=at(25, 6), published=at(24), last_seen=at(25)),
        row("dou", "no-date", "3", first_seen=at(25, 6), last_seen=at(25)),
        row("dou", "old", "4", first_seen=at(25, 6), published=at(1), last_seen=at(25)),
        row("dou", "gone", "5", first_seen=at(19), last_seen=at(23, 20)),
        row("dou", "long-gone", "6", first_seen=at(19), last_seen=at(21)),
    ]
    d = stats.changes(rows, as_of)
    got = {k: sorted(r["id"] for r in d[k]) for k in ("new", "older", "gone")}
    assert got == {"new": ["fresh", "no-date"], "older": ["old"], "gone": ["gone"]}
    # a source added today brings no news; a repost is not new, and what it replaces is not gone
    more = [
        row("ats", "first-read", "8", first_seen=at(25, 6), last_seen=at(25)),
        row("dou", "repost", "5", first_seen=at(25, 6), published=at(25), last_seen=at(25)),
        row("dou", "twin", "4", first_seen=at(25, 6), last_seen=at(25)),
    ]
    got = {k: [r["id"] for r in v] for k, v in stats.changes(rows + more, as_of).items() if k != "since"}
    assert {k: sorted(v) for k, v in got.items()} == {
        "new": ["fresh", "no-date"],
        "older": ["old"],
        "again": ["repost"],
        "gone": [],
    }
    assert stats.changes(rows[:1], at(19, 13))["new"] == []  # the first collection itself
    # a source not read since then, failed or read once a day, has closed nothing
    unread = [row("ats", "a", "7", first_seen=at(19), last_seen=at(23, 20))]
    assert stats.changes(rows + unread, as_of)["gone"] == d["gone"]


def test_company_type_and_who_counts_as_an_employer():
    from collector.dedup import company_key

    product = {company_key("Ajax Systems")}
    for name, flag, expected in [
        ("Ajax Systems", False, "product"),
        ("GlobalLogic Ukraine", False, "service"),
        ("NDA Recruitment", False, "agency"),
        ("talanovyti (recruitment agency)", False, "agency"),
        ("jobseeker", True, "agency"),
        ("Hiring Miltech (NDA)", False, "hidden"),
        ("Анонимный работодатель", False, "hidden"),
        ("Рекрутинговий центр СИЛ БЕЗПІЛОТНИХ СИСТЕМ", False, "state"),
        ("427-а окрема бригада безпілотних систем", False, "state"),
        ("ЦМТР", False, "state"),
        ("Центральний об'єднаний районний ТЦК та СП", False, "state"),
        ("Об'єднані технології", False, None),  # not a military unit
        ("ЕПІЦЕНТР МАРКЕТПЛЕЙС", False, None),
        ("Digis (a Fiverr company)", False, "service"),
        ("Fonda", False, None),
        ("EVERSTAR | Робота в MilTech", False, "agency"),  # the Djinni product tag does not outrank this
        ("Eleven", False, "agency"),
        ("Eleven Labs", False, None),
        ("SKELAR", False, "product"),  # named in DOU's review, no Djinni tag needed
        ("?", True, None),
    ]:
        assert stats.company_type(name, flag, product) == expected, name
    rows = [
        row("dou", "1", "1", company="NDA Recruitment", company_type="agency"),
        row("dou", "2", "2", company="Ajax Systems", company_type="product"),
    ]
    assert [(c["company"], c["type"]) for c in stats.companies(rows)] == [("Ajax Systems", "product")]


@pytest.mark.parametrize(
    "text,english,years",
    [
        ("5+ years of experience. English: Upper-Intermediate or higher.", "B2", 5),
        ("Intermediate English (B1+) or higher", "B1", None),
        ("Upper-Intermediate (B2) to Advanced (C1) English. 2-3 years in QA", "B2", 2),
        ("Досвід тестування від 1,5 року. Англійська — середній рівень", "B1", 1.5),
        ("Впевнений advanced user ПК; знання англійської мови", None, None),
        ("English-speaking team. We have 8 years on the market, testing hardware.", None, None),
        ("A B2B product, 12 years of testing", None, None),
    ],
)
def test_english_and_experience_read_from_text(text, english, years):
    assert data.english_from_text(text) == english
    assert data.experience_from_text(text) == years


def test_deftech_is_a_mark_beside_the_type_and_only_from_a_source():
    from collector.dedup import company_key

    assert (
        stats.is_deftech("The Fourth Law")
        and stats.company_type("The Fourth Law", False, {company_key("The Fourth Law")}) == "product"
    )
    assert stats.is_deftech("EVERSTAR | Робота в MilTech") and stats.is_deftech("Acme", {company_key("Acme")})
    assert not stats.is_deftech("Acme") and not stats.is_deftech("?")
    (company,) = stats.companies([row("djinni", "1", "1", company="Acme", company_type="product", deftech=True)])
    assert (company["type"], company["deftech"]) == ("product", True)


def test_reviewed_companies_outrank_the_automatic_signals():
    from collector.dedup import company_key

    djinni_tag = {company_key("TrueGroup")}
    assert stats.company_type("TrueGroup", False, djinni_tag) == "service"  # reviewed, against Djinni's product tag
    assert stats.company_type("Dream2Team") == "agency"
    assert stats.company_type("ТзОВ Автофан Львів") == "inhouse"
    assert stats.company_type("LABVAY") is None  # not established: stays unknown
    assert stats.is_deftech("Infozahyst") and stats.is_deftech("Інфозахист, ТОВ, НВЦ")
    assert not stats.is_deftech("AirDodge")
    assert stats.is_deftech("AirDodge", {company_key("AirDodge")})  # "not found" in the review does not hide a badge
    with stats.REVIEWED_FILE.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            assert r["type"] in {"", *stats.COMPANY_TYPES} and r["deftech"] in {"", "yes", "no"}, r
            assert r["evidence"].startswith("https://"), r


def test_level_from_experience():
    assert [stats.level_from_experience(y) for y in (0.5, 2, 5, None)] == ["Junior", "Middle", "Senior", None]


def test_list_order_puts_listings_of_unknown_age_last():
    at = lambda day: datetime(2026, 12, day, 12)
    rows = [
        row("dou", "backfill-undated", "1", first_seen=at(19)),
        row("dou", "published-18", "2", first_seen=at(19), published=at(18)),
        row("dou", "seen-21", "3", first_seen=at(21)),
        row("ats", "added-later-undated", "5", first_seen=at(22)),
        row("dou", "published-20", "4", first_seen=at(21), published=at(20)),
    ]
    assert [r["id"] for r in stats.by_date(rows, stats.backfill_end(rows))] == [
        "seen-21",
        "published-20",
        "published-18",
        "added-later-undated",
        "backfill-undated",
    ]


def test_a_standing_posting_of_a_career_page_is_not_demand():
    old, now = datetime(2025, 12, 1, tzinfo=UTC), datetime(2026, 12, 26, tzinfo=UTC)
    assert stats.standing("ats", old, now) and not stats.standing("dou", old, now)
    assert not stats.standing("ats", None, now) and not stats.standing("ats", datetime(2026, 1, 1), now)


def test_djinni_fields_go_by_their_scale_and_add_up():
    asked = [("5 років досвіду", "Англійська - B2"), ("0.5 років досвіду", "Англійська - Немає"), (None, None)]
    asked += [("5 років досвіду", "Англійська - A1")]
    rows = [row("djinni", str(i), str(i), experience=x, english=e) for i, (x, e) in enumerate(asked)]
    m = stats.market(rows)
    assert [x["name"][:3] for x in m["experience"]] == ["0.5", "5 р", "не "]
    assert [x["name"][-2:] for x in m["english"]] == ["ає", "A1", "B2", "но"]
    assert sum(x["n"] for x in m["experience"]) == sum(x["n"] for x in m["english"]) == 4


def test_a_general_word_and_its_kind_are_not_a_pair():
    skills = {"AI tools": ("ai_usage", "r", "e"), "Claude": ("ai_usage", "r", "e"), "Python": ("language", "r", "e")}
    pairs = {p["pair"] for p in stats.stacks([row("dou", "1", "1", skills=skills)])["pairs"]}
    assert pairs == {"AI tools + Python", "Claude + Python"}


def test_a_bar_without_a_link_keeps_its_name_apart_from_the_count():
    from corpus_ui import app as ui

    bars = ui.app.jinja_env.get_template("_m.html").module.bars
    text = re.sub(r"<[^>]+>", "", str(bars("a", [{"name": "Senior", "n": 36, "of": 52, "pct": 69.2}])))
    assert "Senior36" not in text and "36 з 52" in text


def test_the_ai_share_is_one_number_everywhere_and_its_parts_add_up(conn, tmp_path, monkeypatch):
    client = _client(conn, tmp_path, monkeypatch)
    from corpus_ui import app as ui

    soft = [row("dou", f"s{i}", f"s{i}", levels=[0, 1], ai={"uses": "AI"} if i < 24 else {}) for i in range(40)]
    defence = [row("dou", f"d{i}", f"d{i}", deftech=True, ai={"uses": "AI"} if i < 1 else {}) for i in range(35)]
    rows = soft + defence
    a = stats.ai(rows)
    assert (a["uses"], a["total"]) == (a["software"]["n"] + a["other"]["n"], a["software"]["of"] + a["other"]["of"])
    assert (a["uses_pct"], a["software"]["pct"], a["other"]["pct"]) == (33.3, 60.0, 2.9)
    ui._cache["value"]["rows"] = rows
    ui._cache.pop("pages", None)
    for url in ("/?scope=all", "/ai?scope=all"):  # both pages say all three shares, the whole one first
        page = client.get(url).get_data(as_text=True)
        page = page[page.index("<main") :]
        assert page.index("33,3%") < page.index("60,0%"), url
        assert "25 із 75" in page and "24 із 40" in page or "24 + 1 = 25" in page, url
    csv = client.get("/table/ai.csv?scope=all").get_data(as_text=True)
    assert "at_work,all,25,75,33.3" in csv
    found = {f["key"]: f for f in stats.insights(rows, a=a)}
    assert (found["ai"]["value"], found["ai"]["basis"]) == ("33.3%", "25 із 75 вакансій вибірки")
    assert (found["entry"]["n"], found["entry"]["of"]) == (40, 40)  # two levels in one title are one vacancy
    assert all(f["basis"] and f["source"] for f in found.values())
