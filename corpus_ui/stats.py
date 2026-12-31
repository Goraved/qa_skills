"""Aggregations over the listing dicts from data.load(). Pure functions: every share names its denominator."""

import csv
import re
from collections import Counter, defaultdict
from datetime import UTC, timedelta
from itertools import combinations
from math import sqrt
from pathlib import Path
from statistics import median

from collector.dedup import company_key

LEVEL_NAMES = {0: "Trainee / Intern", 1: "Junior", 2: "Middle", 3: "Senior", 4: "Lead / Head"}
SOURCES = ("dou", "djinni", "robota", "ats")


def _utc(dt):
    """Naive datetimes (tests, old rows) count as UTC so they compare with the aware ones from Postgres."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def age_days(published, now):
    """Whole days since the source says it was published; None when it gives no publication date (robota.ua)."""
    return max(0, (_utc(now).date() - _utc(published).date()).days) if published else None


# figures published by others, quoted beside ours: (what, value, period, source). Platform-wide monthly means and
# whole-market counts; never comparable one-to-one with this corpus
_DJINNI_2026 = ("Djinni", "https://blog.djinni.co/post/it-job-market-2026")
_DOU_PORTRAIT = ("DOU", "https://dou.ua/lenta/articles/portrait-2026/")
_DOU_JOBS_2026 = ("DOU", "https://dou.ua/lenta/articles/jobs-and-trends-2026/")
BENCHMARKS = {
    "competition": (
        ("Відгуків на вакансію в середньому, QA Manual", "77,9 (рік тому 33,7)", "листопад 2026", _DJINNI_2026),
        ("Відгуків на вакансію в середньому, QA Automation", "40,4 (рік тому 13,0)", "листопад 2026", _DJINNI_2026),
        ("Відгуків на вакансію в середньому, QA Hardware / Embedded", "7,1", "листопад 2026", _DJINNI_2026),
        (
            "Вакансій онлайн за рік, QA / QA Automation",
            "−73% / −47% (частину падіння QA дає виділення QA Hardware / Embedded у травні 2026)",
            "листопад 2026 проти листопада 2025",
            _DJINNI_2026,
        ),
        ("Відгуків на вакансію, усі напрями: DOU / з них DefTech", "39,6 / 12,6", "листопад 2026", _DOU_JOBS_2026),
    ),
    "market": (
        (
            "Вакансій на DOU за весь рік",
            "80,7 тис., майже +3%; без оборонного сектору −12%",
            "2026 проти 2025",
            _DOU_JOBS_2026,
        ),
        ("Опубліковано вакансій на Djinni", "71,7 тис., −17%", "січень–листопад 2026 проти 2025", _DJINNI_2026),
        ("Наймів на Djinni, усі напрями", "−7%, серед QA зростання", "2026 проти 2025", _DJINNI_2026),
        ("Активних кандидатів на Djinni", "близько 45 тис., +10%", "листопад 2026 проти листопада 2025", _DJINNI_2026),
        ("Нових кандидатів QA на Djinni", "удвічі менше, ніж 2023 року", "2026", _DJINNI_2026),
        ("Частка джуніорів та інтернів серед айтівців", "11% (торік 12%)", "літо 2026", _DOU_PORTRAIT),
    ),
    "ai": (
        (
            "Вакансії, що згадують AI-інструменти або розробку AI (усі напрями)",
            "близько 1% → 6% → 13% → 23%, далі без зростання",
            "початок 2023, початок і кінець 2025, червень 2026",
            _DJINNI_2026,
        ),
        ("Вакансії, що згадують AI-інструменти (усі напрями)", "близько 24%", "2026", _DJINNI_2026),
        ("Вакансії зі створення AI-продуктів: LLM, RAG, агенти (усі напрями)", "близько 10%", "2026", _DJINNI_2026),
        ("Айтівці, які очікують, що їхня роль залишиться важливою попри AI", "59%", "літо 2026", _DOU_PORTRAIT),
        ("Розробники, які очікують зниження попиту через AI", "15%", "літо 2026", _DOU_PORTRAIT),
        (
            "Зміни посади, де в назву дописали AI: та сама роль / справді нова",
            "7 із 10 / 3 із 10",
            "2024–2026",
            _DJINNI_2026,
        ),
    ),
}

# companies looked up one by one, each with a source; a decision here outranks the automatic signals below.
# An empty cell means "not established" and leaves the signals to speak
REVIEWED_FILE = Path(__file__).with_name("company_types.csv")
with REVIEWED_FILE.open(encoding="utf-8", newline="") as _f:
    _REVIEWED = {company_key(r["company"]): r for r in csv.DictReader(_f)}

# outsourcing, outstaffing and testing-service firms known well enough to be listed by hand; the rest stay unknown
SERVICE_KEYS = frozenset(
    company_key(n)
    for n in (
        "A-listware", "AgileEngine", "Akvelon", "AnyforSoft", "Binariks", "Brocoders", "Ciklum", "CoreWillSoft",
        "DashDevs", "DevBrother", "DevCom", "Devico", "Devico Solutions", "Devox Software", "Digis", "Edvantis",
        "ELEKS", "GlobalLogic", "GlobalLogic Ukraine", "Innovecs", "Intellias", "IT Delight", "Leobit", "Mobilunity",
        "N-iX", "Nortal", "QA Madness", "QArea", "QATestLab", "SoftSvit", "Sombra", "Stormotion", "TechMagic",
        "Techery", "TestMatick", "UST Ukraine",
    )
)  # fmt: skip
# product and hybrid companies named as such in DOU's reviews of 2026 (the top-50 ranking also counts the IT
# departments of non-IT companies): https://dou.ua/lenta/articles/top-product-companies-winter-2026/ and
# https://dou.ua/lenta/articles/jobs-and-trends-2026/ (NovaPay: .../top-product-companies-winter-2025/)
PRODUCT_KEYS = frozenset(
    company_key(n)
    for n in (
        "Ajax Systems", "BetterMe", "Boosta", "DVL Group", "Evoplay", "FRACTAL", "Genesis", "Headway", "Headway Inc",
        "Infineon Technologies", "JustMarkets", "JustMarkets Tech", "King Group", "Kyivstar.Tech", "MHP", "mono",
        "Nova Digital", "NovaPay", "ROZETKA", "SharksCode", "SKELAR", "Solidgate", "TemaBit", "Uklon", "United Tech",
        "Universe", "Аврора", "Сільпо",
    )
)  # fmt: skip
# by name only; military recruiting centres are written in Ukrainian and stay employers. Everstar and Eleven are
# recruiting agencies for the defence sector according to DOU's jobs review of 2026
_AGENCY_NAME = re.compile(r"recruit|staffing|talent|talanovyti|agency|\beverstar\b|^eleven$", re.IGNORECASE)
_HIDDEN_NAME = re.compile(r"\bnda\b|анонім|аноним", re.IGNORECASE)
# military units, recruiting centres and state or municipal bodies: employers, but neither product nor service.
# The last two names say nothing by themselves; their vacancy texts describe military service
_STATE_NAME = re.compile(
    r"бригад|батальйон|корпус|\bошб\b|\bброп\b|\bнгу\b|\bзсу\b|\bсбс\b|\bбпс\b|\bтцк\b|військ|міністерств|комплектування"
    r"|рекрутинг\w* центр|центр\w* рекрутингу|спеціальний центр|сил безпілотних|\bгіоц\b|суспільна телерадіо"
    r"|оборонних технологій|^цмтр$|^офіс сталевих$",
    re.IGNORECASE,
)
# companies DOU's jobs review of 2026 names as DefTech, or as agencies hiring for the defence sector:
# https://dou.ua/lenta/articles/jobs-and-trends-2026/
DEFTECH_KEYS = frozenset(
    company_key(n)
    for n in ("Blue-Bird.Tech", "Eleven", "Everstar", "Frontline Robotics", "NDA Recruitment", "The Fourth Law")
)
_DEFTECH_NAME = re.compile(r"mil-?tech|def-?tech|мілтех", re.IGNORECASE)
COMPANY_TYPES = {
    "product": "продуктова",
    "service": "сервісна",
    "hybrid": "продукт і послуги",
    "inhouse": "внутрішнє ІТ",
    "state": "військо / держава",
    "agency": "агенція",
    "hidden": "прихована (NDA)",
}
NOT_EMPLOYERS = ("agency", "hidden")


def company_type(name, agency_flag=False, product_keys=frozenset()):
    """agency_flag is robota.ua's own mark; product_keys are companies Djinni tags as product companies."""
    if not name or name == "?":
        return None
    if reviewed := _REVIEWED.get(company_key(name), {}).get("type"):
        return reviewed
    if agency_flag or _AGENCY_NAME.search(name):
        return "agency"
    if _HIDDEN_NAME.search(name):
        return "hidden"
    if _STATE_NAME.search(name):
        return "state"
    key = company_key(name)
    return "service" if key in SERVICE_KEYS else "product" if key in PRODUCT_KEYS or key in product_keys else None


def is_deftech(name, deftech_keys=frozenset()):
    """A mark on top of the company type, only from what a source says: False is "not known to be", not "is not".
    deftech_keys are companies whose Djinni cards carry the DefTech badge."""
    if not name or name == "?":
        return False
    key = company_key(name)
    # the reviewed list only adds: its "no" means nothing was found, which a badge or a name may still answer
    reviewed = _REVIEWED.get(key, {}).get("deftech") == "yes"
    return reviewed or bool(_DEFTECH_NAME.search(name)) or key in DEFTECH_KEYS or key in deftech_keys


def level_from_experience(years):
    """A rough level for a title that names none; agrees with titled Djinni vacancies about 85% of the time."""
    return None if years is None else "Junior" if years <= 1 else "Middle" if years <= 3 else "Senior"


def employer(r):
    """The company of a listing when it names an employer: not an agency, not hidden behind NDA, not missing."""
    return r["company"] if r["company"] != "?" and r["company_type"] not in NOT_EMPLOYERS else None


def applications_per_day(applications, window, published, observed):
    """Djinni counts over 30 days for vacancies older than that, and since publication for newer ones."""
    if applications is None or not (window or published):
        return None
    days = window or max(1, age_days(published, observed))
    return round(applications / days, 1)


def republished(window, published, observed):
    """A 30-day count next to a younger date: the vacancy is older, the date is of its latest publication."""
    return bool(window and published and age_days(published, observed) < window)


# facts one source states and another may not: the key in a row -> label
SHARED_FACTS = {"work_format": "Формат", "experience": "Досвід", "english": "Англійська", "domain": "Галузь"}


def group_values(rows):
    """gid -> {field: {value: [sources that state it]}} over the listings of one vacancy."""
    out = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        for field in SHARED_FACTS:
            if r[field]:
                sources = out[r["group"]][field].setdefault(r[field], [])
                if r["source"] not in sources:
                    sources.append(r["source"])
    return out


# the first collection took everything the sites already had; none of it is news
BACKFILL = timedelta(hours=12)


STANDING = timedelta(days=365)


def standing(source, published, now) -> bool:
    """An employer's own career page may keep one posting open for years (the oldest is of 2017): it is a standing
    invitation, not demand of today. The sites close theirs by themselves."""
    return source == "ats" and published is not None and _utc(now) - _utc(published) > STANDING


def backfill_end(rows) -> dict:
    """{source: the end of its first collection}. What came with it has been there for an unknown time, also when the
    source was added long after the others."""
    first = {}
    for r in rows:
        first[r["source"]] = min(first.get(r["source"], _utc(r["first_seen"])), _utc(r["first_seen"]))
    return {source: at + BACKFILL for source, at in first.items()}


def by_date(rows, start):
    """Newest first: by publication date, else by the day we first saw it; of unknown age, last.

    `start` is backfill_end of the whole corpus, not of the filtered rows.
    """

    def key(r):
        known = r["published"] or (r["first_seen"] if _utc(r["first_seen"]) > start[r["source"]] else None)
        return (known is not None, _utc(known or r["first_seen"]))

    return sorted(rows, key=key, reverse=True)


def changes(rows, as_of, hours=24, start=None):
    """What the day before `as_of` (the last successful run) brought and took away.

    new: first seen in that day and published in it or shortly before, or with no publication date
    older: first seen in that day, published earlier (we only now reached it)
    again: a new listing of a vacancy we already had, posted anew or on one more site
    gone: seen in the day before that one and not since on any site, while its source was seen again later

    new and older hold one listing per vacancy.
    """
    since = _utc(as_of) - timedelta(hours=hours)
    start = start or backfill_end(rows)
    arrived = lambda r: _utc(r["first_seen"]) > max(since, start[r["source"]])
    known = {r["group"] for r in rows if not arrived(r)}
    alive = {r["group"] for r in rows if _utc(r["last_seen"]) >= since}
    # of several listings of one vacancy the earliest dated one says how old it is
    dated = sorted(rows, key=lambda r: (r["published"] is None, _utc(r["published"] or r["first_seen"])), reverse=True)
    seen_first = list({r["group"]: r for r in dated if arrived(r) and r["group"] not in known}.values())
    fresh = lambda r: not r["published"] or _utc(r["published"]) >= since - timedelta(days=2)
    # a source that was not read since (failed, or read once a day) says nothing about its vacancies being closed
    sighted = {}
    for r in rows:
        sighted[r["source"]] = max(sighted.get(r["source"], since - timedelta(days=36500)), _utc(r["last_seen"]))
    return {
        "since": since,
        "new": [r for r in seen_first if fresh(r)],
        "older": [r for r in seen_first if not fresh(r)],
        "again": [r for r in rows if arrived(r) and r["group"] in known],
        "gone": [
            r
            for r in rows
            if since - timedelta(hours=hours) <= _utc(r["last_seen"]) < since
            and _utc(r["last_seen"]) < sighted[r["source"]]
            and r["group"] not in alive
        ],
    }


def filter_period(rows, start=None, end=None):
    """Listings ACTIVE in [start, end): first seen before `end` and last seen at or after `start`. The one rule
    shared by every page, the CSV export and the PDF report. Views and applications stay the latest values."""
    return [
        r
        for r in rows
        if (end is None or _utc(r["first_seen"]) < _utc(end)) and (start is None or _utc(r["last_seen"]) >= _utc(start))
    ]


def in_scope(rows, qa_only=True):
    return [r for r in rows if r["qa_like"]] if qa_only else list(rows)


def group_type(g):
    """The type of a vacancy's company. An agency repeating an employer's vacancy does not hide who the employer is."""
    types = [r["company_type"] for r in g if r["company_type"]]
    return next((t for t in types if t not in NOT_EMPLOYERS), types[0] if types else None)


UNKNOWN_TYPE = "unknown"


def of_type(rows, kind="", no_deftech=False):
    """Whole vacancies whose company is of this type; `no_deftech` drops those with the defence mark and the military."""
    if not kind and not no_deftech:
        return rows
    keep = {
        gid
        for gid, g in by_group(rows).items()
        if (not kind or (group_type(g) or UNKNOWN_TYPE) == kind)
        and not (no_deftech and (group_type(g) == "state" or any(r["deftech"] for r in g)))
    }
    return [r for r in rows if r["group"] in keep]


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
        per_source.append(
            {
                "source": s,
                "listings": len(mine),
                "groups": len({r["group"] for r in mine}),
                "with_skills": sum(1 for r in mine if r["skills"]),
                "unanalysed": sum(1 for r in mine if not r["analysed"]),
                "shared": shared,
                "shared_pct": pct(shared, len(mine)),
            }
        )
    cross = sum(1 for g in groups.values() if len({x["source"] for x in g}) > 1)
    return {"listings": len(rows), "groups": len(groups), "cross_groups": cross, "per_source": per_source}


def demand(sections) -> str:
    """How a vacancy asks for a skill, from the parts of the text that name it. A part we could not tell stays unclear."""
    if set(sections) & {"requirements", "responsibilities", "title"}:
        return "required"
    return "nice" if "nice_to_have" in sections else "unclear"


def skill_table(rows, category=None):
    groups = by_group(rows)
    total = len(groups)
    names = {}
    per_group, per_source, asked = Counter(), defaultdict(Counter), defaultdict(Counter)
    for g in groups.values():
        present, parts = {}, defaultdict(set)
        for r in g:
            for name, (cat, _sec, _ev) in r["skills"].items():
                present[name] = cat
                per_source[name][r["source"]] += 1
                parts[name].update(r["sections"].get(name, ()))
        for name, cat in present.items():
            asked[name][demand(parts[name])] += 1
            per_group[name] += 1
            names[name] = cat
    out = [
        {
            "skill": n,
            "category": names[n],
            "groups": c,
            "pct": pct(c, total),
            "by_source": dict(per_source[n]),
            **{k: asked[n][k] for k in ("required", "nice", "unclear")},
            "required_pct": pct(asked[n]["required"], c),
            "nice_pct": pct(asked[n]["nice"], c),
        }
        for n, c in per_group.most_common()
        if category in (None, "", names[n])
    ]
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


def salary_by_level(groups, field) -> list[dict]:
    """Middle of the stated range, per vacancy and level; the last row ("усі") is over every vacancy that states pay."""
    out = []
    for lvl in [*LEVEL_NAMES, None, "all"]:
        mids = []
        for g in groups.values():
            r = next((r for r in g if r[field]), None)
            if r and (lvl == "all" or (lvl in r["levels"] if lvl is not None else not r["levels"])):
                mids.append(sum(r[field]) / 2)
        if mids:
            name = "усі" if lvl == "all" else LEVEL_NAMES.get(lvl, "не вказано в назві")
            found = {"n": len(mids), "median": round(median(mids)), "low": round(min(mids)), "high": round(max(mids))}
            out.append({"level": name, **found})
    return out


def deferment(rows) -> list[dict]:
    """Share of vacancies that mention deferment from mobilisation, among defence companies, others and remote work."""
    groups = list(by_group(rows).values())
    cuts = (
        ("усі вакансії", lambda g: True),
        ("оборонні компанії", lambda g: any(r["deftech"] for r in g)),
        ("інші компанії", lambda g: not any(r["deftech"] for r in g)),
        ("можна віддалено", lambda g: any(r["remote"] for r in g)),
    )
    out = []
    for name, keep in cuts:
        kept = [g for g in groups if keep(g)]
        n = sum(1 for g in kept if any(r["deferment"] for r in g))
        out.append({"name": name, "n": n, "total": len(kept), "pct": pct(n, len(kept))})
    return out


def market(rows):
    groups = by_group(rows)
    total = len(groups)
    level = _count(groups, lambda r: [LEVEL_NAMES[x] for x in r["levels"]] or ["не вказано в назві"])
    role = _count(groups, lambda r: r["roles"] or ["не вказано в назві"])
    companies = Counter(name for g in groups.values() if (name := employer(g[0])))
    # Djinni facts come from list cards: only groups with a Djinni listing have them
    dj = {k: [r for r in rows if r["source"] == "djinni"] for k in ("rows",)}["rows"]

    def djc(field, limit=12, scale=None):
        """Shares of all Djinni listings, those that do not state the field in the last row; `scale` = natural order."""
        found = table(Counter(r[field] for r in dj if r[field]), len(dj), limit)
        silent = sum(1 for r in dj if not r[field])
        rest = [{"name": "не вказано", "n": silent, "pct": pct(silent, len(dj))}] if silent else []
        return (sorted(found, key=lambda x: scale(x["name"])) if scale else found) + rest

    years = lambda name: float(m[0]) if (m := re.search(r"\d+(\.\d+)?", name)) else 0.0

    salary_cover = {
        s: (
            sum(1 for r in rows if r["source"] == s and (r["salary"] or r["salary_uah"])),
            sum(1 for r in rows if r["source"] == s),
        )
        for s in SOURCES
    }
    popular = sorted((r for r in dj if r["views"]), key=lambda r: -r["views"])[:10]
    days = Counter((r["source"], r["first_seen"].date().isoformat()) for r in rows if r["first_seen"])
    return {
        "total": total,
        "levels": table(level, total),
        "roles": table(role, total),
        "role": role_table(group_info(rows)),
        "companies": table(companies, total, 15),
        "work_format": djc("work_format"),
        "domain": djc("domain", 15),
        "experience": djc("experience", 20, years),
        "english": djc("english", 12, lambda name: ("Немає" not in name, name)),
        "djinni_listings": len(dj),
        "salary": [x for x in salary_by_level(groups, "salary") if x["level"] != "усі"],
        "salary_uah": salary_by_level(groups, "salary_uah"),
        "deferment": deferment(rows),
        "salary_cover": salary_cover,
        "popular": popular,
        "first_seen": sorted(days.items(), key=lambda kv: kv[0][1]),
    }


# ---------------------------------------------------------------- deeper analytics (group level unless noted)
AI_CATS = ("ai_usage", "ai_testing")
FRAMEWORKS = ("Playwright", "Selenium", "Cypress", "Appium", "WebdriverIO", "Robot Framework", "Katalon")
LANGUAGES = ("Python", "Java", "JavaScript", "TypeScript", "C#", "Kotlin")
_PAIR_SKIP = {
    "process",
    "testing_type",
    "methodology",
    "ai_mention",
    "os",
    "protocol",
    "vcs",
    "embedded",
    "domain_knowledge",
}


# a general word next to one of its own kinds ("AI tools + Claude") is one requirement said twice
_UMBRELLA = {"AI tools": "ai_usage", "Databases": "database", "CI/CD": "ci_cd"}


def _said_twice(a, b, skills) -> bool:
    return {a, b} == {"Databases", "SQL"} or any(skills[y][0] == _UMBRELLA.get(x) for x, y in ((a, b), (b, a)))


def group_info(rows):
    """gid -> {'rows', 'skills': {name: (category, sections)}, 'levels': set of names, 'company', 'sources'}."""
    out = {}
    for gid, g in by_group(rows).items():
        skills = {}
        for r in g:
            for name, (cat, _sec, _ev) in r["skills"].items():
                skills.setdefault(name, (cat, set()))[1].update(r["sections"].get(name, ()))
        out[gid] = {
            "rows": g,
            "skills": skills,
            "levels": {LEVEL_NAMES[x] for r in g for x in r["levels"]},
            "company": g[0]["company"],
            "employer": employer(g[0]),
            "sources": {r["source"] for r in g},
        }
    return out


ROLE_NAMES = {
    "automation": "автоматизація",
    "manual": "ручне тестування",
    "hardware": "залізо й embedded",
    "performance": "навантаження",
    "security": "безпека",
    "devops": "DevOps",
}
_DEVICES = {"UART", "Electronics", "Measurement equipment", "Embedded platforms", "IoT"}


def roles_of(g) -> tuple[set, str | None]:
    """(roles of a group_info() vacancy, "title" or "text"). The title decides; only when it is silent do the skills
    the vacancy requires. A vacancy may have several roles; ({}, None) = neither says."""
    if titled := {x for r in g["rows"] for x in r["roles"]}:
        return titled, "title"
    asked = {n: cat for n, (cat, parts) in g["skills"].items() if demand(parts) != "nice"}
    found = set()
    codes = any(cat in ("language", "test_framework") for cat in asked.values())
    if asked.keys() & set(FRAMEWORKS) or ("Test automation" in asked and codes):
        found.add("automation")
    if "Manual testing" in asked:
        found.add("manual")
    if len(asked.keys() & _DEVICES) >= 2:
        found.add("hardware")
    return found, "text" if found else None


def role_table(info) -> dict:
    """Vacancies by role, with how many of them the title names and how many only the text."""
    count, source = defaultdict(Counter), Counter()
    for g in info.values():
        roles, where = roles_of(g)
        source[where] += 1
        for role in roles:
            count[role][where] += 1
    rows = [
        {"name": ROLE_NAMES[r], "n": sum(c.values()), "pct": pct(sum(c.values()), len(info)), **{k: c[k] for k in ("title", "text")}}
        for r, c in count.items()
    ]  # fmt: skip
    rows.sort(key=lambda x: -x["n"])
    if source[None]:
        rows.append(
            {"name": "не визначено", "n": source[None], "pct": pct(source[None], len(info)), "title": 0, "text": 0}
        )
    return {"rows": rows, "title": source["title"], "text": source["text"], "unknown": source[None]}


def filter_level(rows, level):
    """Keep the listings whose group mentions `level` in any title."""
    if not level:
        return rows
    keep = {gid for gid, g in group_info(rows).items() if level in g["levels"]}
    return [r for r in rows if r["group"] in keep]


def skills_by_level(rows, top=30):
    info = group_info(rows)
    levels = list(LEVEL_NAMES.values())
    totals = {lv: sum(1 for g in info.values() if lv in g["levels"]) for lv in levels}
    counts = Counter(n for g in info.values() for n in g["skills"])
    out = []
    for name, n in counts.most_common(top):
        cells = []
        for lv in levels:
            k = sum(1 for g in info.values() if lv in g["levels"] and name in g["skills"])
            cells.append({"n": k, "pct": pct(k, totals[lv])})
        cat = next(g["skills"][name][0] for g in info.values() if name in g["skills"])
        out.append({"skill": name, "category": cat, "pct": pct(n, len(info)), "cells": cells})
    return {
        "levels": [(lv, totals[lv]) for lv in levels],
        "rows": out,
        "total": len(info),
        "unlabelled": sum(1 for g in info.values() if not g["levels"]),
    }


# which languages a vacancy names next to a framework; the buckets do not overlap and add up to the framework's total
LANGUAGE_BUCKETS = ("only_js_ts", "only_python", "both", "other_only", "none")


def _bucket_counts(skill_sets):
    n = Counter()
    for s in skill_sets:
        js, python = "JavaScript" in s or "TypeScript" in s, "Python" in s
        if js or python:
            n["both" if js and python else "only_js_ts" if js else "only_python"] += 1
        else:
            n["other_only" if any(lang in s for lang in LANGUAGES) else "none"] += 1
    return [n[b] for b in LANGUAGE_BUCKETS]


def stacks(rows):
    info = group_info(rows)
    auto = [g for g in info.values() if "Test automation" in g["skills"]]

    def n_with(pred):
        return sum(1 for g in auto if pred(g["skills"]))

    matrix = [
        {
            "framework": f,
            "total": n_with(lambda s, f=f: f in s),
            "cells": [n_with(lambda s, f=f, lang=lang: f in s and lang in s) for lang in LANGUAGES],
        }
        for f in FRAMEWORKS
    ]
    matrix = [m for m in matrix if m["total"]]
    split = [
        {
            "framework": m["framework"],
            "total": m["total"],
            **dict(zip(LANGUAGE_BUCKETS, _bucket_counts(g["skills"] for g in auto if m["framework"] in g["skills"]))),
        }
        for m in matrix
    ]
    pairs = Counter()
    for g in info.values():
        names = sorted(n for n, (cat, _s) in g["skills"].items() if cat not in _PAIR_SKIP)
        pairs.update(p for p in combinations(names, 2) if not _said_twice(*p, g["skills"]))
    ci = Counter(
        n
        for g in auto
        for n in g["skills"]
        if g["skills"][n][0] in ("ci_cd", "infra", "cloud", "vcs", "api_tool", "database")
    )
    return {
        "automation_groups": len(auto),
        "total": len(info),
        "languages": LANGUAGES,
        "matrix": matrix,
        "language_split": split,
        "support": table(ci, len(auto), 14),
        "pairs": [{"pair": f"{a} + {b}", "n": n, "pct": pct(n, len(info))} for (a, b), n in pairs.most_common(20)],
        "pairs_items": [
            {"name": f"{a} + {b}", "n": n, "pct": pct(n, len(info))} for (a, b), n in pairs.most_common(12)
        ],
    }


# what AI does in a vacancy, by ai_role.roles(): the flag -> its name on the pages
AI_ROLES = {
    "uses": "працювати з AI-інструментами",
    "tests": "тестувати AI-продукт",
    "review": "перевіряти відповіді AI чи знати його межі",
    "context": "AI лише в описі компанії чи продукту",
}


def ai_flags(g) -> set[str]:
    """Roles of AI over all listings of a group (a value of group_info)."""
    return {flag for r in g["rows"] for flag in r["ai"]}


def ai_at_work(g) -> bool:
    """The one definition of "AI vacancy" for every page and file: AI is a tool or the thing under test."""
    return bool(ai_flags(g) & {"uses", "tests"})


def software_only(rows):
    """Without defence, the military and hardware testing: they rarely name AI and differ in everything else, so
    leaving them in would make any "AI against the rest" comparison a comparison of two industries."""
    skip = {r["group"] for r in rows if r["deftech"] or r["company_type"] == "state" or "hardware" in r["roles"]}
    return [r for r in rows if r["group"] not in skip]


def _plain_skills(g) -> set[str]:
    """Skills that are not AI themselves: those differ between "with AI" and "without" by definition."""
    return {n for n, (cat, _s) in g["skills"].items() if cat not in (*AI_CATS, "ml", "ai_mention")}


def ai_profile(with_ai, rest, limit=12) -> list[dict]:
    """Skills whose share differs between vacancies with AI and equally detailed ones without.

    Texts that name AI are longer and name more of everything. So the groups are cut into three bands by their number of
    skills, and the share without AI is weighted to the bands of the vacancies with AI (`same`)."""
    sized = [[(len(s), s) for g in side if (s := _plain_skills(g))] for side in (with_ai, rest)]
    if min(map(len, sized)) < MIN_GROUPS:
        return []
    sizes = sorted(n for side in sized for n, _s in side)
    low, high = sizes[len(sizes) // 3], sizes[2 * len(sizes) // 3]
    bands = [[[s for n, s in side if (n > low) + (n > high) == b] for b in range(3)] for side in sized]
    if any(a and not r for a, r in zip(*bands, strict=True)):
        return []  # nothing equally detailed to compare with
    n1, n2, out = len(sized[0]), len(sized[1]), []
    for name in {x for side in sized for _n, s in side for x in s}:
        k = sum(1 for _n, s in sized[0] if name in s)
        raw = sum(1 for _n, s in sized[1] if name in s)
        same = sum(len(a) / n1 * sum(1 for s in r if name in s) / len(r) for a, r in zip(*bands, strict=True) if a)
        if beyond_chance(k, n1, same * n2, n2):
            out.append({"skill": name, "n": k, "here": pct(k, n1), "rest": pct(raw, n2), "same": round(100 * same, 1)})
    return sorted(out, key=lambda x: (-abs(x["here"] - x["same"]), x["skill"]))[:limit]


def ai(rows):
    info = group_info(rows)
    total, software = len(info), group_info(software_only(rows))

    def share(name, groups, test=ai_at_work):
        k = sum(1 for g in groups if test(g))
        return {"name": name, "n": k, "of": len(groups), "pct": pct(k, len(groups))}

    def by(key, groups=info):
        """Shares for every value of an attribute; a group counts once per value it has."""
        found = defaultdict(list)
        for g in groups.values():
            for v in set(key(g)) - {None}:
                found[v].append(g)
        return {v: share(v, gs) for v, gs in found.items()}

    with_ai = [g for g in info.values() if ai_at_work(g)]
    flags = Counter(f for g in info.values() for f in ai_flags(g))
    levels, sources = by(lambda g: g["levels"], software), by(lambda g: g["sources"])
    types = by(lambda g: {group_type(g["rows"])})
    domains = by(lambda g: {r["domain"] for r in g["rows"]})
    tools = Counter(n for g in info.values() for n, (cat, _s) in g["skills"].items() if cat in (*AI_CATS, "ml"))
    software_ai = [g for g in software.values() if ai_at_work(g)]
    rest = [g for g in software.values() if not ai_at_work(g)]
    examples = [
        {"flag": flag, "title": r["title"], "company": r["company"], "evidence": r["ai"][flag], "source": r["source"], "id": r["id"]}
        for flag in ("review", "tests", "uses")
        for r in list({r["group"]: r for r in rows if flag in r["ai"]}.values())[:4]
    ]  # fmt: skip
    return {
        "total": total,
        "uses": len(with_ai),
        "uses_pct": pct(len(with_ai), total),
        "roles": [{"key": k, "name": name, "n": flags[k], "pct": pct(flags[k], total)} for k, name in AI_ROLES.items()],
        "silent": sum(1 for g in info.values() if not ai_flags(g)),
        "software": share("software", list(software.values())),
        "other": share("other", [g for gid, g in info.items() if gid not in software]),
        "levels": [levels.get(lv, share(lv, [])) for lv in LEVEL_NAMES.values()],
        "by_source": [sources[s] for s in SOURCES if s in sources],
        "by_type": sorted(
            ({**x, "name": COMPANY_TYPES[t]} for t, x in types.items() if x["of"] >= MIN_LEVEL_N),
            key=lambda x: -x["pct"],
        ),
        "by_domain": sorted((x for x in domains.values() if x["of"] >= MIN_LEVEL_N), key=lambda x: -x["pct"]),
        "tools": table(tools, total, 14),
        "profile": ai_profile(software_ai, rest),
        "examples": examples,
    }


def ai_findings(rows, a=None):
    """Findings about AI in vacancy texts, in the shape of insights(). What did not differ is reported too."""
    a, out = a or ai(rows), []
    if a["total"] < MIN_GROUPS:
        return out

    def add(key, value, label, text, n, of, caveat="", base="вакансій вибірки", basis=None):
        out.append(
            {
                "key": key, "value": value, "label": label, "text": text, "n": n, "of": of, "href": "/ai", "caveat": caveat,
                "basis": basis or f"{n} із {of} {base}", "source": OURS,
            }
        )  # fmt: skip

    roles = {r["key"]: r for r in a["roles"]}
    soft, other = a["software"], a["other"]
    if min(soft["of"], other["of"]) >= MIN_GROUPS:
        add(
            "ai_software",
            f"{soft['pct']}%",
            "вакансій із тестування софту просять працювати з AI або тестувати його",
            f"В оборонних, військових і hardware-вакансіях це {other['pct']}% ({other['n']} із {other['of']}), "
            f"у всіх разом {a['uses_pct']}% ({a['uses']} із {a['total']}).",
            soft["n"],
            soft["of"],
            base="вакансій із тестування софту",
        )
    if roles["uses"]["n"] >= MIN_GROUPS:
        add(
            "ai_review",
            f"{pct(roles['review']['n'], roles['uses']['n'])}%",
            "вакансій, що просять AI-інструменти, просять і перевіряти їхню роботу",
            "Решта називає інструменти, але не каже, хто відповідає за помилки AI. "
            f"Від усіх вакансій це {roles['review']['pct']}%.",
            roles["review"]["n"],
            roles["uses"]["n"],
            "Правила пропускають приблизно кожну сьому таку згадку.",
            base="вакансій, що просять AI-інструменти",
        )
    add(
        "ai_testing",
        f"{roles['tests']['pct']}%",
        "усіх вакансій просять тестувати самі AI-продукти",
        f"Працювати з AI-інструментами просять {roles['uses']['pct']}%. Поки що AI для тестувальника частіше "
        "інструмент, ніж об'єкт перевірки."
        if roles["uses"]["n"] > roles["tests"]["n"]
        else f"Працювати з AI-інструментами просять {roles['uses']['pct']}%.",
        roles["tests"]["n"],
        a["total"],
    )
    more = [x for x in a["profile"] if x["here"] > x["same"]]
    if more:
        x = more[0]
        add(
            "ai_profile",
            f"{x['here']}%",
            f"вакансій із тестування софту, де просять AI, згадують і {x['skill']}",
            f"Серед таких самих за обсягом вимог вакансій без AI це {x['same']}%."
            + (
                " Так само відрізняються: "
                + ", ".join(f"{m['skill']} ({m['here']}% проти {m['same']}%)" for m in more[1:4])
                + "."
                if more[1:]
                else ""
            ),
            x["n"],
            soft["n"],
            "Це збіг у текстах, а не доказ, що AI змінює вимоги.",
            base="вакансій із тестування софту, де просять AI",
        )
    by = {x["name"]: x for x in a["levels"]}
    jun, sen = by["Junior"], by["Senior"]
    if min(jun["of"], sen["of"]) >= MIN_LEVEL_N:
        sure = beyond_chance(sen["n"], sen["of"], jun["n"], jun["of"])
        add(
            "ai_levels",
            f"{jun['pct']}% / {sen['pct']}%",
            "junior- і senior-вакансій із тестування софту просять AI",
            "Різниця більша за випадкову."
            if sure
            else "Різниця в межах випадкового розкиду: AI просять на всіх рівнях.",
            None,  # two shares side by side
            None,
            basis=f"{jun['n']} із {jun['of']} junior- і {sen['n']} із {sen['of']} senior-вакансій із тестування софту",
        )
    return out


def companies(rows, limit=25):
    info = group_info(rows)
    per = defaultdict(list)
    for g in info.values():
        if g["employer"]:
            per[g["employer"]].append(g)
    out = []
    for name, gs in per.items():
        skills = Counter(n for g in gs for n in g["skills"])
        listing = [r for g in gs for r in g["rows"]]
        views = [r["views"] for r in listing if r["views"] is not None]
        out.append(
            {
                "company": name,
                "groups": len(gs),
                "listings": len(listing),
                "sources": sorted({s for g in gs for s in g["sources"]}),
                "domain": next(
                    (d for d, _n in Counter(r["domain"] for r in listing if r["domain"]).most_common(1)), None
                ),
                "type": next((r["company_type"] for r in listing if r["company_type"]), None),
                "deftech": any(r["deftech"] for r in listing),
                "top": [n for n, _c in skills.most_common(6)],
                "views": round(median(views)) if views else None,
                "levels": sorted({lv for g in gs for lv in g["levels"]}),
            }
        )
    return sorted(out, key=lambda c: (-c["groups"], c["company"]))[:limit]


def co_skills(rows, skill, limit=12):
    info = group_info(rows)
    with_skill = [g for g in info.values() if skill in g["skills"]]
    c = Counter(n for g in with_skill for n in g["skills"] if n != skill)
    base = Counter(n for g in info.values() for n in g["skills"])
    return [
        {
            "skill": n,
            "n": k,
            "pct": pct(k, len(with_skill)),
            "lift": round((k / len(with_skill)) / (base[n] / len(info)), 1),
        }
        for n, k in c.most_common(limit)
    ], len(with_skill)


def competition(rows):
    dj = [r for r in rows if r["source"] == "djinni" and r["views"] is not None and r["applications"] is not None]

    def summary(rs):
        if not rs:
            return None
        return {
            "n": len(rs),
            "views": round(median(r["views"] for r in rs)),
            "applications": round(median(r["applications"] for r in rs)),
            "per100": round(median(100 * r["applications"] / r["views"] for r in rs if r["views"]), 1),
            "per_day": round(median(rates), 1)
            if (rates := [r["per_day"] for r in rs if r["per_day"] is not None])
            else None,
        }

    window = [r for r in dj if r["window"] == 30]
    alltime = [r for r in dj if not r["window"]]

    def split(key):
        groups = defaultdict(list)
        for r in window:
            for k in key(r):
                groups[k].append(r)
        return sorted(
            ({"name": k, **summary(v)} for k, v in groups.items() if len(v) >= 4), key=lambda x: -x["applications"]
        )

    per_view = [r for r in window if r["views"] >= 100]
    pick = lambda r: {
        "title": r["title"],
        "company": r["company"],
        "views": r["views"],
        "applications": r["applications"],
        "id": r["id"],
        "per100": round(100 * r["applications"] / r["views"], 1),
    }
    return {
        "all": summary(dj),
        "window": summary(window),
        "alltime": summary(alltime),
        "by_level": split(lambda r: [LEVEL_NAMES[x] for x in r["levels"]] or ["не вказано в назві"]),
        "by_format": split(lambda r: [r["work_format"] or "не вказано"]),
        "by_domain": split(lambda r: [r["domain"]] if r["domain"] else []),
        "top": [pick(r) for r in sorted(window, key=lambda r: -r["applications"])[:8]],
        "quiet": [pick(r) for r in sorted(per_view, key=lambda r: r["applications"] / r["views"])[:8]],
    }


def quality(rows, coverage=()):
    per = []
    for s in SOURCES:
        mine = [r for r in rows if r["source"] == s]
        if not mine:
            continue
        n = len(mine)
        per.append(
            {
                "source": s,
                "n": n,
                "company": pct(sum(1 for r in mine if r["company"] != "?"), n),
                "salary": pct(sum(1 for r in mine if r["salary"]), n),
                "level": pct(sum(1 for r in mine if r["levels"]), n),
                "skills": pct(sum(1 for r in mine if r["skills"]), n),
                "avg_skills": round(sum(len(r["skills"]) for r in mine) / n, 1),
                "text": dict(Counter(r["text_source"] or "—" for r in mine)),
                "last_seen": max(r["last_seen"] for r in mine),
                "first_seen": min(r["first_seen"] for r in mine),
            }
        )
    cov = defaultdict(dict)
    for source, status, n in coverage:
        cov[source][status] = n
    return {"per_source": per, "coverage": dict(cov), "empty_skills": [r for r in rows if not r["skills"]][:12]}


# ---------------------------------------------------------------- findings for the dashboard
MIN_GROUPS = 30  # a share over fewer groups is not worth a headline
MIN_LEVEL_N = 8  # a level with fewer groups is not compared with another one


def _skill_share(info, name):
    return sum(1 for g in info.values() if name in g["skills"])


OURS = "наші вакансії"  # the source a finding is counted from; trends.py names the other two


def insights(rows, market=(), a=None):
    """`market` are findings of trends.findings() that belong on the dashboard; they follow the first one.

    Ranked findings, each a template filled from the data with its numerator and denominator. A finding is
    dropped when its sample is below the minimum, so a quiet day shows fewer findings, never a weaker one."""
    info = group_info(rows)
    total = len(info)
    out = []

    def add(key, value, label, text, n, of, href, caveat="", base="вакансій вибірки", basis=None):
        """`base` names what the share is counted from: two shares of one thing are comparable only with one base."""
        out.append(
            {
                "key": key, "value": value, "label": label, "text": text, "n": n, "of": of, "href": href, "caveat": caveat,
                "basis": basis or f"{n} із {of} {base}", "source": OURS,
            }
        )  # fmt: skip

    if total < MIN_GROUPS:
        return out
    auto, manual = _skill_share(info, "Test automation"), _skill_share(info, "Manual testing")
    both = sum(1 for g in info.values() if "Test automation" in g["skills"] and "Manual testing" in g["skills"])
    neither = sum(
        1 for g in info.values() if "Test automation" not in g["skills"] and "Manual testing" not in g["skills"]
    )
    add(
        "automation",
        f"{pct(auto, total)}%",
        "вакансій просять автоматизацію",
        f"Ручне тестування згадано в {pct(manual, total)}%, обидва підходи разом у {pct(both, total)}%, жодного з двох у {pct(neither, total)}%.",
        auto,
        total,
        "/skills/Test automation",
        "Згадка в тексті, а не доведена вимога.",
    )
    out.extend(market)
    auto_groups = [g for g in info.values() if "Test automation" in g["skills"]]
    if len(auto_groups) >= 20:
        fw = Counter(f for g in auto_groups for f in FRAMEWORKS if f in g["skills"]).most_common(3)
        if fw:
            add(
                "frameworks",
                f"{pct(fw[0][1], len(auto_groups))}%",
                f"вакансій, де просять автоматизацію, згадують {fw[0][0]}",
                "Далі: "
                + ", ".join(f"{n} {pct(c, len(auto_groups))}%" for n, c in fw[1:])
                + f". Від усіх вакансій {fw[0][0]} мають {pct(_skill_share(info, fw[0][0]), total)}%.",
                fw[0][1],
                len(auto_groups),
                "/stacks",
                "Фреймворк у тексті не означає, що ним користуються щодня.",
                base="вакансій з автоматизацією",
            )
        langs = Counter(lang for g in auto_groups for lang in LANGUAGES if lang in g["skills"]).most_common(3)
        if langs:
            add(
                "languages",
                f"{pct(langs[0][1], len(auto_groups))}%",
                f"вакансій, де просять автоматизацію, згадують {langs[0][0]}",
                "Далі: "
                + ", ".join(f"{n} {pct(c, len(auto_groups))}%" for n, c in langs[1:])
                + f". Від усіх вакансій {langs[0][0]} мають {pct(_skill_share(info, langs[0][0]), total)}%.",
                langs[0][1],
                len(auto_groups),
                "/stacks",
                base="вакансій з автоматизацією",
            )
    a = a or ai(rows)
    add(
        "ai",
        f"{a['uses_pct']}%",
        "усіх вакансій просять працювати з AI або тестувати його",
        f"Окремо в тестуванні софту {a['software']['pct']}% ({a['software']['n']} із {a['software']['of']}), "
        f"в оборонних, військових і hardware-вакансіях {a['other']['pct']}% ({a['other']['n']} із {a['other']['of']})."
        if a["software"]["of"] and a["other"]["of"]
        else "",
        a["uses"],
        total,
        "/ai",
        "Опис компанії зі словом «AI» сюди не входить.",
    )
    levels = skills_by_level(rows, top=400)
    lv = dict(levels["levels"])
    if lv.get("Senior", 0) >= MIN_LEVEL_N and lv.get("Junior", 0) >= MIN_LEVEL_N:
        si, ji = [n for n, _x in levels["levels"]].index("Senior"), [n for n, _x in levels["levels"]].index("Junior")
        best = max(
            (
                (r["cells"][si]["pct"] - r["cells"][ji]["pct"], r)
                for r in levels["rows"]
                if r["pct"] >= 10 * 100 / total
            ),
            key=lambda x: abs(x[0]),
            default=None,
        )
        if best:
            diff, r = best
            hi, lo = ("senior", "junior") if diff > 0 else ("junior", "senior")
            add(
                "level_gap",
                f"{abs(round(diff))} п.п.",
                f"найбільший розрив між senior і junior: {r['skill']}",
                f"{r['cells'][si]['pct']}% senior-вакансій проти {r['cells'][ji]['pct']}% junior-вакансій; частіше це просять від {hi}, ніж від {lo}.",
                None,  # a difference of two shares, not a share
                None,
                "/levels",
                "Рівень береться лише з назви.",
                basis=f"{lv['Senior']} senior- і {lv['Junior']} junior-вакансій",
            )
    known = total - levels["unlabelled"]  # a vacancy for two levels counts once
    if known >= MIN_GROUPS:
        asks = lambda *names: sum(1 for g in info.values() if g["levels"] & set(names))
        entry = asks("Trainee / Intern", "Junior")
        add(
            "entry",
            f"{pct(entry, known)}%",
            "вакансій із рівнем у назві розраховані на trainee чи junior",
            f"Senior чи lead: {pct(asks('Senior', 'Lead / Head'), known)}%. Рівень указано у {known} із {total} вакансій; від усіх "
            f"вакансій trainee та junior — {pct(entry, total)}%.",
            entry,
            known,
            "/levels",
            base="вакансій із рівнем у назві",
        )
    comp = competition(rows)
    fm = {x["name"]: x for x in comp["by_format"]}
    if (
        "Тільки віддалено" in fm
        and "Тільки офіс" in fm
        and min(fm["Тільки віддалено"]["n"], fm["Тільки офіс"]["n"]) >= 10
    ):
        r_, o_ = fm["Тільки віддалено"], fm["Тільки офіс"]
        ratio = round(r_["applications"] / o_["applications"], 1) if o_["applications"] else None
        if ratio:
            add(
                "remote",
                f"{ratio}×",
                "відгуків у віддалених вакансій Djinni порівняно з офісними",
                f"Медіана за 30 днів: {r_['applications']} проти {o_['applications']}. Djinni у своїй статистиці показує "
                "середнє по всій категорії, тож там числа інші.",
                None,  # a ratio of two medians, not a share
                None,
                "/competition",
                "Один знімок: зв'язок у даних не доводить причину.",
                basis=f"{r_['n']} віддалених і {o_['n']} офісних оголошень Djinni",
            )
    comps = companies(rows, 10**6)
    known_groups = sum(c["groups"] for c in comps)
    if known_groups >= total / 2 and len(comps) >= 5:
        top5 = sum(c["groups"] for c in comps[:5])
        add(
            "concentration",
            f"{pct(top5, known_groups)}%",
            "вакансій із відомою компанією належать п'ятьом роботодавцям",
            "Найбільші: " + ", ".join(f"{c['company']} ({c['groups']})" for c in comps[:5]) + ".",
            top5,
            known_groups,
            "/companies",
            "Назви компаній не зведені; агенції та компанії під NDA тут не рахуються.",
            base="вакансій із відомою компанією",
        )
    per_source = {s: len({r["group"] for r in rows if r["source"] == s}) for s in SOURCES}
    cross = sum(1 for g in info.values() if len(g["sources"]) > 1)
    if cross or len([n for n in per_source.values() if n]) > 1:
        add(
            "overlap",
            f"{pct(cross, total)}%",
            "вакансій є щонайменше на двох сайтах",
            "Частка вакансій на кожному сайті: "
            + ", ".join(f"{s} {pct(n, total)}%" for s, n in per_source.items() if n)
            + ".",
            cross,
            total,
            "/quality",
            "Дедуплікація консервативна, тож справжній перетин може бути вищим.",
        )
    sal = sum(1 for r in rows if r["salary"])
    add(
        "salary",
        f"{pct(sal, len(rows))}%",
        "оголошень містять зарплату в доларах",
        "На Djinni є лише рівень $–$$$$, а в robota.ua зарплата без валюти, тому ринкові зарплати з вакансій оцінювати рано.",
        sal,
        len(rows),
        "/salaries",
        base="оголошень",
    )
    dom = Counter(r["domain"] for r in rows if r["source"] == "djinni" and r["domain"])
    if sum(dom.values()) >= 20:
        top = dom.most_common(3)
        add(
            "domain",
            f"{pct(top[0][1], sum(dom.values()))}%",
            f"оголошень Djinni з указаною галуззю — {top[0][0]}",
            "Далі: "
            + ", ".join(f"{d} {pct(c, sum(dom.values()))}%" for d, c in top[1:])
            + f". Від усіх оголошень Djinni {top[0][0]} — {pct(top[0][1], sum(1 for r in rows if r['source'] == 'djinni'))}%.",
            top[0][1],
            sum(dom.values()),
            "/market",
            base="оголошень Djinni з указаною галуззю",
        )
    return out


def timeline(rows):
    """Per UTC day: listings first seen, and listings active (first seen on or before the day, last seen on or after)."""
    days = sorted({_utc(r[k]).date() for r in rows for k in ("first_seen", "last_seen")})
    if not days:
        return {"days": [], "first": [], "active": []}
    span, d = [], days[0]
    while d <= days[-1]:
        span.append(d)
        d = d.fromordinal(d.toordinal() + 1)
    first = {x: sum(1 for r in rows if _utc(r["first_seen"]).date() == x) for x in span}
    active = {x: sum(1 for r in rows if _utc(r["first_seen"]).date() <= x <= _utc(r["last_seen"]).date()) for x in span}
    return {
        "days": [x.isoformat() for x in span],
        "first": [first[x] for x in span],
        "active": [active[x] for x in span],
    }


WEEKS_NEEDED = 4


def skill_history(rows) -> dict:
    """{unit, days, total, ai, skills: {name: [count]}}: vacancies open in each finished week, or in each finished day
    until there are WEEKS_NEEDED such weeks. What came with a query added later is left out: it is wider coverage, and
    a line would show it as demand."""
    rows = [r for r in rows if not r.get("added")]
    out = {"unit": "day", "days": [], "total": [], "ai": [], "skills": {}}
    if not rows:
        return out
    day = timedelta(days=1)
    # the first and the last day were collected in part
    start = min(_utc(r["first_seen"]) for r in rows).date() + day
    end = max(_utc(r["last_seen"]) for r in rows).date() - day
    monday = start + day * (-start.weekday() % 7)
    weeks = [monday + 7 * day * k for k in range(((end - monday).days + 1) // 7)] if end > monday else []
    if len(weeks) >= WEEKS_NEEDED:
        spans, out["unit"] = [(w, w + 6 * day) for w in weeks], "week"
    else:
        spans = [(start + day * k,) * 2 for k in range((end - start).days + 1)]
    seen = [
        (
            min(_utc(r["first_seen"]) for r in g["rows"]).date(),
            max(_utc(r["last_seen"]) for r in g["rows"]).date(),
            set(g["skills"]),
            ai_at_work(g),
        )
        for g in group_info(rows).values()
    ]
    counts = []
    for a, b in spans:
        active = [(names, uses) for first, last, names, uses in seen if first <= b and last >= a]
        out["days"].append(a.isoformat())
        out["total"].append(len(active))
        out["ai"].append(sum(uses for _n, uses in active))
        counts.append(Counter(n for names, _u in active for n in names))
    out["skills"] = {n: [c[n] for c in counts] for n in sorted({n for c in counts for n in c})}
    return out


def history_lines(h, picked) -> dict:
    """Percent of open vacancies for a chart: {days, <key>: [...]}. A day with too few vacancies is a gap."""
    share = lambda counts: [pct(n, of) if of >= MIN_GROUPS else None for n, of in zip(counts, h["total"], strict=True)]
    return {"days": h["days"], **{k: share(counts) for k, counts in picked.items()}}


def salary_levels(rows):
    """Djinni's ordinal salary level ($ to $$$$) by listing, and the share of listings with a stated USD range."""
    lv = Counter(r["salary_level"] for r in rows if r["source"] == "djinni" and r["salary_level"])
    return sorted(table(lv, sum(lv.values()), 6), key=lambda x: x["name"])


# ---------------------------------------------------------------- one segment against the rest of the market
# key -> (label, values a group has). Attributes of one source (format, domain) are compared only among the groups
# that state them; a company or a source is compared with every other group.
AI_YES = "з AI"
SEGMENTS = {
    "level": ("Рівень", lambda g: g["levels"]),
    "company": ("Компанія", lambda g: [g["company"]] if g["company"] != "?" else []),
    "format": ("Формат роботи (Djinni, ATS)", lambda g: {r["work_format"] for r in g["rows"] if r["work_format"]}),
    "domain": ("Галузь (Djinni)", lambda g: {r["domain"] for r in g["rows"] if r["domain"]}),
    "source": ("Джерело", lambda g: g["sources"]),
    # only from titles: a role read out of the skills would "differ" in those very skills
    "role": ("Роль (з назви)", lambda g: {ROLE_NAMES[x] for r in g["rows"] for x in r["roles"]}),
    "deferment": ("Бронювання", lambda g: ["згадано" if any(r["deferment"] for r in g["rows"]) else "не згадано"]),
    "type": ("Тип компанії", lambda g: [COMPANY_TYPES[t]] if (t := group_type(g["rows"])) else []),
    "ai": ("AI у роботі", lambda g: [AI_YES if ai_at_work(g) else "без AI"]),
}


def segment_values(rows, by) -> list[tuple[str, int]]:
    """Values of one segment kind with their number of groups, biggest first."""
    key = SEGMENTS[by][1]
    return Counter(v for g in group_info(rows).values() for v in key(g)).most_common()


def beyond_chance(k1, n1, k2, n2) -> bool:
    """Whether two shares differ by more than sampling alone would (two-proportion z-test, 95%)."""
    if min(n1, n2) < MIN_LEVEL_N:
        return False
    p = (k1 + k2) / (n1 + n2)
    se = sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    return se > 0 and abs(k1 / n1 - k2 / n2) > 1.96 * se


def compare(rows, by, value, limit=12) -> dict:
    """Skill shares inside a segment against the rest, largest differences first."""
    key = SEGMENTS[by][1]
    here, rest = [], []
    for g in group_info(rows).values():
        values = key(g)
        if value in values:
            here.append(g)
        elif values or by in ("company", "source"):
            rest.append(g)
    mine = Counter(n for g in here for n in g["skills"])
    other = Counter(n for g in rest for n in g["skills"])
    category = {n: v[0] for g in here + rest for n, v in g["skills"].items()}
    out = []
    for name in mine.keys() | other.keys():
        k1, k2 = mine[name], other[name]
        # one mention inside the segment, or a skill that is rare on both sides, says nothing
        if k1 < 2 and pct(k2, len(rest)) < 15:
            continue
        a, b = pct(k1, len(here)), pct(k2, len(rest))
        out.append(
            {
                "skill": name,
                "category": category[name],
                "n": k1,
                "here": a,
                "rest": b,
                "diff": round(a - b, 1),
                "sure": beyond_chance(k1, len(here), k2, len(rest)),
            }
        )
    out.sort(key=lambda x: (-x["diff"], x["skill"]))
    levels = [
        {
            "level": lv,
            "here": pct(sum(1 for g in here if lv in g["levels"]), len(here)),
            "rest": pct(sum(1 for g in rest if lv in g["levels"]), len(rest)),
        }
        for lv in LEVEL_NAMES.values()
    ]
    return {
        "n": len(here),
        "rest_n": len(rest),
        "small": min(len(here), len(rest)) < MIN_LEVEL_N,
        "more": [x for x in out if x["diff"] > 0][:limit],
        "less": [x for x in reversed(out) if x["diff"] < 0][:limit],
        "levels": levels if by != "level" else [],
        "listings": sorted((r for g in here for r in g["rows"]), key=lambda r: (r["title"], r["id"])),
    }


# ---------------------------------------------------------------- flat shapes for spreadsheets and BI tools
def vacancies(rows) -> list[dict]:
    """One row per vacancy (duplicate group), its listings merged."""
    out, info = [], group_info(rows)
    for gid, g in by_group(rows).items():
        g = sorted(g, key=lambda r: _utc(r["first_seen"]))
        first = lambda key, g=g: next((r[key] for r in g if r[key] not in (None, "", "?")), None)
        salary = first("salary") or (None, None)
        salary_uah = first("salary_uah") or (None, None)
        roles, where = roles_of(info[gid])
        by_demand = defaultdict(list)
        for name, (_cat, parts) in sorted(info[gid]["skills"].items()):
            by_demand[demand(parts)].append(name)
        out.append(
            {
                "role": sorted(roles),
                "role_source": where,
                "required_skills": by_demand["required"],
                "nice_skills": by_demand["nice"],
                "group_id": gid,
                "title": g[0]["title"],
                "company": first("company"),
                "levels": sorted({lv for r in g for lv in r["levels"]}),
                "place": first("place"),
                "remote": any(r["remote"] for r in g),
                "salary": salary,
                "salary_uah": salary_uah,
                "deferment": any(r["deferment"] for r in g),
                "sources": sorted({r["source"] for r in g}),
                "listings": len(g),
                "first_seen": g[0]["first_seen"],
                "last_seen": max((r["last_seen"] for r in g), key=_utc),
                "views": first("views"),
                "applications": first("applications"),
                "skills": sorted({n for r in g for n in r["skills"]}),
                "url": first("url"),
                "published": min((r["published"] for r in g if r["published"]), key=_utc, default=None),
                "company_type": group_type(g),
                "deftech": any(r["deftech"] for r in g),
            }
        )
    return out


def skill_trend(rows) -> list[tuple]:
    """(day, skill, vacancies mentioning it, vacancies active that day, percent) for every day of the data."""
    days = timeline(rows)["days"]
    spans = [
        (
            min(_utc(r["first_seen"]) for r in g).date().isoformat(),
            max(_utc(r["last_seen"]) for r in g).date().isoformat(),
            {n for r in g for n in r["skills"]},
        )
        for g in by_group(rows).values()
    ]
    out = []
    for day in days:
        active = [skills for first, last, skills in spans if first <= day <= last]
        counts = Counter(n for skills in active for n in skills)
        out += [(day, name, n, len(active), pct(n, len(active))) for name, n in sorted(counts.items())]
    return out
