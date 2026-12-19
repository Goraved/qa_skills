"""Aggregations over the listing dicts from data.load(). Pure functions: every share names its denominator."""
from collections import Counter, defaultdict
from statistics import median

LEVEL_NAMES = {0: "Trainee / Intern", 1: "Junior", 2: "Middle", 3: "Senior", 4: "Lead / Head"}
SOURCES = ("dou", "djinni", "robota")


def in_scope(rows, qa_only=True):
    return [r for r in rows if r["qa_like"]] if qa_only else list(rows)


def by_group(rows):
    out = defaultdict(list)
    for r in rows:
        out[r["group"]].append(r)
    return out


def pct(n, d):
    return round(100 * n / d, 1) if d else 0.0


def overview(rows):
    groups = by_group(rows)
    per_source = []
    for s in SOURCES:
        mine = [r for r in rows if r["source"] == s]
        if not mine:
            continue
        shared = sum(1 for r in mine if len({x["source"] for x in groups[r["group"]]}) > 1)
        per_source.append({"source": s, "listings": len(mine), "with_skills": sum(1 for r in mine if r["skills"]),
                           "unanalysed": sum(1 for r in mine if not r["analysed"]), "shared": shared,
                           "shared_pct": pct(shared, len(mine))})
    cross = sum(1 for g in groups.values() if len({x["source"] for x in g}) > 1)
    return {"listings": len(rows), "groups": len(groups), "cross_groups": cross, "per_source": per_source}


def skill_table(rows, category=None):
    groups = by_group(rows)
    total = len(groups)
    names = {}
    per_group, per_source = Counter(), defaultdict(Counter)
    for g in groups.values():
        present = {}
        for r in g:
            for name, (cat, _sec, _ev) in r["skills"].items():
                present[name] = cat
                per_source[name][r["source"]] += 1
        for name, cat in present.items():
            per_group[name] += 1
            names[name] = cat
    out = [{"skill": n, "category": names[n], "groups": c, "pct": pct(c, total), "by_source": dict(per_source[n])}
           for n, c in per_group.most_common() if category in (None, "", names[n])]
    return {"total": total, "rows": out, "categories": sorted(set(names.values()))}


def skill_vacancies(rows, skill):
    out = []
    for r in rows:
        if skill in r["skills"]:
            _cat, section, evidence = r["skills"][skill]
            out.append({**r, "section": section, "evidence": evidence})
    return sorted(out, key=lambda r: (r["source"], r["title"]))


def _count(groups, key):
    c = Counter()
    for g in groups.values():
        vals = {v for r in g for v in (key(r) or [])}
        c.update(vals)
    return c


def table(counter, total, limit=12):
    return [{"name": k, "n": n, "pct": pct(n, total)} for k, n in counter.most_common(limit)]


def market(rows):
    groups = by_group(rows)
    total = len(groups)
    level = _count(groups, lambda r: [LEVEL_NAMES[x] for x in r["levels"]] or ["не вказано в назві"])
    role = _count(groups, lambda r: r["roles"] or ["не вказано в назві"])
    companies = Counter(g[0]["company"] for g in groups.values())
    # Djinni facts come from list cards: only groups with a Djinni listing have them
    dj = {k: [r for r in rows if r["source"] == "djinni"] for k in ("rows",)}["rows"]

    def djc(field):
        return Counter(r[field] for r in dj if r[field])
    salary = []
    for lvl in list(LEVEL_NAMES) + [None]:
        mids = [sum(r["salary"]) / 2 for g in groups.values() for r in g[:1]
                if r["salary"] and ((lvl is None and not r["levels"]) or (lvl in r["levels"]))]
        if mids:
            salary.append({"level": LEVEL_NAMES.get(lvl, "не вказано в назві"), "n": len(mids),
                           "median": round(median(mids)), "low": round(min(mids)), "high": round(max(mids))})
    salary_cover = {s: (sum(1 for r in rows if r["source"] == s and r["salary"]),
                        sum(1 for r in rows if r["source"] == s)) for s in SOURCES}
    popular = sorted((r for r in dj if r["views"]), key=lambda r: -r["views"])[:10]
    days = Counter((r["source"], r["first_seen"].date().isoformat()) for r in rows if r["first_seen"])
    return {"total": total, "levels": table(level, total), "roles": table(role, total), "companies": table(companies, total, 15),
            "work_format": table(djc("work_format"), len(dj)), "domain": table(djc("domain"), len(dj), 15),
            "experience": table(djc("experience"), len(dj)), "english": table(djc("english"), len(dj)),
            "djinni_listings": len(dj), "salary": salary, "salary_cover": salary_cover, "popular": popular,
            "first_seen": sorted(days.items(), key=lambda kv: kv[0][1])}
