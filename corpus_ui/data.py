"""Loads the corpus from Postgres into plain dicts (one per listing) for the pages; aggregation lives in stats.py."""

import html
import re
from collections import Counter
from datetime import UTC, datetime

from collector import dedup, storage
from collector.skills import choose_text
from corpus_ui import ai_role, stats

QA_TITLE = re.compile(r"\bqa\b|\baqa\b|\bqc\b|sdet|quality|test|тест|якост|перевір", re.IGNORECASE)
# titles that are clearly about software testing; enough on their own when the text is only a 250-char snippet
STRONG_QA_TITLE = re.compile(
    r"\bq[ac]\b|\baqa\b|sdet|quality assurance|software test|tester|test engineer|test automation", re.IGNORECASE
)
# robota.ua carries the platform's own dummy postings ("Junior for test3"); they stay stored but are not vacancies
DUMMY_TITLE = re.compile(r"\bfor test\d+\b", re.IGNORECASE)
# queries added after the corpus began: the jump in counts on that day is wider coverage, not the market
ADDED_QUERIES = {
    "djinni%:qa-hardware%": "категорія Djinni «QA Hardware / Embedded»",
    "ats:%": "відкритий набір вакансій із кар'єрних систем роботодавців (ATS)",
}
_USD = re.compile(r"\$\s?(\d[\d\s,]*)(?:\s*[–-]\s*\$?\s*(\d[\d\s,]*))?")


def usd_range(text: str | None):
    """'$800–1100' or '$2500' in a title/salary string -> (low, high); None when absent. Only dollars are read."""
    m = _USD.search(text or "")
    if not m:
        return None
    lo = int(re.sub(r"\D", "", m.group(1)))
    hi = int(re.sub(r"\D", "", m.group(2))) if m.group(2) else lo
    return (lo, hi) if 100 <= lo <= hi <= 30000 else None


# robota.ua states pay in its own fields without a currency. Nothing monthly in hryvnias is below the minimum wage, so
# smaller figures are some other currency and are not guessed
UAH_MIN, UAH_MAX = 8000, 500_000


def uah_range(low, high, single):
    """robota.ua salaryFrom/salaryTo, else salary -> (low, high) hryvnias a month; None when absent or not hryvnias."""
    found = [int(float(v)) for v in (low, high) if v and float(v) > 0]
    if not found and single and float(single) > 0:
        found = [int(float(single))]
    return (min(found), max(found)) if found and UAH_MIN <= min(found) and max(found) <= UAH_MAX else None


_DEFERMENT = re.compile(
    r"бронюванн\w*|бронюємо|брониров\w+|відстрочк\w+|отсрочк\w+"
    r"|(?:reservation|deferment|deferral|exemption) from (?:military )?(?:mobili[sz]ation|service)"
    r"|(?:military|mobili[sz]ation) (?:reservation|deferment|deferral|exemption)",
    re.IGNORECASE,
)
# the same word for tickets and rooms, in the text of a company that sells them
_BOOKS_BEFORE = re.compile(r"(?:сервіс|платформ|систем|онлайн|функціонал|модул|flow)\w*[\s\-–—]+$", re.IGNORECASE)
_BOOKS_AFTER = re.compile(
    r"^[\s\-–—]+(?:квитк|готел|житл|номер|столик|переговор|послуг|місць|авто|тур|зустріч|поїзд|билет|отел)",
    re.IGNORECASE,
)
_REFUSED_BEFORE = re.compile(r"(?:\bбез|\bне надаємо|\bнемає)\s+$", re.IGNORECASE)
_REFUSED_AFTER = re.compile(r"^\s+(?:не (?:надається|передбачен|пропону)|відсутн)", re.IGNORECASE)


def deferment(text: str) -> bool:
    """Whether the vacancy offers deferment from mobilisation. No mention is not a statement that there is none."""
    for m in _DEFERMENT.finditer(text):
        before, after = text[max(0, m.start() - 30) : m.start()], text[m.end() : m.end() + 30]
        if not any(rx.search(before) for rx in (_BOOKS_BEFORE, _REFUSED_BEFORE)) and not any(
            rx.search(after) for rx in (_BOOKS_AFTER, _REFUSED_AFTER)
        ):
            return True
    return False


def display_names(names) -> dict[str, str]:
    """One spelling per company: sources write 'Ajax Systems' and 'ajax-systems'. The written-out, commonest one wins."""
    best: dict[str, tuple] = {}
    counts = Counter(names)
    for name, n in counts.items():
        if key := dedup.company_key(name):
            rank = (name != name.lower(), " " in name, n, name)
            best[key] = max(best.get(key, rank), rank)
    return {name: best[key][3] for name in counts if (key := dedup.company_key(name))}


# robota.ua names cities in Russian
_CITIES = {
    "Киев": "Київ",
    "Харьков": "Харків",
    "Львов": "Львів",
    "Днепр": "Дніпро",
    "Одесса": "Одеса",
    "Николаев": "Миколаїв",
    "Запорожье": "Запоріжжя",
    "Винница": "Вінниця",
    "Ровно": "Рівне",
    "Черкассы": "Черкаси",
    "Другие страны": "інші країни",
}
_REMOTE = re.compile(r"віддален|\bremote\b", re.IGNORECASE)


def is_remote(*texts) -> bool:
    """Whether the source or the title says the work can be remote. False means "not said", not "in the office"."""
    return any(_REMOTE.search(t or "") for t in texts)


_ENGLISH = re.compile(r"english|англійськ|английск", re.IGNORECASE)
# Djinni's own scale, so a value read from text compares with a card value. Order matters: "upper-intermediate" first.
_ENGLISH_LEVEL = re.compile(
    r"(?P<B2>upper[\s-]*intermediate|вище (?:за )?середн\w+|выше среднего)|(?P<A2>pre[\s-]*intermediate)"
    r"|(?P<B1>intermediate|середн(?:ій|ього|ьому|ий)|средн(?:ий|его))|(?P<C1>advanced(?! user)|fluent|fluency)"
    r"|(?P<A1>elementary|beginner)|\b(?P<code>[ABCАВС][12])(?![\w])",
    re.IGNORECASE,
)
_CYRILLIC_CODES = str.maketrans("АВС", "ABC")
_PHRASE_END = re.compile(r"[;•·!?\n|]|\.\s")
_YEARS = re.compile(
    r"(?<![\d.,])(\d{1,2}(?:[.,]5)?)\s*\+?\s*(?:[-–—]\s*\d{1,2}\s*)?\+?\s*"
    r"(?:years?|yrs?|рок(?:и|ів|у)|рік|лет|года?)(?!\w)",
    re.IGNORECASE,
)
_EXPERIENCE = re.compile(r"experience|досвід|опыт|\bQA\b|testing|тестуван|тестиров", re.IGNORECASE)
_COMPANY_AGE = re.compile(r"market|ринк|рынк|founded|заснован|основан", re.IGNORECASE)


def english_from_text(text: str) -> str | None:
    """The lowest level named in the phrase of the first mention of English that names one; None without a level."""
    for mention in _ENGLISH.finditer(text or ""):
        before = _PHRASE_END.split(text[max(0, mention.start() - 60) : mention.start()])[-1]
        after = _PHRASE_END.split(text[mention.end() : mention.end() + 60])[0]
        found = [
            m["code"].upper().translate(_CYRILLIC_CODES) if m.lastgroup == "code" else m.lastgroup
            for m in _ENGLISH_LEVEL.finditer(f"{before} {mention[0]} {after}")
        ]
        if found:
            return min(found)
    return None


def experience_from_text(text: str) -> float | None:
    """Years of experience asked for: the first "N years" (the lower end of a range) that speaks of experience."""
    for m in _YEARS.finditer(text or ""):
        years = float(m[1].replace(",", "."))
        near = text[max(0, m.start() - 60) : m.end() + 60]
        if 0 < years <= 10 and _EXPERIENCE.search(near) and not _COMPANY_AGE.search(near):
            return years
    return None


def texts(conn) -> dict[tuple[str, str], str]:
    """(source, external_id) -> the longest text we have of the current version."""
    return {
        (s, e): choose_text(payload, description)[0]
        for s, e, payload, description in conn.execute(
            "select l.source, l.external_id, r.payload, d.payload->>'description' from listings l "
            "join raw_items r on r.source = l.source and r.external_id = l.external_id and r.content_hash = l.current_hash "
            "left join listing_details d on d.source = l.source and d.external_id = l.external_id "
            "and d.for_content_hash = l.current_hash"
        )
    }


def has_market(conn) -> bool:
    """The site may be deployed before the collector has applied the migration."""
    return conn.execute("select to_regclass('market_series') is not null").fetchone()[0]


def market_series(conn) -> list[tuple]:
    """(source, category, slice, metric, 'YYYY-MM-DD', value) of the market-wide figures; [] before the first collection.

    Of the daily snapshots (*_now) only the last week: they add hundreds of rows a day, and the pages show one day.
    The whole history is in the export."""
    if not has_market(conn):
        return []
    return conn.execute(
        "select source, category, slice, metric, period::text, value::float8 from market_series "
        "where right(metric, 4) <> '_now' or period > (select max(period) from market_series) - 7 order by 1, 2, 3, 4, 5"
    ).fetchall()


def load(conn) -> dict:
    facts = {f.key: f for f in dedup.load_facts(conn, texts=False)}
    run_id = conn.execute("select match_run_id from vacancy_match_latest").fetchone()
    groups = {}
    if run_id:
        groups = {
            (s, e): g
            for s, e, g in conn.execute(
                "select source, external_id, group_id from vacancy_match_groups where match_run_id = %s", (run_id[0],)
            )
        }
    skills, sections = {}, {}
    for s, e, name, cat, section, evidence in conn.execute(
        "select v.source, v.external_id, s.name, s.category, v.section, v.evidence from vacancy_skills v "
        "join skills s using (skill_id) join listings l on l.source = v.source and l.external_id = v.external_id "
        "and l.current_hash = v.content_hash where v.dict_version = "
        "(select dict_version from skill_dictionary_versions order by loaded_at desc limit 1)"
    ):
        skills.setdefault((s, e), {}).setdefault(name, (cat, section, evidence))
        sections.setdefault((s, e), {}).setdefault(name, set()).add(section)
    analysed = {
        (s, e): src
        for s, e, src in conn.execute(
            "select a.source, a.external_id, a.text_source from vacancy_text_analysis a join listings l on l.source = a.source "
            "and l.external_id = a.external_id and l.current_hash = a.content_hash where a.dict_version = "
            "(select dict_version from skill_dictionary_versions order by loaded_at desc limit 1)"
        )
    }
    obs = {
        (s, e): rest
        for s, e, *rest in conn.execute(
            "select distinct on (source, external_id) source, external_id, views, applications, "
            "applications_window_days, salary_level, payload, observed_at from vacancy_metric_observations "
            "order by source, external_id, observed_at desc"
        )
    }
    robota = {
        e: (city, agency, uah_range(low, high, single))
        for e, city, agency, low, high, single in conn.execute(
            "select distinct on (external_id) external_id, payload->>'cityName', payload->>'isAgency', "
            "payload->>'salaryFrom', payload->>'salaryTo', payload->>'salary' "
            "from listing_details where source = 'robota' order by external_id, fetched_at desc"
        )
    }
    product_keys = {
        dedup.company_key(name)
        for (name,) in conn.execute(
            "select distinct payload->>'company' from vacancy_metric_observations where source = 'djinni' "
            "and payload->'company_tags' ?| array['Продуктова компанія', 'Product', '🇺🇦 Український продукт']"
        )
    } - {None}
    deftech_keys = {
        dedup.company_key(name)
        for (name,) in conn.execute(
            "select distinct payload->>'company' from vacancy_metric_observations where source = 'djinni' "
            "and (payload->'company_tags')::text like '%DefTech%'"
        )
    } - {None}
    full = texts(conn)
    spelling = display_names(dedup.canonical_name(f.company_name or f.company) or "?" for f in facts.values())
    published, source_date, now = {}, {}, datetime.now(UTC)
    rows = []
    for s, e, title, url, first, last, pub, raw_date, added in conn.execute(
        "select source, external_id, title, url, first_seen_at, last_seen_at, published_at, source_date_raw, "
        "coalesce(first_query_id like any(%s), false) from listings order by source, external_id",
        (list(ADDED_QUERIES),),
    ):
        if stats.standing(s, pub, now):
            continue
        title = html.unescape(title or "").replace("\xa0", " ")  # some feeds escape twice
        published[(s, e)], source_date[(s, e)] = pub, raw_date
        f = facts[(s, e)]
        views, apps, window, level, payload, observed = obs.get((s, e), (None,) * 6)
        payload = payload or {}
        sk = skills.get((s, e), {})
        city, agency, uah = robota.get(e, (None, None, None)) if s == "robota" else (None, None, None)
        company = dedup.canonical_name(f.company_name or f.company) or "?"
        company = spelling.get(company, company)
        place = payload.get("city") or payload.get("location") or _CITIES.get(city, city)
        # what the source states in its own field stays apart from what is only read out of the text
        text = full.get((s, e), "")
        english_text = None if payload.get("english") else english_from_text(text)
        years_text = None if payload.get("experience") else experience_from_text(text)
        card_years = re.search(r"\d+(?:\.\d+)?", payload.get("experience") or "")
        years = float(card_years[0]) if card_years else years_text
        rows.append(
            {
                "source": s,
                "id": e,
                "title": title or "",
                "url": url,
                "company": company,
                "company_type": stats.company_type(company, agency == "true", product_keys),
                "deftech": stats.is_deftech(company, deftech_keys),
                "group": groups.get((s, e)) or f"{s}:{e}",
                "levels": sorted(f.levels),
                "roles": sorted(f.roles),
                "skills": sk,
                "sections": sections.get((s, e), {}),
                "analysed": (s, e) in analysed,
                "text_source": analysed.get((s, e)),
                "published": published.get((s, e)),
                "source_date_raw": source_date.get((s, e)),
                "first_seen": first,
                "last_seen": last,
                "added": added,  # found by a query that came later than the corpus, see ADDED_QUERIES
                "qa_like": bool(QA_TITLE.search(title or ""))
                and not DUMMY_TITLE.search(title or "")
                and (len(sk) >= 2 or (analysed.get((s, e)) == "snippet" and bool(STRONG_QA_TITLE.search(title or "")))),
                "salary": usd_range(title) or usd_range(payload.get("salary_raw")),
                "salary_uah": uah,
                "deferment": deferment(f"{title}. {text}"),
                "place": place or None,
                "remote": is_remote(payload.get("work_format"), place, title),
                "work_format": payload.get("work_format"),
                "domain": payload.get("domain"),
                "experience": payload.get("experience"),
                "english": payload.get("english"),
                "english_text": english_text,
                "experience_text": years_text,
                "ai": ai_role.roles(f"{title or ''}. {text}"),
                "level_by_experience": None if f.levels else stats.level_from_experience(years),
                "views": views,
                "applications": apps,
                "window": window,
                "salary_level": level,
                "per_day": stats.applications_per_day(apps, window, pub, observed),
                "republished": stats.republished(window, pub, observed),
            }
        )
    coverage = conn.execute(
        "select sq.source, q.coverage_status, count(*) from query_runs q join source_queries sq using (query_id) "
        # of each source the last run that asked it: the ATS dataset is read once a day, the others at every run
        "where (sq.source, q.run_id) in (select s.source, max(r.run_id) from query_runs r join source_queries s "
        "using (query_id) join collection_runs c using (run_id) where c.status = 'ok' group by 1) "
        "group by 1, 2 order by 1, 2"
    ).fetchall()
    widened = [
        (since, what)
        for pattern, what in ADDED_QUERIES.items()
        for (since,) in conn.execute(
            "select min(requested_at) from query_runs where query_id like %s and response_count > 0", (pattern,)
        )
        if since
    ]
    return {
        "rows": rows,
        "market": market_series(conn),
        "widened": widened,
        "coverage": coverage,
        "storage": storage.status(conn),
        "match": conn.execute(
            "select match_run_id, algorithm_version, created_at, listing_count, group_count from vacancy_match_latest"
        ).fetchone(),
        "dict": conn.execute(
            "select dict_version, skill_count from skill_dictionary_versions order by loaded_at desc limit 1"
        ).fetchone(),
        "runs": conn.execute(
            "select run_id, trigger, started_at, finished_at, status, items_seen from collection_runs "
            "order by run_id desc limit 6"
        ).fetchall(),
    }
