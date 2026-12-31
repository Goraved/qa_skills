"""Deduplication of vacancies across and within sources (no LLM, deterministic).

`python -m collector.dedup`            build a new match run: a full partition of the listings into groups
`python -m collector.dedup --show 15`  also print the largest and the cross-source groups for manual review

Rules: pairs are scored by company, title and text similarity; a pair that disagrees on a known company, level or role
is VETOED. Groups grow by merging two clusters only when no member of one is vetoed against any member of the other, so
chains such as A~B, B~C but A!=C cannot form. Everything is rebuilt from scratch on each run; humans correct it through
vacancy_match_overrides.
"""

import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations

from psycopg.types.json import Jsonb

from collector import db
from collector.feeds import normalize_text
from collector.skills import choose_text

VERSION = "dedup_v3"
PARAMS = {
    "title_same": 0.8,  # same company and a near-identical title ...
    "title_same_text": 0.3,  # ... plus at least some shared text (when both texts are long enough)
    "title_similar": 0.5,  # same company, only a similar title: needs near-identical text
    "text_identical": 0.9,
    "unknown_company_text": 0.85,  # a side without a company name needs near-identical text and a similar title
    "min_shingles": 40,  # shorter texts (DOU RSS gives ~230 chars of company boilerplate) prove nothing
    "shingle_words": 4,
}

_LEGAL = re.compile(r"\b(?:ltd|llc|inc|corp|gmbh|ooo|тов|пп|фоп|group|ukraine|україна)\b\.?", re.IGNORECASE)
# the same employer written differently by the sources, checked by hand
_ALIASES = {
    "Digis (a Fiverr company)": "Digis",
    "Інфозахист, ТОВ, НВЦ": "Infozahyst",
    "NVIDIA Corporation": "NVIDIA",
    "STARK (STARK Defence)": "STARK Defence",
    "Eleks": "ELEKS",
    "Ubiquiti Inc.": "Ubiquiti",
    "thefourthlaw-ai": "The Fourth Law",
}
_LEVELS = [
    (0, r"trainee|intern|стаж|інтерн"),
    (1, r"junior|джуніор|\bjr\b"),
    (2, r"middle|\bmid\b|мідл"),
    (3, r"senior|сеньйор|\bsr\b"),
    (4, r"\blead\b|head of|principal|\bstaff\b|\bлід\b|керівник"),
]
_ROLES = {
    "manual": r"manual|мануал|ручн",
    "automation": r"automat|\baqa\b|sdet|автоматиз|автотест|\bqaa\b",
    "performance": r"performance|load test|навантаж",
    "security": r"security|pentest|penetration|безпек",
    "hardware": r"hardware|embedded|firmware|апаратн|ембедд|прошивк",
    "devops": r"devops|\bsre\b",
}
_TITLE_NOISE = {
    "remote",
    "віддалено",
    "ukraine",
    "україна",
    "kyiv",
    "київ",
    "lviv",
    "львів",
    "poland",
    "польща",
    "full",
    "time",
    "hybrid",
    "гібрид",
    "relocation",
    "engineer",
    "інженер",
    "specialist",
    "спеціаліст",
    "and",
    "or",
    "та",
    "i",
    "in",
    "в",
    "для",
    "for",
    "the",
    "a",
    "with",
    "з",
    "на",
    "до",
    "фахівець",
    "team",
}


@dataclass(eq=False)  # identity hash: Facts objects are used in sets of pairs
class Facts:
    source: str
    external_id: str
    title: str
    company: str | None  # normalized key; None = unknown
    levels: frozenset
    roles: frozenset
    title_tokens: frozenset
    shingles: frozenset
    first_seen: object = None
    company_name: str | None = None  # as shown by the source, for reports
    key: tuple = field(init=False)

    def __post_init__(self):
        self.key = (self.source, self.external_id)


def canonical_name(name: str | None) -> str | None:
    return _ALIASES.get(name, name)


def company_key(name: str | None) -> str | None:
    if not name:
        return None
    key = re.sub(r"[^\w]|_", "", _LEGAL.sub(" ", canonical_name(name).lower()))
    return key or None


def title_facts(title: str, company_name: str | None = None):
    t = normalize_text(title).lower()
    if company_name:  # DOU titles end with "в <Company>, <format>"
        t = re.split(r"\s+в\s+" + re.escape(company_name.lower()), t)[0]
    levels = frozenset(lv for lv, rx in _LEVELS if re.search(rx, t))
    roles = frozenset(r for r, rx in _ROLES.items() if re.search(rx, t))
    tokens = frozenset(w for w in re.findall(r"[\w+#]+", t) if w not in _TITLE_NOISE and len(w) > 1)
    return levels, roles, tokens


def shingle_set(text: str, n: int) -> frozenset:
    words = re.findall(r"\w+", text.lower())
    return frozenset(" ".join(words[i : i + n]) for i in range(max(0, len(words) - n + 1)))


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def veto_reason(a: Facts, b: Facts, different: set) -> str | None:
    if frozenset((a.key, b.key)) in different:
        return "manual_different"
    if a.company and b.company and a.company != b.company:
        return "company"
    if a.levels and b.levels and not a.levels & b.levels:
        return "level"
    if a.roles and b.roles and not a.roles & b.roles:
        return "role"
    return None


def evaluate(a: Facts, b: Facts, different: set):
    """-> (link_type, decision, reason, scores) for a pair worth recording, else None."""
    veto = veto_reason(a, b, different)
    title_sim, text_sim = jaccard(a.title_tokens, b.title_tokens), jaccard(a.shingles, b.shingles)
    scores = {"title": round(title_sim, 3), "text": round(text_sim, 3)}
    same_company = bool(a.company and b.company and a.company == b.company)
    link = "same_source_repost" if a.source == b.source else "cross_source_duplicate"
    p = PARAMS
    if veto:
        if same_company or text_sim >= 0.5:
            return link, "vetoed", veto, scores
        return None
    enough_text = min(len(a.shingles), len(b.shingles)) >= p["min_shingles"]
    if same_company and (
        (title_sim >= p["title_same"] and (text_sim >= p["title_same_text"] or not enough_text))
        or (
            title_sim >= p["title_similar"]
            and enough_text
            and text_sim >= p["text_identical"]
            and bool(a.levels) == bool(b.levels)
        )
    ):  # "QA" vs "Senior QA" with one text: not proven
        return link, "merged", "same_company", scores
    if (
        (not a.company or not b.company)
        and enough_text
        and text_sim >= p["unknown_company_text"]
        and title_sim >= p["title_similar"]
    ):
        return link, "merged", "unknown_company_text", scores
    if same_company and title_sim >= p["title_similar"]:
        return "same_company_similar_role", "candidate", "same_company_similar_title", scores
    return None


def cluster(facts: list[Facts], edges: list, different: set, same: set):
    """Greedy merge in score order; a merge needs every cross pair to be free of vetoes. Deterministic."""
    by_key = {f.key: f for f in facts}
    members = {f.key: [f.key] for f in facts}
    owner = {f.key: f.key for f in facts}
    blocked = []
    ordered = sorted(edges, key=lambda e: (frozenset(e[:2]) not in same, -(e[2]["text"] + e[2]["title"]), e[0], e[1]))
    for ka, kb, _scores in ordered:
        ra, rb = owner[ka], owner[kb]
        if ra == rb:
            continue
        clash = next(
            (
                veto_reason(by_key[x], by_key[y], different)
                for x in members[ra]
                for y in members[rb]
                if veto_reason(by_key[x], by_key[y], different)
            ),
            None,
        )
        if clash and frozenset((ka, kb)) not in same:
            blocked.append((ka, kb, clash))
            continue
        keep, drop = sorted((ra, rb))
        members[keep] += members.pop(drop)
        for k in members[keep]:
            owner[k] = keep
    return members, blocked


# ---------------------------------------------------------------- database
def load_facts(conn, texts=True) -> list[Facts]:
    """`texts=False` skips the text shingles: only deduplication needs them, and they are most of the cost."""
    with conn.cursor() as cur:
        cur.execute(
            "select l.source, l.external_id, l.title, l.company_slug, l.first_seen_at, r.payload, "
            "d.payload, o.payload->>'company' "
            "from listings l join raw_items r on r.source = l.source and r.external_id = l.external_id "
            "and r.content_hash = l.current_hash "
            "left join listing_details d on d.source = l.source and d.external_id = l.external_id "
            "and d.for_content_hash = l.current_hash "
            "left join lateral (select payload from vacancy_metric_observations o where o.source = l.source "
            "and o.external_id = l.external_id and o.payload ? 'company' order by observed_at desc limit 1) o on true "
            "order by l.source, l.external_id"
        )
        rows = cur.fetchall()
    out = []
    for source, ext, title, slug, first_seen, payload, detail, obs_company in rows:
        name = _company_name(source, slug, payload, detail, obs_company)
        text = choose_text(payload, detail.get("description") if detail else None)[0] if texts else ""
        levels, roles, tokens = title_facts(title or "", name)
        out.append(
            Facts(
                source,
                ext,
                title or "",
                company_key(name),
                levels,
                roles,
                tokens,
                shingle_set(text, PARAMS["shingle_words"]),
                first_seen,
                name,
            )
        )
    return out


def _company_name(source, slug, payload, detail, obs_company):
    """Best company name we have: list card / robota payload / JSON-LD organization / DOU slug."""
    if payload.lstrip().startswith("{"):
        doc = json.loads(payload)
        name = doc.get("company") or doc.get("companyName")
        if name:
            return name
    if obs_company:
        return obs_company
    org = (detail or {}).get("hiringOrganization")
    if isinstance(org, dict) and org.get("name"):
        return org["name"]
    return slug if source == "dou" else None


def load_overrides(conn):
    different, same = set(), set()
    for a_s, a_i, b_s, b_i, verdict in conn.execute(
        "select a_source, a_external_id, b_source, b_external_id, verdict from vacancy_match_overrides"
    ):
        (different if verdict == "different" else same).add(frozenset(((a_s, a_i), (b_s, b_i))))
    return different, same


def build(facts: list[Facts], different: set, same: set):
    """-> (members, decisions, blocked). Pairs are compared when the company matches or is unknown on a side."""
    by_company = defaultdict(list)
    unknown = []
    for f in facts:
        (by_company[f.company] if f.company else unknown).append(f)
    # shortcut: all-pairs inside a block and against the unknown-company side; use shingle LSH above ~5k listings
    pairs = set()
    for group in by_company.values():
        pairs.update(combinations(group, 2))
    for u in unknown:
        pairs.update(
            (u, f) if (u.source, u.external_id) < (f.source, f.external_id) else (f, u) for f in facts if f is not u
        )
    edges, decisions = [], []
    for a, b in sorted(pairs, key=lambda p: (p[0].key, p[1].key)):
        forced = frozenset((a.key, b.key)) in same
        res = evaluate(a, b, different)
        if forced:
            res = (
                res[0] if res else ("same_source_repost" if a.source == b.source else "cross_source_duplicate"),
                "merged",
                "manual_same",
                res[3] if res else {"title": 0.0, "text": 0.0},
            )
        if res is None:
            continue
        link, decision, reason, scores = res
        decisions.append([a.key, b.key, link, decision, reason, scores])
        if decision == "merged":
            edges.append((a.key, b.key, scores))
    members, blocked = cluster(facts, edges, different, same)
    for ka, kb, clash in blocked:
        for d in decisions:
            if d[0] == ka and d[1] == kb and d[3] == "merged":
                d[3], d[4] = "blocked_by_cluster", f"cluster_veto:{clash}"
    return members, decisions, blocked


def _unchanged(cur, members, decisions) -> int | None:
    """Id of the latest run when it already says exactly this: a repeat would only take space."""
    cur.execute("select match_run_id, algorithm_version, params from vacancy_match_latest")
    last = cur.fetchone()
    if not last or last[1:] != (VERSION, PARAMS):
        return None
    cur.execute("select source, external_id, group_id from vacancy_match_groups where match_run_id = %s", (last[0],))
    stored_groups = {(s, e): g for s, e, g in cur.fetchall()}
    if stored_groups != {k: gid for gid, root in enumerate(sorted(members), 1) for k in members[root]}:
        return None
    cur.execute(
        "select a_source, a_external_id, b_source, b_external_id, link_type, decision, reason, scores "
        "from vacancy_match_decisions where match_run_id = %s",
        (last[0],),
    )
    stored_pairs = {((r[0], r[1]), (r[2], r[3])): tuple(r[4:]) for r in cur.fetchall()}
    computed = {(tuple(a), tuple(b)): (link, dec, reason, sc) for a, b, link, dec, reason, sc in decisions}
    return last[0] if stored_pairs == computed else None


def save(conn, facts, members, decisions) -> int:
    """Append the partition as a new run, unless it repeats the latest one; -> the id that describes it."""
    with conn.transaction(), conn.cursor() as cur:
        run_id = _unchanged(cur, members, decisions)
        if run_id is None:
            cur.execute(
                "insert into vacancy_match_runs(algorithm_version, params, listing_count, group_count) "
                "values (%s,%s,%s,%s) returning match_run_id",
                (VERSION, Jsonb(PARAMS), len(facts), len(members)),
            )
            run_id = cur.fetchone()[0]
            cur.executemany(
                "insert into vacancy_match_groups(match_run_id, group_id, source, external_id) values (%s,%s,%s,%s)",
                [(run_id, gid, s, e) for gid, root in enumerate(sorted(members), 1) for s, e in sorted(members[root])],
            )
            cur.executemany(
                "insert into vacancy_match_decisions values (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [(run_id, *a, *b, link, dec, reason, Jsonb(sc)) for a, b, link, dec, reason, sc in decisions],
            )
    conn.commit()  # the block above is only a savepoint when an earlier read already opened a transaction
    return run_id


def main(argv=None) -> int:
    argv = argv or []
    conn = db.connect(os.environ["DATABASE_URL"])
    db.migrate(conn)
    facts = load_facts(conn)
    different, same = load_overrides(conn)
    members, decisions, _blocked = build(facts, different, same)
    run_id = save(conn, facts, members, decisions)
    sizes = Counter(len(m) for m in members.values())
    kinds = Counter((d[2], d[3]) for d in decisions)
    print(
        f"match_run {run_id} ({VERSION}): {len(facts)} listings -> {len(members)} groups; sizes {dict(sorted(sizes.items()))}"
    )
    print("company unknown:", Counter(f.source for f in facts if not f.company))
    for (link, dec), n in sorted(kinds.items()):
        print(f"  {link:26} {dec:18} {n}")
    if "--show" in argv:
        show(facts, members, int(argv[argv.index("--show") + 1]))
    return 0


def show(facts, members, limit):
    by_key = {f.key: f for f in facts}
    big = [m for m in members.values() if len(m) > 1]
    big.sort(key=lambda m: (-len({k[0] for k in m}), -len(m)))
    for m in big[:limit]:
        print(f"--- group of {len(m)}")
        for k in sorted(m):
            f = by_key[k]
            print(f"   {k[0]:7} {k[1]:>9} {f.company or '?':18} {f.title[:80]}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
