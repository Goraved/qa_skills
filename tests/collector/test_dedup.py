import random

from collector import db, dedup
from collector.config import Query, Source
from collector.dedup import Facts, build, cluster, company_key, evaluate, jaccard, shingle_set, title_facts
from collector.run import DbSink, collect
from tests.collector.helpers import FakeFetcher

LONG = " ".join(f"word{i}" for i in range(80))  # a long text: 77 four-word shingles
OTHER = " ".join(f"other{i}" for i in range(80))


def fact(ext, title, company="acme", text=LONG, source="dou"):
    levels, roles, tokens = title_facts(title)
    return Facts(source, ext, title, company_key(company), levels, roles, tokens, shingle_set(text, 4))


def test_company_key_ignores_case_legal_suffix_and_spacing():
    assert company_key("EveryMatrix LTD") == company_key("everymatrix") == "everymatrix"
    assert company_key("Ajax Systems") == company_key("ajaxsystems")
    assert company_key("CoreWillSoft GmbH") == "corewillsoft"
    assert company_key(None) is None and company_key("  ") is None


def test_title_facts_cut_dou_company_suffix_and_read_level_and_role():
    levels, roles, tokens = title_facts("Senior Manual QA Engineer в Ajax Systems, Київ", "Ajax Systems")
    assert levels == {3} and roles == {"manual"} and tokens == {"senior", "manual", "qa"}
    assert title_facts("Junior/Middle QA Automation")[0] == {1, 2}


def test_same_posting_on_two_sites_merges():
    a, b = fact("1", "Senior QA Engineer"), fact("2", "Senior QA Engineer в Acme, Київ", source="djinni")
    link, decision, reason, _ = evaluate(a, b, set())
    assert (link, decision, reason) == ("cross_source_duplicate", "merged", "same_company")


def test_level_role_and_company_vetoes():
    assert evaluate(fact("1", "Junior QA"), fact("2", "Senior QA"), set())[1:3] == ("vetoed", "level")
    assert evaluate(fact("1", "Manual QA"), fact("2", "QA Automation"), set())[1:3] == ("vetoed", "role")
    assert evaluate(fact("1", "QA Engineer"), fact("2", "QA Engineer", company="Other Co"), set())[1:3] == (
        "vetoed",
        "company",
    )


def test_similar_title_alone_is_not_enough_and_short_text_proves_nothing():
    # same company, different roles, identical short boilerplate: must not merge (the DOU RSS case)
    boiler = "We are a recruiting agency for defence companies"
    res = evaluate(fact("1", "QA Drone technician", text=boiler), fact("2", "Field Test Engineer", text=boiler), set())
    assert res is None
    # long identical text but only half the title in common: merges; long but different text: only a candidate
    assert evaluate(fact("1", "QA Engineer"), fact("2", "QA Engineer (Python)"), set())[1] == "merged"
    assert (
        evaluate(fact("1", "QA Engineer Mobile iOS"), fact("2", "QA Engineer Mobile Android", text=OTHER), set())[1]
        == "candidate"
    )
    # one title carries a level, the other does not: identical text is not enough
    assert evaluate(fact("1", "QA Engineer"), fact("2", "Senior QA Engineer"), set())[1] == "candidate"


def test_unknown_company_needs_long_near_identical_text():
    a, b = fact("1", "QA Engineer"), fact("2", "QA Engineer", company=None)
    assert evaluate(a, b, set())[1:3] == ("merged", "unknown_company_text")
    assert evaluate(fact("1", "QA Engineer"), fact("2", "QA Engineer", company=None, text=OTHER), set()) is None


def test_cluster_has_no_chains():
    a, b, c = fact("a", "Junior QA"), fact("b", "QA Engineer"), fact("c", "Senior QA")
    edges = [(a.key, b.key, {"title": 0.9, "text": 0.9}), (b.key, c.key, {"title": 0.9, "text": 0.8})]
    members, blocked = cluster([a, b, c], edges, set(), set())
    groups = sorted(sorted(k[1] for k in m) for m in members.values())
    assert groups == [["a", "b"], ["c"]] and blocked[0][2] == "level"


def test_result_does_not_depend_on_input_order():
    facts = [
        fact(str(i), t) for i, t in enumerate(["QA Engineer", "QA Engineer", "Senior QA", "Junior QA", "QA Engineer"])
    ]
    seen = set()
    for seed in range(6):
        shuffled = facts[:]
        random.Random(seed).shuffle(shuffled)
        members, _d, _b = build(shuffled, set(), set())
        seen.add(frozenset(frozenset(m) for m in members.values()))
    assert len(seen) == 1


def test_manual_verdicts_override_the_algorithm():
    a, b = fact("1", "QA Engineer"), fact("2", "QA Engineer")
    pair = frozenset((a.key, b.key))
    assert len(build([a, b], set(), set())[0]) == 1
    assert len(build([a, b], {pair}, set())[0]) == 2  # different: absolute veto
    x, y = fact("3", "Junior QA"), fact("4", "Senior QA")
    assert len(build([x, y], set(), set())[0]) == 2
    assert len(build([x, y], set(), {frozenset((x.key, y.key))})[0]) == 1  # same: forced


def test_jaccard_edges():
    assert jaccard(frozenset(), frozenset({"a"})) == 0.0 and jaccard(frozenset({"a"}), frozenset({"a"})) == 1.0


# ------------------------------------------------------------------ database
def feed(items):
    body = "".join(
        f"<item><title>{t}</title><link>https://jobs.dou.ua/companies/{slug}/vacancies/{i}/</link>"
        f"<description><![CDATA[{LONG}]]></description><pubDate>Fri, 18 Dec 2026 15:48:15 +0200</pubDate>"
        f"<guid>g{i}</guid></item>"
        for i, slug, t in items
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{body}</channel></rss>'


def stored(conn):
    src = [Source("dou", "jobs.dou.ua", 25, "limited", "t")]
    q = Query("dou:all", "dou", "https://dou/root")
    db.sync_config(conn, src, [q])
    run_id = db.start_run(conn, "t")
    xml = feed(
        [
            ("101", "acme", "QA Engineer в Acme, Київ"),
            ("102", "acme", "QA Engineer в Acme, Львів"),
            ("103", "acme", "Senior QA Engineer в Acme"),
            ("104", "zeta", "QA Engineer в Zeta"),
        ]
    )
    collect(FakeFetcher({q.url: (200, xml)}), [q], {"dou": 25}, DbSink(conn, run_id))


def test_run_is_a_full_append_only_partition_with_evidence(conn):
    stored(conn)
    facts = dedup.load_facts(conn)
    members, decisions, _ = build(facts, set(), set())
    first = dedup.save(conn, facts, members, decisions)
    assert dedup.save(conn, facts, members, decisions) == first  # an identical result takes no space
    second = dedup.save(conn, facts, members, decisions[:-1])
    assert second > first
    dedup.save(conn, facts, members, decisions[:-1])
    conn.rollback()  # whatever was not committed would vanish here
    assert conn.execute("select count(*) from vacancy_match_groups").fetchone()[0] == 8
    assert conn.execute("select count(*) from vacancy_match_runs").fetchone()[0] == 2
    for run in (first, second):  # every listing is in exactly one group, in every run
        assert conn.execute(
            "select count(*), count(distinct group_id) from vacancy_match_groups where match_run_id = %s", (run,)
        ).fetchone() == (4, 3)
    sizes = conn.execute("select listings from canonical_posting_groups_current order by 1 desc").fetchall()
    assert sizes == [(2,), (1,), (1,)]
    row = conn.execute(
        "select link_type, decision, reason, scores->>'title' from vacancy_match_decisions "
        "where match_run_id = %s and decision = 'merged'",
        (first,),
    ).fetchone()
    assert row == ("same_source_repost", "merged", "same_company", "1.0")
    assert (
        conn.execute(
            "select count(*) from vacancy_match_decisions where match_run_id = %s and decision = 'candidate'", (first,)
        ).fetchone()[0]
        == 2
    )  # "Senior QA Engineer" vs each plain "QA Engineer"


def test_overrides_table_feeds_the_algorithm(conn):
    stored(conn)
    conn.execute("insert into vacancy_match_overrides values ('dou','101','dou','102','different','two cities')")
    conn.commit()
    different, same = dedup.load_overrides(conn)
    members, _d, _b = build(dedup.load_facts(conn), different, same)
    assert len(members) == 4


def test_hand_checked_spellings_of_one_employer_share_a_key():
    assert dedup.company_key("Digis (a Fiverr company)") == dedup.company_key("Digis")
    assert dedup.company_key("Інфозахист, ТОВ, НВЦ") == dedup.company_key("Infozahyst")
    assert dedup.company_key("StellarsTech") != dedup.company_key("StellarTech")  # two different companies
