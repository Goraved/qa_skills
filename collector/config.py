"""Sources and query slices. Synced into source_registry / source_queries on every run.

A slice is expanded into its children only when it came back saturated (response count hit the
feed limit), so adding slices costs requests only where the feed is actually truncated.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    name: str
    host: str
    expected_limit: int
    permission_status: str
    notes: str


@dataclass(frozen=True)
class Query:
    query_id: str
    source: str
    url: str
    parent: str | None = None


SOURCES = [
    Source("dou", "jobs.dou.ua", 25, "approved_limited",
           "Owner decision 2026-12-19: personal non-commercial research, RSS only, no consent requested from DOU."),
    Source("djinni", "djinni.co", 75, "approved_limited",
           "Owner decision 2026-12-19: personal non-commercial research, RSS only; terms not fully reviewed."),
]

_DOU = "https://jobs.dou.ua/vacancies/feeds/?category=QA"
_DJ = "https://djinni.co/jobs/rss/?primary_keyword="
_DOU_FILTERS = ["remote", "relocation", "city=%D0%9A%D0%B8%D1%97%D0%B2", "city=%D0%9B%D1%8C%D0%B2%D1%96%D0%B2"]
_DOU_EXP = ["0-1", "1-3", "3-5", "5plus"]
_DJ_EXP = ["no_exp", "1y", "2y", "3y", "5y"]


def _queries() -> list[Query]:
    qs = [Query("dou:all", "dou", _DOU)]
    for exp in _DOU_EXP:
        qs.append(Query(f"dou:exp={exp}", "dou", f"{_DOU}&exp={exp}", "dou:all"))
    for flt in _DOU_FILTERS:
        qs.append(Query(f"dou:{flt.split('=')[0]}:{flt.split('=')[-1]}", "dou", f"{_DOU}&{flt}", "dou:all"))
    for exp in _DOU_EXP[1:]:  # experience slices that saturated in the first dry-run (1-3, 3-5, 5plus)
        for flt in _DOU_FILTERS:
            key = f"dou:exp={exp}+{flt.split('=')[0]}:{flt.split('=')[-1]}"
            qs.append(Query(key, "dou", f"{_DOU}&exp={exp}&{flt}", f"dou:exp={exp}"))
    qs.append(Query("djinni:qa", "djinni", _DJ + "QA"))
    qs.append(Query("djinni:qa-automation", "djinni", _DJ + "QA%20Automation"))
    for exp in _DJ_EXP:
        qs.append(Query(f"djinni:qa+exp={exp}", "djinni", f"{_DJ}QA&exp_level={exp}", "djinni:qa"))
    return qs


QUERIES = _queries()
