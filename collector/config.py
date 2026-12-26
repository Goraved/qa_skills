"""Sources and query slices. Synced into source_registry / source_queries on every run.

A slice is expanded into its children only when it came back saturated (response count hit the
feed limit), so adding slices costs requests only where the feed is actually truncated.
"""

from dataclasses import dataclass

from collector import ats


@dataclass(frozen=True)
class Source:
    name: str
    host: str
    expected_limit: int
    permission_status: str  # what the source confirmed: confirmed | limited | unknown | prohibited
    notes: str
    owner_decision: str = (
        "accepted_risk"  # who accepted the risk; collection runs only for accepted_risk/approved_by_source
    )


@dataclass(frozen=True)
class Query:
    query_id: str
    source: str
    url: str
    parent: str | None = None
    kind: str = "feed"  # feed | dou_list | djinni_list | ats_dataset
    limit: int | None = None  # overrides the source's page size; None = source default

    @property
    def method(self) -> str:
        if self.kind == "dou_list":
            return "undocumented_endpoint"
        if self.kind == "djinni_list":
            return "public_html"
        if self.kind == "ats_dataset":
            return "licensed_dataset"
        return "documented_api" if self.source == "robota" else "rss"


NEVER_SATURATED = 1_000_000  # a whole list or dataset in one answer is not a capped page

SOURCES = [
    Source(
        "dou",
        "jobs.dou.ua",
        25,
        "limited",
        "Owner decision 2026-12-19: personal non-commercial research, RSS only, no consent requested from DOU.",
    ),
    Source(
        "djinni",
        "djinni.co",
        75,
        "unknown",
        "Owner decision 2026-12-19: personal non-commercial research, RSS only; terms not fully reviewed.",
    ),
    Source(
        "robota",
        "api.rabota.ua",
        20,
        "unknown",
        "Owner decision 2026-12-19: personal non-commercial research, public JSON search API; terms unreadable "
        "(Cloudflare), not reviewed.",
    ),
    Source(
        "ats",
        "storage.stapply.ai",
        NEVER_SATURATED,
        "limited",
        "Owner decision 2026-12-26: open ATS dataset (Stapply). The compilation is CC0; job texts belong to the "
        "employers and are not republished.",
    ),
]

_DOU = "https://jobs.dou.ua/vacancies/feeds/?category=QA"
_DJ = "https://djinni.co/jobs/rss/?primary_keyword="
_DOU_FILTERS = ["remote", "relocation", "city=%D0%9A%D0%B8%D1%97%D0%B2", "city=%D0%9B%D1%8C%D0%B2%D1%96%D0%B2"]
_DOU_EXP = ["0-1", "1-3", "3-5", "5plus"]
_DJ_EXP = ["no_exp", "1y", "2y", "3y", "5y"]


_RB = "https://api.rabota.ua/vacancy/search?count=20&keyWords="
# "SDET" returns 0 on this API (checked 2026-12-19), so it is not queried; a root with 0 items would fail every run.
_RB_KEYWORDS = {
    "qa": ("QA", 8),
    "tester": ("%D1%82%D0%B5%D1%81%D1%82%D1%83%D0%B2%D0%B0%D0%BB%D1%8C%D0%BD%D0%B8%D0%BA", 8),
}


def _robota_chains() -> list[Query]:
    """Each page is the child of the previous one, so page N+1 runs only if page N came back full (20 items)."""
    qs = []
    for name, (keyword, pages) in _RB_KEYWORDS.items():
        for page in range(pages):
            parent = f"robota:{name}:p{page - 1}" if page else None
            qs.append(Query(f"robota:{name}:p{page}", "robota", f"{_RB}{keyword}&page={page}", parent))
    return qs


_DJL = "https://djinni.co/jobs/?primary_keyword="
# Djinni keyword search stops being relevant after page 5 (checked 2026-12-19: pages 6-8 are unrelated).
# A page holds 14-15 cards (not always 15) and past the last page the site repeats the final page, so a page with
# >= 10 cards counts as "full" and the next page is requested; the repeat only costs a request.
_DJL_PAGES = 5
_DJL_FULL_PAGE = 10
# Djinni moved hardware and embedded testing out of "QA" into its own category in May 2026
_DJ_HARDWARE = "QA%20Hardware%20%2F%20Embedded"
_DJL_SLICES = {
    "qa": "QA",
    "qa-automation": "QA%20Automation",
    "qa-hardware": _DJ_HARDWARE,
    **{f"qa+exp={e}": f"QA&exp_level={e}" for e in _DJ_EXP},
}


def _djinni_list_chains() -> list[Query]:
    """Each page is the child of the previous one, so page N+1 runs only if page N came back full (>= 10 cards)."""
    qs = []
    for name, params in _DJL_SLICES.items():
        for page in range(1, _DJL_PAGES + 1):
            parent = f"djinni_list:{name}:p{page - 1}" if page > 1 else None
            qs.append(
                Query(
                    f"djinni_list:{name}:p{page}",
                    "djinni",
                    # the parser reads Ukrainian pages; without lang= Djinni picks by visitor, English for GitHub runners
                    f"{_DJL}{params}&page={page}&lang=uk",
                    parent,
                    "djinni_list",
                    _DJL_FULL_PAGE,
                )
            )
    return qs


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
    qs.append(Query("djinni:qa-hardware", "djinni", _DJ + _DJ_HARDWARE))
    for exp in _DJ_EXP:
        qs.append(Query(f"djinni:qa+exp={exp}", "djinni", f"{_DJ}QA&exp_level={exp}", "djinni:qa"))
    qs += _robota_chains()
    qs.append(
        Query("dou:list", "dou", "https://jobs.dou.ua/vacancies/?category=QA", kind="dou_list", limit=NEVER_SATURATED)
    )
    qs += _djinni_list_chains()
    qs.append(Query("ats:ua-qa", "ats", ats.URL, kind="ats_dataset", limit=NEVER_SATURATED))
    return qs


QUERIES = _queries()
