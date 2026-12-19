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
            "applications": None, "window": None, "salary_level": None}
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
                "/vacancy/dou/101", "/skills/word5?scope=all"]:
        resp = client.get(url)
        assert resp.status_code == 200, url
    assert b"Acme" in client.get("/vacancies?scope=all").data
    assert client.get("/vacancy/dou/nope").status_code == 404
    assert client.get("/skills/Nothing?scope=all").status_code == 404
