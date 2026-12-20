"""Loads the corpus from Postgres into plain dicts (one per listing) for the pages; aggregation lives in stats.py."""

import re

from collector import dedup, storage
from corpus_ui import stats

QA_TITLE = re.compile(r"\bqa\b|\baqa\b|\bqc\b|sdet|quality|test|тест|якост|перевір", re.IGNORECASE)
# titles that are clearly about software testing; enough on their own when the text is only a 250-char snippet
STRONG_QA_TITLE = re.compile(
    r"\bq[ac]\b|\baqa\b|sdet|quality assurance|software test|tester|test engineer|test automation", re.IGNORECASE
)
# robota.ua carries the platform's own dummy postings ("Junior for test3"); they stay stored but are not vacancies
DUMMY_TITLE = re.compile(r"\bfor test\d+\b", re.IGNORECASE)
_USD = re.compile(r"\$\s?(\d[\d\s,]*)(?:\s*[–-]\s*\$?\s*(\d[\d\s,]*))?")


def usd_range(text: str | None):
    """'$800–1100' or '$2500' in a title/salary string -> (low, high); None when absent. Only dollars are read."""
    m = _USD.search(text or "")
    if not m:
        return None
    lo = int(re.sub(r"\D", "", m.group(1)))
    hi = int(re.sub(r"\D", "", m.group(2))) if m.group(2) else lo
    return (lo, hi) if 100 <= lo <= hi <= 30000 else None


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
        e: (city, agency)
        for e, city, agency in conn.execute(
            "select distinct on (external_id) external_id, payload->>'cityName', payload->>'isAgency' "
            "from listing_details where source = 'robota' order by external_id, fetched_at desc"
        )
    }
    product_keys = {
        dedup.company_key(name)
        for (name,) in conn.execute(
            "select distinct payload->>'company' from vacancy_metric_observations where source = 'djinni' "
            "and payload->'company_tags' ?| array['Продуктова компанія', 'Product']"
        )
    } - {None}
    published, source_date = {}, {}
    rows = []
    for s, e, title, url, first, last, pub, raw_date in conn.execute(
        "select source, external_id, title, url, first_seen_at, last_seen_at, published_at, source_date_raw "
        "from listings order by source, external_id"
    ):
        published[(s, e)], source_date[(s, e)] = pub, raw_date
        f = facts[(s, e)]
        views, apps, window, level, payload, observed = obs.get((s, e), (None,) * 6)
        payload = payload or {}
        sk = skills.get((s, e), {})
        city, agency = robota.get(e, (None, None)) if s == "robota" else (None, None)
        company = f.company_name or f.company or "?"
        place = payload.get("city") or payload.get("location") or _CITIES.get(city, city)
        rows.append(
            {
                "source": s,
                "id": e,
                "title": title or "",
                "url": url,
                "company": company,
                "company_type": stats.company_type(company, agency == "true", product_keys),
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
                "qa_like": bool(QA_TITLE.search(title or ""))
                and not DUMMY_TITLE.search(title or "")
                and (len(sk) >= 2 or (analysed.get((s, e)) == "snippet" and bool(STRONG_QA_TITLE.search(title or "")))),
                "salary": usd_range(title) or usd_range(payload.get("salary_raw")),
                "place": place or None,
                "remote": is_remote(payload.get("work_format"), place, title),
                "work_format": payload.get("work_format"),
                "domain": payload.get("domain"),
                "experience": payload.get("experience"),
                "english": payload.get("english"),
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
        "where q.run_id = (select max(run_id) from collection_runs where status = 'ok') group by 1, 2 order by 1, 2"
    ).fetchall()
    return {
        "rows": rows,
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
