"""CSV export of the stored data for a period. The period is in UTC: `from` is 00:00 of that day, `to` is inclusive.

Listing-level datasets cover listings ACTIVE in the period (first seen before its end, last seen on or after its
start); raw_items, observations and query_runs are filtered by their own timestamps. Texts were redacted of e-mails and
phone numbers when stored; this is still the raw layer of a third-party site: keep it for your own analysis.
"""

import csv
import io
import itertools
import json
import os
import zipfile
from datetime import UTC, date, datetime, timedelta

from corpus_ui import data, guide, stats, trends

SOURCES = ("dou", "djinni", "robota", "ats")
_cursor_ids = itertools.count()
_FORMULA = ("=", "+", "-", "@")
_LATEST_DICT = "(select dict_version from skill_dictionary_versions order by loaded_at desc limit 1)"
_ACTIVE = (
    "l.first_seen_at < %(to)s and l.last_seen_at >= %(frm)s and (%(src)s::text[] is null "
    "or l.source = any(%(src)s::text[]))"
)


def parse_period(frm: str | None, to: str | None):
    """-> (start, end_exclusive) as aware UTC datetimes, either may be None. Raises ValueError on a bad date."""
    start = datetime.fromisoformat(frm).replace(tzinfo=UTC) if frm else None
    end = (datetime.fromisoformat(to).replace(tzinfo=UTC) + timedelta(days=1)) if to else None
    if start and end and start >= end:
        raise ValueError("period start is after its end")
    return start, end


def cell(value, comma=False):
    """One CSV cell. Text starting with = + - @ gets a leading apostrophe so a spreadsheet does not run it as a formula."""
    if comma and isinstance(value, float):
        return str(value).replace(".", ",")
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, list | tuple | set | frozenset):
        return "; ".join(str(v) for v in value)
    if isinstance(value, dict):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str) and value.startswith(_FORMULA):
        return "'" + value
    return value


def csv_chunks(columns, rows, size=65536, excel=False):
    """The CSV as byte chunks of about `size` characters, so a large export never sits in memory whole.

    `excel` is for a spreadsheet set to a Ukrainian locale: semicolons between cells, commas in decimals."""
    out = io.StringIO()
    out.write("﻿")  # BOM: spreadsheets otherwise read UTF-8 Ukrainian text as Latin-1
    w = csv.writer(out, delimiter=";" if excel else ",")
    w.writerow(columns)
    for row in rows:
        w.writerow([cell(v, excel) for v in row])
        if out.tell() >= size:
            yield out.getvalue().encode("utf-8")
            out.seek(0)
            out.truncate()
    yield out.getvalue().encode("utf-8")


def to_csv(columns, rows, excel=False) -> bytes:
    return b"".join(csv_chunks(columns, rows, excel=excel))


def _sql(conn, query, start, end, sources, stream=False):
    params = {"frm": start, "to": end or datetime(9999, 1, 1, tzinfo=UTC), "src": list(sources) if sources else None}
    if not stream:
        cur = conn.execute(query, params)
        return [d.name for d in cur.description], cur.fetchall()
    cur = conn.cursor(
        name=f"export_{next(_cursor_ids)}"
    )  # server-side cursor: rows arrive in batches, memory stays flat
    cur.itersize = 500
    cur.execute(query, params)
    return [d.name for d in cur.description], _drain(cur)


def _drain(cur):
    try:
        yield from cur
    finally:
        cur.close()


def listings(conn, rows, start, end, sources):
    cols = COLUMN_NAMES["listings"]
    names = {0: "trainee", 1: "junior", 2: "middle", 3: "senior", 4: "lead"}
    out = []
    now = datetime.now(UTC)
    shared = stats.group_values(rows)
    for r in stats.filter_period(rows, start, end):
        if sources and r["source"] not in sources:
            continue
        sal = r["salary"] or (None, None)
        uah = r["salary_uah"] or (None, None)
        out.append(
            (
                r["source"],
                r["id"],
                r["url"],
                r["title"],
                r["company"],
                r["group"],
                r["first_seen"],
                r["last_seen"],
                r["published"],
                r["source_date_raw"],
                [names[x] for x in r["levels"]],
                r["roles"],
                sal[0],
                sal[1],
                r["place"],
                r["remote"],
                r["work_format"],
                r["domain"],
                r["experience"],
                r["english"],
                r["views"],
                r["applications"],
                r["window"],
                r["salary_level"],
                len(r["skills"]),
                sorted(r["skills"]),
                r["qa_like"],
                r["text_source"],
                r["analysed"],
                stats.age_days(r["published"], now),
                r["republished"],
                r["per_day"],
                *uah,
                r["deferment"],
                *(sorted(shared.get(r["group"], {}).get(field, {})) for field in stats.SHARED_FACTS),
                r["company_type"],
                r["english_text"],
                r["experience_text"],
                r["level_by_experience"],
                r["deftech"] or None,
            )
        )
    return cols, out


_SKILLS_SQL = (
    "select l.source, l.external_id, g.group_id, l.title, l.first_seen_at, l.last_seen_at, s.name as skill, "
    "s.category, v.section, "
    "v.mentions, v.evidence, v.dict_version from vacancy_skills v join skills s using (skill_id) "
    "join listings l on l.source = v.source and l.external_id = v.external_id and l.current_hash = v.content_hash "
    "left join vacancy_match_groups g on g.source = l.source and g.external_id = l.external_id "
    "and g.match_run_id = (select match_run_id from vacancy_match_latest) "
    f"where v.dict_version = {_LATEST_DICT} and {_ACTIVE} order by l.source, l.external_id, s.name, v.section"
)
_SKILLS_PUBLIC_SQL = _SKILLS_SQL.replace("v.mentions, v.evidence, ", "v.mentions, ")
_RAW_SQL = (
    "select r.source, r.external_id, l.title, r.fetched_at, r.run_id, r.query_id, r.content_hash, r.raw_payload_hash, "
    "r.redaction_version, r.redaction_count, r.payload from raw_items r "
    "join listings l on l.source = r.source and l.external_id = r.external_id "
    "where r.fetched_at >= %(frm)s and r.fetched_at < %(to)s and (%(src)s::text[] is null or r.source = any(%(src)s::text[])) "
    "order by r.source, r.external_id, r.fetched_at"
)
_RAW_PUBLIC_SQL = _RAW_SQL.replace(", r.payload from", " from")
_OBS_SQL = (
    "select o.source, o.external_id, l.title, o.observed_at, o.run_id, o.query_id, o.views_raw, o.views, o.applications_raw, "
    "o.applications, o.applications_window_days, o.salary_level, o.source_updated_raw, o.payload::text as payload "
    "from vacancy_metric_observations o join listings l on l.source = o.source and l.external_id = o.external_id "
    "where o.observed_at >= %(frm)s and o.observed_at < %(to)s and (%(src)s::text[] is null or o.source = any(%(src)s::text[])) "
    "order by o.source, o.external_id, o.observed_at"
)
_GROUPS_SQL = (
    "select g.match_run_id, g.group_id, g.source, g.external_id, l.title, l.first_seen_at, l.last_seen_at "
    "from vacancy_match_groups g join listings l on l.source = g.source and l.external_id = g.external_id "
    f"where g.match_run_id = (select match_run_id from vacancy_match_latest) and {_ACTIVE} "
    "order by g.group_id, g.source, g.external_id"
)
_RUNS_SQL = (
    "select q.run_id, q.query_id, sq.source, q.requested_at, q.http_status, q.response_count, q.source_limit, "
    "q.is_saturated, q.coverage_status, q.error from query_runs q join source_queries sq using (query_id) "
    "where q.requested_at >= %(frm)s and q.requested_at < %(to)s and (%(src)s::text[] is null or sq.source = any(%(src)s::text[])) "
    "order by q.requested_at, q.id"
)
_MARKET_SQL = (
    "select source, category as market_category, slice as market_slice, metric, period, value as figure, observed_at "
    "from market_series where period >= %(frm)s and period < %(to)s and (%(src)s::text[] is null or source = any(%(src)s::text[])) "
    "order by source, category, slice, metric, period"
)

# name -> (title, what is inside, SQL; None = built from the loaded corpus in Python)
DATASETS = {
    "listings": (
        "Оголошення",
        (
            "Один рядок на оголошення, активне в періоді: компанія, група дедуплікації, рівень і роль з назви, зарплата в $, "
            "формат, домен, останні перегляди й відгуки, список навичок."
        ),
        None,
    ),
    "skills": (
        "Навички (довгий формат)",
        "Один рядок на оголошення × навичка × розділ тексту, із категорією, кількістю згадок і контекстом. Поточна версія словника.",
        _SKILLS_SQL,
    ),
    "raw_items": (
        "Сирі тексти (усі версії)",
        (
            "Усі збережені версії записів джерела: сирий XML або JSON (з видаленими email і телефонами), хеші, запуск, запит. "
            "Фільтр за часом збирання."
        ),
        _RAW_SQL,
    ),
    "observations": (
        "Метрики за запуск",
        (
            "Перегляди, відгуки (з форматом «за N днів»), рівень зарплати й дата robota на момент кожного запуску. "
            "Фільтр за часом спостереження."
        ),
        _OBS_SQL,
    ),
    "groups": (
        "Групи дедуплікації",
        "Оголошення з номером групи останнього запуску дедуплікації (канонічна вакансія, а не доведена кількість позицій).",
        _GROUPS_SQL,
    ),
    "query_runs": (
        "Покриття збору",
        "Кожен запит до джерела: статус, кількість записів, чи досягнуто ліміт, покриття. Для оцінки повноти даних за період.",
        _RUNS_SQL,
    ),
    "market_series": (
        "Ринок за місяцями",
        (
            "Місячні показники всього ринку зі статистики DOU і Djinni: вакансії, відгуки, зарплати за категоріями й "
            "досвідом. Фільтр за місяцем показника."
        ),
        _MARKET_SQL,
    ),
}


# the columns of each raw dataset, for the data dictionary on the guide page (no database needed to show it)
_LISTING_KEY = ["source", "external_id", "title"]
COLUMN_NAMES = {
    "listings": [
        "source",
        "external_id",
        "url",
        "title",
        "company",
        "group_id",
        "first_seen_at",
        "last_seen_at",
        "published_at",
        "source_date_raw",
        "levels",
        "roles",
        "salary_usd_min",
        "salary_usd_max",
        "place",
        "remote",
        "work_format",
        "domain",
        "experience",
        "english",
        "views",
        "applications",
        "applications_window_days",
        "salary_level",
        "skill_count",
        "skills",
        "qa_like",
        "text_source",
        "analysed",
        "age_days",
        "republished",
        "applications_per_day",
        "salary_uah_min",
        "salary_uah_max",
        "deferment",
        "group_work_format",
        "group_experience",
        "group_english",
        "group_domain",
        "company_type",
        "english_from_text",
        "experience_years_from_text",
        "level_from_experience",
        "deftech",
    ],
    "skills": [
        "source",
        "external_id",
        "group_id",
        "title",
        "first_seen_at",
        "last_seen_at",
        "skill",
        "category",
        "section",
        "mentions",
        "evidence",
        "dict_version",
    ],
    "raw_items": [
        *_LISTING_KEY,
        "fetched_at",
        "run_id",
        "query_id",
        "content_hash",
        "raw_payload_hash",
        "redaction_version",
        "redaction_count",
        "payload",
    ],
    "observations": [
        *_LISTING_KEY,
        "observed_at",
        "run_id",
        "query_id",
        "views_raw",
        "views",
        "applications_raw",
        "applications",
        "applications_window_days",
        "salary_level",
        "source_updated_raw",
        "payload",
    ],
    "groups": ["match_run_id", "group_id", "source", "external_id", "title", "first_seen_at", "last_seen_at"],
    "query_runs": [
        "run_id",
        "query_id",
        "source",
        "requested_at",
        "http_status",
        "response_count",
        "source_limit",
        "is_saturated",
        "coverage_status",
        "error",
    ],
    "market_series": ["source", "market_category", "market_slice", "metric", "period", "figure", "observed_at"],
}


def datasets():
    """The registry for this deployment. The public site (Vercel) does not republish vacancy descriptions: its raw
    versions carry ids, hashes and times only. Run the app locally, with your own DATABASE_URL, for the full texts."""
    if not os.environ.get("VERCEL"):
        return DATASETS
    skills_about = "Один рядок на оголошення × навичка × розділ тексту, із категорією та кількістю згадок. Поточна версія словника."
    about = (
        "Усі збережені версії оголошень: хеші, запуск, запит і час збирання. Тексти вакансій публічний сайт не "
        "віддає, вони є на сайті джерела."
    )
    return {
        **DATASETS,
        "skills": (DATASETS["skills"][0], skills_about, _SKILLS_PUBLIC_SQL),
        "raw_items": ("Версії оголошень (без текстів)", about, _RAW_PUBLIC_SQL),
    }


def dataset(conn, name, corpus_rows, start, end, sources, qa_keys=None, stream=False):
    """-> (columns, rows). `qa_keys` (a set of (source, external_id)) restricts listing-keyed datasets to the QA-like scope.
    With `stream` the rows are a lazy iterator over a server-side cursor; the caller must stay inside the transaction."""
    start = start or datetime(1970, 1, 1, tzinfo=UTC)
    if name == "market_series" and not data.has_market(conn):
        return COLUMN_NAMES[name], iter(()) if stream else []
    if name == "listings":
        cols, rows = listings(conn, corpus_rows, start, end, sources)
        keyed = cols.index("source"), cols.index("external_id")
    else:
        cols, rows = _sql(conn, datasets()[name][2], start, end, sources, stream)
        keyed = (cols.index("source"), cols.index("external_id")) if "external_id" in cols else None
    if qa_keys is not None and keyed:
        pick = (r for r in rows if (r[keyed[0]], r[keyed[1]]) in qa_keys)
        rows = pick if stream else list(pick)
    return cols, rows


def count(conn, name, corpus_rows, start, end, sources, qa_keys=None):
    """Rows of a dataset without pulling its texts: SQL datasets keyed by listing send only (source, external_id)."""
    query = datasets()[name][2]
    if query is None or (name == "market_series" and not data.has_market(conn)):
        return len(dataset(conn, name, corpus_rows, start, end, sources, qa_keys)[1])
    start = start or datetime(1970, 1, 1, tzinfo=UTC)
    if "external_id" not in query:
        return _sql(conn, f"select count(*) as n from ({query}) q", start, end, sources)[1][0][0]
    rows = _sql(conn, f"select source, external_id from ({query}) q", start, end, sources)[1]
    return sum(1 for s, e in rows if qa_keys is None or (s, e) in qa_keys)


# ------------------------------------------------- the tables shown on the analytics pages, one CSV each
def _skills_table(rows):
    t = stats.skill_table(rows)
    cols = ["skill", "category", "groups", "pct_of_groups", *stats.SOURCES, "required", "nice_to_have", "unclear"]
    return cols, [
        (
            r["skill"],
            r["category"],
            r["groups"],
            r["pct"],
            *(r["by_source"].get(s, 0) for s in stats.SOURCES),
            r["required"],
            r["nice"],
            r["unclear"],
        )
        for r in t["rows"]
    ]


def _levels_table(rows):
    t = stats.skills_by_level(rows, top=10**6)
    cols = ["skill", "category", "pct_all", *(f"{name}_{k}" for name, _n in t["levels"] for k in ("groups", "pct"))]
    return cols, [
        (r["skill"], r["category"], r["pct"], *(v for c in r["cells"] for v in (c["n"], c["pct"]))) for r in t["rows"]
    ]


def _stack_matrix(rows):
    s = stats.stacks(rows)
    return (
        ["framework", "groups_with_automation", *s["languages"]],
        [(m["framework"], m["total"], *m["cells"]) for m in s["matrix"]],
    )


def _stack_languages(rows):
    split = stats.stacks(rows)["language_split"]
    cols = ["framework", "groups_with_automation", *stats.LANGUAGE_BUCKETS]
    return cols, [tuple(x[k] for k in ("framework", "total", *stats.LANGUAGE_BUCKETS)) for x in split]


def _skill_pairs(rows):
    return ["pair", "groups", "pct_of_groups"], [(p["pair"], p["n"], p["pct"]) for p in stats.stacks(rows)["pairs"]]


def _ai_table(rows):
    """Every share of the AI page in one long table."""
    a = stats.ai(rows)
    out = [("role", r["key"], r["n"], a["total"], r["pct"]) for r in a["roles"]]
    out.append(("at_work", "all", a["uses"], a["total"], a["uses_pct"]))
    out += [("at_work", x["name"], x["n"], x["of"], x["pct"]) for x in (a["software"], a["other"])]
    for dim in ("levels", "by_type", "by_source", "by_domain"):
        out += [(dim.removeprefix("by_"), x["name"], x["n"], x["of"], x["pct"]) for x in a[dim]]
    return ["dimension", "name", "numerator", "denominator", "pct"], out


def _ai_levels(rows):
    return ["level", "groups", "pct_with_ai"], [(x["name"], x["of"], x["pct"]) for x in stats.ai(rows)["levels"]]


def _ai_profile(rows):
    cols = ["skill", "groups", "pct_with_ai", "pct_without_ai", "pct_without_ai_same_size"]
    return cols, [(x["skill"], x["n"], x["here"], x["rest"], x["same"]) for x in stats.ai(rows)["profile"]]


def _market_year(_rows, series=()):
    cols = ["market_category", "vacancies_now", "vacancies_year_ago", "pct_change"]
    cols += ["applications_per_vacancy", "applications_per_vacancy_year_ago", "months_now", "months_year_ago"]
    if not (y := trends.year(series)):
        return cols, []
    months = ["; ".join(m[:7] for m in y[k]) for k in ("now", "before")]
    whole = [
        (f"{who}: {part}", x["now"], x["before"], x["pct"], None, None, *months)
        for who, split in (("*", y["market"]), (trends.QA, y["qa"]))
        for part, x in (("all", split["all"]), ("defence", split["defence"]), ("without defence", split["rest"]))
    ]
    whole += [(f"QA: {x['name']}", x["now"], x["before"], x["pct"], None, None, *months) for x in y["experience"]]
    for who, r in (("*", y["remote"]["market"]), (trends.QA, y["remote"]["qa"])):
        for part, x in (("remote", r["all"]), ("remote without defence", r["rest"])) if r else ():
            whole.append((f"{who}: {part}", x["now"], x["before"], x["pct"], None, None, *months))
    return cols, whole + [
        (c["category"], c["now"], c["before"], c["pct"], c["applications"], c["applications_before"], *months)
        for c in y["categories"]
    ]


def _qa_fit(_rows, series=()):
    cols = ["market_category", "dimension", "name", "candidates_now", "vacancies_per_month", "applications_per_vacancy"]
    return cols, [
        (fit["name"], dim, x["name"], x["candidates"], x["vacancies"], x["applications"])
        for fit in trends.qa_fit(series)
        for dim in ("years", "formats")
        for x in fit[dim]
    ]


def _candidates(_rows, series=()):
    keys = (
        "day",
        "name",
        "candidates",
        "vacancies",
        "per_vacancy",
        "applications",
        "low",
        "high",
        "hired",
        "want_low",
        "want_high",
    )
    cols = [
        "day",
        "market_category",
        "candidates_now",
        "vacancies_now",
        "candidates_per_vacancy",
    ]
    cols += ["applications_per_vacancy", "offered_salary_low", "offered_salary_high", "hired_salary_median"]
    cols += ["expected_salary_low", "expected_salary_high"]
    return cols, [tuple(b[k] for k in keys) for b in trends.balance(series)]


def _companies_table(rows):
    return (
        [
            "company",
            "groups",
            "listings",
            "sources",
            "domain",
            "levels",
            "top_skills",
            "median_views",
            "company_type",
            "deftech",
        ],
        [
            (
                c["company"],
                c["groups"],
                c["listings"],
                c["sources"],
                c["domain"],
                c["levels"],
                c["top"],
                c["views"],
                c["type"],
                c["deftech"] or None,  # empty, not false: unknown is not "no"
            )
            for c in stats.companies(rows, 10**6)
        ],
    )


def _competition_table(rows):
    c = stats.competition(rows)
    out = [("all", "all", *(c["all"][k] for k in ("n", "views", "applications", "per100")))] if c["all"] else []
    for dim in ("by_level", "by_format", "by_domain"):
        out += [(dim[3:], x["name"], x["n"], x["views"], x["applications"], x["per100"]) for x in c[dim]]
    return [
        "dimension",
        "name",
        "listings",
        "median_views",
        "median_applications_30d",
        "applications_per_100_views",
    ], out


def _market_table(rows):
    m = stats.market(rows)
    out = []
    for dim in ("levels", "roles", "companies", "work_format", "domain", "experience", "english"):
        out += [(dim, x["name"], x["n"], x["pct"]) for x in m[dim]]
    out += [("role", x["name"], x["n"], x["pct"]) for x in m["role"]["rows"]]
    return ["dimension", "name", "count", "pct"], out


def _quality_table(rows):
    q = stats.quality(rows)
    return (
        [
            "source",
            "listings",
            "pct_company",
            "pct_level",
            "pct_salary",
            "pct_skills",
            "avg_skills",
            "first_seen",
            "last_seen",
        ],
        [
            (
                s["source"],
                s["n"],
                s["company"],
                s["level"],
                s["salary"],
                s["skills"],
                s["avg_skills"],
                s["first_seen"],
                s["last_seen"],
            )
            for s in q["per_source"]
        ],
    )


def _insights_table(rows, series=()):
    return (
        ["key", "value", "label", "text", "numerator", "denominator", "caveat", "basis", "source_of_data"],
        [
            (i["key"], i["value"], i["label"], i["text"], i["n"], i["of"], i["caveat"], i["basis"], i["source"])
            for i in insights(rows, series)
        ],
    )


def _vacancies_table(rows):
    names = {0: "trainee", 1: "junior", 2: "middle", 3: "senior", 4: "lead"}
    cols = [
        "group_id",
        "title",
        "company",
        "levels",
        "place",
        "remote",
        "salary_usd_min",
        "salary_usd_max",
        "sources",
        "listings",
        "first_seen",
        "last_seen",
        "views",
        "applications",
        "skill_count",
        "skills",
        "url",
        "published_at",
        "company_type",
        "deftech",
        "role",
        "role_source",
        "required_skills",
        "nice_skills",
        "salary_uah_min",
        "salary_uah_max",
        "deferment",
    ]
    return cols, [
        (
            v["group_id"],
            v["title"],
            v["company"],
            [names[x] for x in v["levels"]],
            v["place"],
            v["remote"],
            *v["salary"],
            v["sources"],
            v["listings"],
            v["first_seen"],
            v["last_seen"],
            v["views"],
            v["applications"],
            len(v["skills"]),
            v["skills"],
            v["url"],
            v["published"],
            v["company_type"],
            v["deftech"] or None,
            v["role"],
            v["role_source"],
            v["required_skills"],
            v["nice_skills"],
            *v["salary_uah"],
            v["deferment"],
        )
        for v in stats.vacancies(rows)
    ]


def _timeline_table(rows):
    t = stats.timeline(rows)
    return ["day", "new_listings", "active_listings"], list(zip(t["days"], t["first"], t["active"], strict=True))


def _skill_trend_table(rows):
    return ["day", "skill", "groups", "active_groups", "pct_of_groups"], stats.skill_trend(rows)


def _skill_history_table(rows):
    h = stats.skill_history(rows)
    out = []
    for name, counts in {"AI at work": h["ai"], **h["skills"]}.items():
        out += [
            (day, h["unit"], name, n, of, stats.pct(n, of))
            for day, n, of in zip(h["days"], counts, h["total"], strict=True)
        ]
    return ["period_start", "unit", "skill", "groups", "active_groups", "pct_of_groups"], out


def insights(rows, series=(), ai=None) -> list[dict]:
    """`ai` is stats.ai(rows) when the caller has it already. Findings of the dashboard, its CSV and the PDF report: the corpus first, then the whole market and AI."""
    market = {f["key"]: f for f in trends.findings(series)}
    first = [f for key, f in market.items() if key == "qa_year"]
    ai = ai or stats.ai(rows)
    found = stats.insights(rows, first, ai)
    if not found:
        return found
    return found + [f for key, f in market.items() if key != "qa_year"] + stats.ai_findings(rows, ai)


TABLE_ABOUT = {
    "vacancies": "Один рядок на вакансію без дублів: компанія, рівні, місто, зарплата, навички. Найзручніше для зведених таблиць.",
    "skill_trend": "День × навичка: у скількох активних вакансіях вона була. Для графіків динаміки.",
    "skill_history": "Навички в часі без джерел, доданих пізніше: за повними днями, а щойно їх набереться 4 — за повними тижнями. Для порівняння в часі беріть цю таблицю, а не skill_trend.",
    "timeline": "Нові та активні оголошення за днями.",
    "insights": "Висновки про вакансії, ринок і AI. Коли value — зміна за рік (зі знаком), numerator і denominator — вакансій тепер і рік тому.",
    "skills": "Навички та частка вакансій: за сайтами, а також скільки вакансій їх вимагає і скільки називає плюсом.",
    "levels": "Навичка × рівень.",
    "stack_matrix": "Фреймворк × мова серед вакансій з автоматизацією.",
    "stack_languages": "Фреймворк: лише JS/TS, лише Python, обидві, інша мова, жодної. Без перетинів.",
    "skill_pairs": "Найчастіші пари навичок.",
    "ai": "Що означає AI у вакансіях (робота з ним, тестування, перевірка) і частки за типом компанії, галуззю, сайтом. Рівні (levels) — лише тестування софту; at_work: all = software + other.",
    "ai_levels": "Частка вакансій з AI за рівнями, лише тестування софту.",
    "ai_profile": "Навички, які з AI просять частіше чи рідше, ніж у вакансіях без AI з таким самим обсягом вимог.",
    "market_year": "DOU: категорії за рік, QA за досвідом, віддалена робота, ринок з оборонними компаніями й без. Період сторінки не впливає.",
    "candidates": "Djinni: кандидатів на вакансію, відгуки, зарплати й очікування за категоріями. Період сторінки не впливає.",
    "qa_fit": "Djinni, QA Manual, QA Automation і QA Hardware: кандидати, вакансії й відгуки за досвідом і форматом роботи.",
    "companies": "Роботодавці (без агенцій і NDA): тип, кількість вакансій і головні навички.",
    "competition": "Перегляди й відгуки Djinni за зрізами.",
    "market": "Рівні, ролі (roles — з назви, role — з назви або тексту), компанії та поля Djinni.",
    "quality": "Повнота даних за джерелами.",
}

TABLES = {
    "vacancies": _vacancies_table,
    "skill_trend": _skill_trend_table,
    "skill_history": _skill_history_table,
    "timeline": _timeline_table,
    "insights": _insights_table,
    "skills": _skills_table,
    "levels": _levels_table,
    "stack_matrix": _stack_matrix,
    "stack_languages": _stack_languages,
    "skill_pairs": _skill_pairs,
    "ai": _ai_table,
    "ai_levels": _ai_levels,
    "ai_profile": _ai_profile,
    "market_year": _market_year,
    "candidates": _candidates,
    "qa_fit": _qa_fit,
    "companies": _companies_table,
    "competition": _competition_table,
    "market": _market_table,
    "quality": _quality_table,
}


_WITH_MARKET = {"insights", "market_year", "candidates", "qa_fit"}


def table(name, rows, series=()):
    """-> (columns, rows) of one analytics table; some also need data.market_series()."""
    return TABLES[name](rows, series) if name in _WITH_MARKET else TABLES[name](rows)


class _Sink(io.RawIOBase):
    """A write-only buffer that cannot seek: ZipFile then writes entries as a stream (with data descriptors), and the
    caller hands out whatever was written so far."""

    def __init__(self):
        self.parts, self.pos = [], 0

    def writable(self):
        return True

    def write(self, b):
        self.parts.append(bytes(b))
        self.pos += len(b)
        return len(b)

    def tell(self):
        return self.pos

    def drain(self):
        data, self.parts = b"".join(self.parts), []
        return data


def _counted(rows, counts, key):
    for r in rows:
        counts[key] += 1
        yield r


def bundle(conn, corpus_rows, start, end, sources, qa_keys, meta, series=()):
    """Everything for the period as one zip, produced as byte chunks: the raw datasets (read through server-side
    cursors), the analytics tables and a README with the row counts."""
    scoped = [
        r
        for r in stats.filter_period(corpus_rows, start, end)
        if (not sources or r["source"] in sources) and (qa_keys is None or (r["source"], r["id"]) in qa_keys)
    ]
    sink, counts = _Sink(), {}
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_DEFLATED) as z:
        for name in DATASETS:
            cols, rows = dataset(conn, name, corpus_rows, start, end, sources, qa_keys, stream=True)
            counts[key := f"raw/{name}.csv"] = 0
            with z.open(key, "w") as f:
                for chunk in csv_chunks(cols, _counted(rows, counts, key)):
                    f.write(chunk)
                    if data := sink.drain():
                        yield data
        for name in TABLES:
            cols, rows = table(name, scoped, series)
            counts[f"analytics/{name}.csv"] = len(rows)
            z.writestr(f"analytics/{name}.csv", to_csv(cols, rows))
        z.writestr("data_dictionary.csv", to_csv(["column", "meaning"], guide.COLUMNS.items()))
        z.writestr("README.txt", readme(meta, counts))
    yield sink.drain()


def readme(meta, counts):
    lines = [
        "QA SKILLS: вивантаження даних",
        f"Сформовано: {meta['generated']}",
        f"Період (UTC): {meta['period']}",
        f"Вибірка: {meta['scope']}; джерела: {meta['sources']}",
        f"Словник навичок: {meta['dict']}; дедуплікація: {meta['dedup']}",
        "",
        "raw/ — сирі набори з бази (оголошення, навички з доказами, тексти, метрики, групи дедуплікації, покриття збору).",
        "analytics/ — таблиці зі сторінок сайту за той самий період і вибірку.",
        "data_dictionary.csv — що означає кожне поле.",
        "",
        "Примітки:",
        "- Оголошення «в періоді» — активні: вперше побачені до кінця періоду й востаннє після його початку.",
        "- Перегляди й відгуки — останні значення, а не значення за період. Відгуки Djinni «за 30 днів» і «за весь час» різні величини.",
        "- Група дедуплікації — одна канонічна вакансія між джерелами; правила консервативні.",
        "- Навички знайдено словником без LLM; частка згадок у тексті не дорівнює доведеній вимозі.",
        "- Сирі тексти очищено від email і телефонів, але це чужий контент: для власного аналізу.",
        "",
        "Рядків у файлах:",
    ]
    return "\n".join(lines + [f"  {k}: {v}" for k, v in counts.items()]) + "\n"
