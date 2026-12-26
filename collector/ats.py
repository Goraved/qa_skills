"""Ukrainian QA vacancies from the open ATS dataset: employers' own career systems, collected daily by
github.com/kalil0321/ats-scrapers. The compilation is CC0 (stapply.ai/terms); the job texts stay the employers'.

One query over the remote Parquet file. DuckDB reads only the columns and row groups it needs, about 0.7 GB of 5 GB
(measured 2026-12-26), so collector.run asks once a day.
"""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta

from collector.feeds import FeedError, Item, content_hash
from collector.redact import redact_obj

URL = "https://storage.stapply.ai/jobs/v1/all.parquet"
MAX_AGE = timedelta(days=7)  # a frozen dataset would keep closed vacancies looking open
# the kinds of titles the DOU and Djinni QA categories carry; a bare "quality" or "test" brings in factory floors
TITLE = (
    r"(?i)\bqa\b|\baqa\b|\bqaa\b|sdet|quality assurance|software (in )?test|\btester\b"
    r"|test(ing)? (automation )?engineer\b|test automation|software quality|тестувальн"
)
NOT_TITLE = r"(?i)data quality|technician|officer|supplier"

# the wording Djinni uses, so the two sources count together
_FORMATS = {"remote": "Тільки віддалено", "onsite": "Тільки офіс", "hybrid": "Гібридний формат роботи"}
_CITIES = [
    (r"kyiv|kiev|київ", "Київ"),
    (r"lviv|львів", "Львів"),
    (r"kharkiv|харків", "Харків"),
    (r"dnipro|дніпро", "Дніпро"),
    (r"odes|одес", "Одеса"),
    (r"vinnyts|вінниц", "Вінниця"),
    (r"ivano.frankivsk|івано.франків", "Івано-Франківськ"),
    (r"ternopil|тернопіл", "Тернопіль"),
    (r"zaporizh|запоріж", "Запоріжжя"),
    (r"chernivtsi|чернівц", "Чернівці"),
]


def _time(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except TypeError, ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def to_item(row: dict) -> Item | None:
    url = row["url"] or ""
    if not url.startswith("https://"):
        return None
    record = {k: row[k] for k in ("company", "title", "description", "location", "workplace_type")}
    clean, redacted = redact_obj(record)
    title, description = clean["title"], clean["description"] or ""
    location = row["location"] or ""
    seen = {
        "company": clean["company"],
        "city": next((name for rx, name in _CITIES if re.search(rx, location, re.IGNORECASE)), None),
        "work_format": _FORMATS.get((row["workplace_type"] or "").lower())
        or (_FORMATS["remote"] if row["is_remote"] else None),
    }
    return Item(
        source="ats",
        external_id=row["uuid"],  # the dataset's job id; global_id holds slashes, which a page address cannot
        url=url,
        title=title,
        company_slug=None,
        published_at=_time(row["posted_at"]),
        description=description,
        raw_xml=json.dumps(clean, ensure_ascii=False, sort_keys=True),
        raw_payload_hash=hashlib.sha256(json.dumps(record, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        content_hash=content_hash(title, description),
        observation={"payload": {k: v for k, v in seen.items() if v}},
        redaction_count=redacted,
    )


def fetch(url: str, now: datetime | None = None):
    """(status, items, note), like every other query. Anything that goes wrong is a FeedError of this query only."""
    try:
        import duckdb  # only the collector has it (dependency group "ats")

        with duckdb.connect() as con:
            if url.startswith("https://"):
                con.execute("install httpfs; load httpfs; set http_timeout=120")
            cursor = con.execute(
                "select uuid, url, title, company, location, workplace_type, is_remote, posted_at, fetched_at, "
                "description from read_parquet(?) where country_iso = 'UA' and not coalesce(is_stale, false) "
                "and regexp_matches(title, ?) and not regexp_matches(title, ?)",
                [url, TITLE, NOT_TITLE],
            )
            names = [column[0] for column in cursor.description]
            rows = [dict(zip(names, values, strict=True)) for values in cursor.fetchall()]
    except Exception as exc:
        raise FeedError(f"ats: {type(exc).__name__}: {exc}"[:300]) from exc
    newest = max(filter(None, (_time(str(r["fetched_at"])) for r in rows)), default=None)
    if rows and (newest is None or newest < (now or datetime.now(UTC)) - MAX_AGE):
        raise FeedError(f"ats: the dataset has not been refreshed since {newest}")
    return 200, [item for item in map(to_item, rows) if item], None
