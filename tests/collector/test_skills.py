import json

import pytest
from psycopg.types.json import Jsonb

from collector import db
from collector.config import Query, Source
from collector.run import DbSink, collect
from collector.skills import CATEGORIES, analyze, choose_text, find_matches, load_dictionary
from tests.collector.helpers import FakeFetcher, make_feed

DICT = load_dictionary()


def names(text, **kw):
    return {m.skill.name for m in find_matches(text, DICT, **kw)}


@pytest.mark.parametrize(
    "text,expected",
    [
        ("We use Java and JavaScript with Selenium WebDriver", {"Java", "JavaScript", "Selenium"}),
        ("Go-to-market strategy; go to the website; Go live in May", set()),
        ("Experience with Go (Golang) services", {"Go"}),
        ("Git, GitHub and GitLab CI", {"Git", "GitHub", "GitLab CI"}),
        ("PostgreSQL, NoSQL and PL/SQL", {"PostgreSQL", "SQL", "NoSQL"}),
        ("мануальне тестування та автоматизація тестування API", {"Manual testing", "Test automation", "API testing"}),
        ("C++ and C# developers, .NET Core", {"C++", "C#", ".NET"}),
        ("Postman, k6, JMeter and REST Assured", {"Postman", "k6", "JMeter", "REST Assured"}),
        ("Azure DevOps pipelines", {"Azure DevOps"}),
        ("We use ChatGPT and GitHub Copilot", {"ChatGPT", "GitHub Copilot"}),
        ("Spring is coming, swift response, SWIFT codes", set()),
        ("Payments and SWIFT transfers", {"Payments / banking"}),
        ("RAG status is green; RAG pipelines for LLM evaluation", {"RAG", "LLM"}),
        ("Node.js and TypeScript, not Node", {"Node.js", "TypeScript"}),
        ("Знання теорії тестування та клієнт-серверної архітектури", {"Client-server architecture", "Testing theory"}),
        (
            "Участь у польових випробуваннях БПЛА, робота з осцилографом",
            {"Field testing", "Measurement equipment", "UAV"},
        ),
        (
            "HIPAA and GDPR, ISO 9001, TMS (TestRail)",
            {"Regulatory compliance", "Quality management systems", "Test management tools", "TestRail"},
        ),
        ("Quality control; Red Team operations", {"Quality control", "Offensive security"}),
        ("Google Play and the App Store; Excel or Google Sheets", {"App stores", "Spreadsheets"}),
        ("The Fourth Law of robotics is not a tool", set()),
    ],
)
def test_golden_sentences(text, expected):
    assert names(text) == expected


def test_every_skill_is_found_by_its_own_name():
    missing = []
    for skill in DICT.skills:
        if skill.name not in names(f"Experience with {skill.name} is required."):
            missing.append(skill.name)
    assert missing == []


def test_dictionary_rules():
    assert {s.category for s in DICT.skills} <= CATEGORIES
    assert len({s.name for s in DICT.skills}) == len(DICT.skills)


def test_mentions_are_counted_per_skill_and_overlaps_collapse():
    found = find_matches("Selenium WebDriver tests. More Selenium. WebDriver again.", DICT)
    assert [m.skill.name for m in found].count("Selenium") == 3


def test_sections_follow_the_nearest_heading():
    text = (
        "Responsibilities: write tests in Python. Requirements: Selenium and Jira. "
        "Nice to have: Playwright. We offer: TestRail licence"
    )
    got = {m.skill.name: m.section for m in find_matches(text, DICT)}
    assert got["Python"] == "responsibilities" and got["Selenium"] == "requirements" and got["Jira"] == "requirements"
    assert got["Playwright"] == "nice_to_have" and got["TestRail"] == "offer"
    assert find_matches("Python", DICT, "title")[0].section == "title"
    # inside a sentence it speaks of one thing and does not turn the rest of the requirements into a bonus
    text = "Requirements: Selenium, Postman is a plus, Playwright (preferred), Docker and SQL. Nice to have Kafka"
    got = {m.skill.name: m.section for m in find_matches(text, DICT)}
    assert got["Docker"] == got["SQL"] == got["Selenium"] == "requirements" and got["Postman"] == "nice_to_have"
    assert find_matches("Python", DICT)[0].section == "unknown"


def test_evidence_is_the_surrounding_text():
    (m,) = [
        m
        for m in find_matches("Strong knowledge of Cypress for web E2E automation.", DICT)
        if m.skill.name == "Cypress"
    ]
    assert "knowledge of Cypress for web" in m.evidence


def test_text_choice_prefers_longer_detail_and_flags_truncated_snippet():
    feed = "<item><description>&lt;p&gt;short feed text&lt;/p&gt;</description></item>"
    assert choose_text(feed, None) == ("short feed text", "feed")
    assert choose_text(feed, "<p>a much longer full description from the page</p>")[1] == "detail"
    snippet = json.dumps({"shortDescription": "cut off…"})
    assert choose_text(snippet, None) == ("cut off…", "snippet")


# ------------------------------------------------------------------ database
def small_dictionary(tmp_path, *skills):
    path = tmp_path / "skills.yaml"
    path.write_text("skills:\n" + "\n".join(f"- {{name: {n}, cat: language}}" for n in skills))
    return load_dictionary(path)


def collected(conn, desc):
    src = [Source("dou", "jobs.dou.ua", 5, "limited", "t")]
    q = Query("dou:all", "dou", "https://dou/root")
    db.sync_config(conn, src, [q])
    run_id = db.start_run(conn, "t")
    collect(FakeFetcher({q.url: (200, make_feed("dou", [1], desc=desc))}), [q], {"dou": 5}, DbSink(conn, run_id))
    return run_id


def test_analysis_is_stored_once_per_dictionary_version(conn, tmp_path):
    collected(conn, "<p>We need Python and Perl experience</p>")
    d1 = small_dictionary(tmp_path, "Python")
    assert analyze(conn, d1)["analyzed"] == 1
    conn.rollback()  # whatever was not committed would vanish here
    assert conn.execute("select count(*) from vacancy_text_analysis").fetchone()[0] == 1
    assert analyze(conn, d1)["analyzed"] == 0  # nothing pending the second time
    row = conn.execute(
        "select s.name, v.mentions, v.evidence, v.section from vacancy_skills v join skills s using (skill_id)"
    ).fetchone()
    assert row[0] == "Python" and row[1] == 1 and "Python and Perl" in row[2] and row[3] == "unknown"
    d2 = small_dictionary(tmp_path, "Python", "Perl")  # edited dictionary: new version, stored texts re-analysed
    assert d2.version != d1.version and analyze(conn, d2)["analyzed"] == 1
    assert conn.execute("select count(*) from vacancy_skills").fetchone()[0] == 3
    current = conn.execute("select count(*) from vacancy_skills_current").fetchone()[0]
    assert current == 2


def test_listing_without_skills_is_still_recorded_as_analysed(conn, tmp_path):
    collected(conn, "<p>Nothing technical here</p>")
    stats = analyze(conn, small_dictionary(tmp_path, "Python"))
    assert stats["analyzed"] == 1 and stats["with_skills"] == 0
    assert conn.execute("select skills_found, text_source from vacancy_text_analysis").fetchone() == (0, "feed")


def test_snippet_analysis_is_redone_when_the_full_description_arrives(conn, tmp_path):
    collected(conn, "<p>x</p>")
    conn.execute("update raw_items set payload = %s", (json.dumps({"title": "QA", "shortDescription": "cut off"}),))
    conn.commit()
    d = small_dictionary(tmp_path, "Python")
    assert analyze(conn, d)["analyzed"] == 1
    assert conn.execute("select text_source, skills_found from vacancy_text_analysis").fetchone() == ("snippet", 0)
    assert analyze(conn, d)["analyzed"] == 0  # still only the snippet: nothing new to do
    conn.execute(
        "insert into listing_details(source, external_id, for_content_hash, payload) "
        "select source, external_id, current_hash, %s from listings",
        (Jsonb({"description": "We use Python daily"}),),
    )
    conn.commit()
    assert analyze(conn, d)["analyzed"] == 1
    assert conn.execute("select text_source, skills_found from vacancy_text_analysis").fetchone() == ("detail", 1)
    assert conn.execute("select count(*) from vacancy_skills").fetchone()[0] == 1
    assert analyze(conn, d)["analyzed"] == 0


def test_removed_skill_is_deactivated_not_deleted(conn, tmp_path):
    collected(conn, "<p>Python</p>")
    analyze(conn, small_dictionary(tmp_path, "Python", "Perl"))
    analyze(conn, small_dictionary(tmp_path, "Python"))
    assert dict(conn.execute("select name, active from skills").fetchall()) == {"Python": True, "Perl": False}
