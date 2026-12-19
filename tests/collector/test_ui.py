import os
import time
from datetime import datetime

import pytest

from collector import dedup
from corpus_ui import data, stats
from tests.collector.test_dedup import stored
from tests.collector.test_skills import small_dictionary

NOW = datetime(2026, 12, 19, 12, 0)


def row(source, ext, group, **kw):
    base = {"source": source, "id": ext, "title": "QA Engineer", "url": "u", "company": "Acme", "group": group, "levels": [],
            "roles": [], "skills": {}, "analysed": True, "first_seen": NOW, "last_seen": NOW, "qa_like": True,
            "salary": None, "work_format": None, "domain": None, "experience": None, "english": None, "views": None,
            "applications": None, "window": None, "salary_level": None, "sections": {}, "published": None, "text_source": None,
            "source_date_raw": None}
    return {**base, **kw}


@pytest.mark.parametrize("text,expected", [
    ("Junior QA в Mornhouse, $800–1100, Київ", (800, 1100)), ("QA $2 500", (2500, 2500)), ("QA $1,000 - $1,500", (1000, 1500)),
    ("QA 1000 грн", None), ("QA $5", None), (None, None), ("$800–400", None)])
def test_usd_range(text, expected):
    assert data.usd_range(text) == expected


def test_skill_table_counts_groups_not_listings():
    sk = {"Python": ("language", "requirements", "e")}
    rows = [row("dou", "1", "g1", skills=sk), row("djinni", "2", "g1", skills=sk), row("dou", "3", "g2")]
    t = stats.skill_table(rows)
    assert t["total"] == 2
    assert t["rows"] == [{"skill": "Python", "category": "language", "groups": 1, "pct": 50.0, "by_source": {"dou": 1, "djinni": 1}}]
    assert stats.skill_table(rows, "process")["rows"] == []


def test_overview_reports_cross_source_share():
    rows = [row("dou", "1", "g1"), row("djinni", "2", "g1"), row("dou", "3", "g2")]
    o = stats.overview(rows)
    dou = next(s for s in o["per_source"] if s["source"] == "dou")
    assert (o["groups"], o["cross_groups"], dou["shared"], dou["shared_pct"]) == (2, 1, 1, 50.0)


def test_market_levels_and_salary_use_stated_values_only():
    rows = [row("dou", "1", "g1", levels=[1], salary=(800, 1200)), row("dou", "2", "g2", levels=[1], salary=(1000, 1400)),
            row("dou", "3", "g3"), row("djinni", "4", "g4", levels=[3], work_format="Тільки віддалено", views=50, applications=3)]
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
    rows = [row("dou", "1", "g1", levels=[1], skills=sk("Python")), row("dou", "2", "g2", levels=[3], skills=sk("Python")),
            row("dou", "3", "g3", levels=[3]), row("dou", "4", "g4", skills=sk("Python"))]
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
    rows = [row("dou", "1", "g1", skills=auto | sk("Docker", cat="infra")), row("dou", "2", "g2", skills=auto),
            row("dou", "3", "g3", skills=sk("Playwright", "Python")), row("dou", "4", "g4", skills=sk("Test automation", "Selenium", "Python"))]
    s = stats.stacks(rows)
    assert (s["automation_groups"], s["total"]) == (3, 4)
    pw = next(m for m in s["matrix"] if m["framework"] == "Playwright")
    assert pw["total"] == 2 and pw["cells"][stats.LANGUAGES.index("TypeScript")] == 2 and pw["cells"][stats.LANGUAGES.index("Python")] == 0
    assert s["support"] == [{"name": "Docker", "n": 1, "pct": pytest.approx(33.3, abs=0.1)}]
    assert s["pairs"][0]["n"] >= 2


def test_ai_share_by_level_and_source_and_requirement_examples():
    rows = [row("dou", "1", "g1", levels=[3], skills=sk("Claude", cat="ai_usage")),
            row("dou", "2", "g2", levels=[3], skills=sk("Claude", cat="ai_usage", section="nice_to_have")),
            row("djinni", "3", "g3", levels=[1], skills=sk("Python")), row("djinni", "4", "g4", levels=[1])]
    a = stats.ai(rows)
    assert (a["total"], a["uses"], a["uses_pct"]) == (4, 2, 50.0)
    assert {x["level"]: x["pct"] for x in a["levels"]}["Senior"] == 100.0 and {x["level"]: x["pct"] for x in a["levels"]}["Junior"] == 0.0
    assert {x["source"]: x["pct"] for x in a["by_source"]} == {"dou": 100.0, "djinni": 0.0}
    assert [e["id"] for e in a["examples"]] == ["1"]          # only the "requirements" section counts as an example
    assert a["tools"][0]["name"] == "Claude"


def test_companies_skip_unknown_and_count_groups_not_listings():
    rows = [row("dou", "1", "g1", company="Acme", skills=sk("Python")), row("djinni", "2", "g1", company="Acme", views=100),
            row("dou", "3", "g2", company="Acme"), row("dou", "4", "g3", company="?"), row("dou", "5", "g4", company="Beta")]
    c = stats.companies(rows)
    assert [(x["company"], x["groups"], x["listings"]) for x in c] == [("Acme", 2, 3), ("Beta", 1, 1)]
    assert c[0]["views"] == 100 and c[0]["top"] == ["Python"] and c[0]["sources"] == ["djinni", "dou"]


def test_co_skills_lift_is_relative_to_the_whole_sample():
    rows = [row("dou", "1", "g1", skills=sk("A", "B")), row("dou", "2", "g2", skills=sk("A", "B")), row("dou", "3", "g3", skills=sk("B")),
            row("dou", "4", "g4", skills=sk("C"))]
    co, n = stats.co_skills(rows, "A")
    assert n == 2 and co == [{"skill": "B", "n": 2, "pct": 100.0, "lift": pytest.approx(1.3, abs=0.05)}]


def test_competition_never_mixes_30_day_and_all_time_application_counts():
    rows = [row("djinni", "1", "g1", views=200, applications=20, window=30, levels=[3]),
            row("djinni", "2", "g2", views=100, applications=2, window=30, levels=[3]),
            row("djinni", "3", "g3", views=100, applications=8, window=30, levels=[3]),
            row("djinni", "4", "g4", views=400, applications=40, window=30, levels=[3]),
            row("djinni", "5", "g5", views=1000, applications=500, window=None), row("dou", "6", "g6", views=9, applications=9)]
    c = stats.competition(rows)
    assert c["all"]["n"] == 5 and c["window"]["n"] == 4 and c["alltime"]["n"] == 1
    assert c["window"]["applications"] == 14                      # median of 20, 2, 8, 40 is (8+20)/2
    assert c["by_level"][0]["name"] == "Senior" and c["by_level"][0]["n"] == 4
    assert c["top"][0]["id"] == "4" and c["quiet"][0]["id"] == "2"


def test_quality_reports_fill_rates_and_coverage():
    rows = [row("dou", "1", "g1", company="?", skills=sk("A"), text_source="feed"), row("dou", "2", "g2", levels=[1], salary=(1, 2)),
            row("robota", "3", "g3", text_source="snippet", skills=sk("A", "B"))]
    q = stats.quality(rows, [("dou", "complete", 3), ("dou", "saturated", 1)])
    dou = next(s for s in q["per_source"] if s["source"] == "dou")
    assert (dou["n"], dou["company"], dou["level"], dou["salary"], dou["skills"], dou["avg_skills"]) == (2, 50.0, 50.0, 50.0, 50.0, 0.5)
    assert q["coverage"] == {"dou": {"complete": 3, "saturated": 1}} and [r["id"] for r in q["empty_skills"]] == ["2"]


# ------------------------------------------------------------------ pages on a real (test) database
def test_every_page_renders_on_the_loaded_corpus(conn, tmp_path, monkeypatch):
    from corpus_ui import app as ui

    stored(conn)
    from collector import skills
    skills.analyze(conn, small_dictionary(tmp_path, "word5"))   # present in the stored test text
    facts = dedup.load_facts(conn)
    members, decisions, _ = dedup.build(facts, set(), set())
    dedup.save(conn, facts, members, decisions)
    loaded = data.load(conn)
    assert len(loaded["rows"]) == 4 and all(r["analysed"] for r in loaded["rows"])
    monkeypatch.setattr(ui, "_cache", {"at": time.time(), "value": loaded})
    client = ui.app.test_client()
    for url in ["/", "/?scope=all", "/skills", "/skills?cat=language", "/market", "/vacancies", "/vacancies?q=zeta&source=dou",
                "/vacancy/dou/101", "/skills/word5?scope=all", "/levels", "/stacks", "/ai", "/companies", "/competition",
                "/quality", "/export", "/levels?scope=all"]:
        resp = client.get(url)
        assert resp.status_code == 200, url
    assert b"Acme" in client.get("/vacancies?scope=all").data
    assert client.get("/vacancy/dou/nope").status_code == 404
    assert client.get("/skills/Nothing?scope=all").status_code == 404


# ------------------------------------------------------------------ CSV export
import csv
import io

from corpus_ui import export


@pytest.mark.parametrize("value,expected", [
    (None, ""), (True, "true"), ("=SUM(A1)", "'=SUM(A1)"), ("-5 грн", "'-5 грн"), ("@x", "'@x"), ("+380", "'+380"),
    ("QA", "QA"), (5, 5), (-5, -5), (["a", "b"], "a; b"), ({"k": "в"}, '{"k": "в"}'), (NOW, "2026-12-19T12:00:00")])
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
    assert len(get("listings", "from=2000-01-01&to=2000-01-02&scope=all")) == 1     # nothing active that long ago
    assert len(get("listings", everything + "&source=djinni")) == 1                  # a real source with no rows
    header, first = get("listings", everything)[:2]
    assert header[:3] == ["source", "external_id", "url"] and first[0] == "dou"
    skill_rows = get("skills", everything)
    assert skill_rows[0][5:8] == ["skill", "category", "section"] and len(skill_rows) == 1 + 4 and skill_rows[1][5] == "word5"
    raw = get("raw_items", everything)
    assert len(raw) == 5 and raw[1][-1].startswith("<item>")
    assert len(get("observations", everything)) == 1 and len(get("groups", everything)) == 5 and len(get("query_runs", everything)) == 2
    resp = client.get("/export/listings.csv?" + everything)
    assert resp.headers["Content-Disposition"] == 'attachment; filename="qa_skills_listings_2000-01-01_2999-12-31.csv"'
    assert resp.mimetype == "text/csv"
    assert client.get("/export/listings.csv?from=nope").status_code == 400
    assert client.get("/export/passwords.csv").status_code == 404
    page = client.get("/export?" + everything)
    assert page.status_code == 200 and "Оголошення".encode() in page.data
