"""Market-wide monthly figures the job sites publish themselves: `python -m collector.market [--dry-run]`.

DOU Trends shows 36 months of vacancies and applications per category, Djinni's salary page 12 months plus today's
cards. Both windows roll, so what is not stored in time is lost. Runs once a day per site (`--force` skips the check).

Both sites answer an unknown filter with the unfiltered page and status 200, so each page must confirm its filter.
"""

import argparse
import html
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from urllib.parse import parse_qsl, unquote, urlencode

from collector import config, db
from collector.feeds import FeedError
from collector.http import Fetcher, RateLimited

DOU, DJINNI = "https://jobs.dou.ua/trends/", "https://djinni.co/salaries/"
# the whole site and QA get the same cuts, so that a change in QA can be told from a change of the whole market
MAIN_SLICES = (
    "exp=0-1", "exp=1-3", "exp=3-5", "exp=5plus", "company_type=deftech", "city=remote",
    "city=remote&company_type=deftech",  # defence works on site: without this cut its growth looks like the end of remote
)  # fmt: skip
ALL_SLICES = ("exp=0-1", "company_type=deftech")
# our own choice of categories to look at next to the AI story: the ones it is usually told about, and mobile
# development as a control. They get ALL_SLICES, to see each without defence and its share of beginners
DOU_WATCH = ("AI/ML", "QA", "Front End", "Python", "Design", "Copywriter", "Support", "Android", "iOS/macOS")
# Djinni has over a hundred categories; these are testing and the ones it is compared with
DJINNI_CATEGORIES = (
    "", "qa_manual", "qa_automation", "qa_hardware", "ml_ai", "data_science", "data_analyst", "data_engineer",
    "javascript", "python", "java", "dotnet", "php", "node_js", "fullstack", "android", "ios", "dev_ops", "security",
    "business_analyst", "project_manager", "product_manager", "design", "support", "content_writing", "marketing",
    "sales", "recruiter", "embedded",
)  # fmt: skip
# exp: years, 0 = less than one, 5 = five and more
_QA_CUTS = (
    "exp=0", "exp=1", "exp=2", "exp=3", "exp=5", "work_format=office", "work_format=partly_remote", "work_format=full_remote",
)  # fmt: skip
DJINNI_SLICES = {"qa_manual": _QA_CUTS, "qa_automation": _QA_CUTS, "qa_hardware": _QA_CUTS}
EXPECT = "candidates_expecting_"  # + the lower bound of a salary band + "_now"
MIN_AGE_HOURS = 20

_MONTHS = {
    m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)
}
# the DOU page draws its two charts in HTML: vacancies are repeated as CSV in a comment, applications per vacancy
# only as points, each with its height (percent of the top mark of the axis) and a rounded figure in its tooltip
_CSV = re.compile(r"<!-- CSV:(.*?)-->", re.DOTALL)
_RATIO_CHART = 'aria-label="Відгуків на вакансію"'
_MARK = re.compile(r'class="mark"[^>]*><span>([^<]+)</span>')
_POINT = re.compile(r'--y:\s*([\d.]+)%[^>]*data-tip="(\S+) (\d{4})&#10;відгуків на вакансію: ([^"]+)"')
_UK_MONTHS = {
    m: i
    for i, m in enumerate(
        [
            "січень",
            "лютий",
            "березень",
            "квітень",
            "травень",
            "червень",
            "липень",
            "серпень",
            "вересень",
            "жовтень",
            "листопад",
            "грудень",
        ],
        1,
    )
}


def _attributes(tag: str) -> dict[str, str]:
    return {k: html.unescape(v) for k, v in re.findall(r"""([\w-]+)=["']([^"']*)["']""", tag)}


def categories(page: str) -> list[str]:
    """Values of the category filter, without the empty one."""
    found = re.search(r'<select[^>]*\bname="category".*?</select>', page, re.DOTALL)
    values = [
        unquote(_attributes(tag).get("value", "")) for tag in re.findall(r"<option[^>]*>", found[0] if found else "")
    ]
    return [v for v in values if v]


def applied(page: str, name: str) -> str:
    """The value of a filter as the page shows it: the selected option, or Djinni's hidden input."""
    if hidden := re.search(rf'<input[^>]*\bname="{name}"[^>]*>', page):
        return unquote(_attributes(hidden[0]).get("value", ""))
    found = re.search(rf'<select[^>]*\bname="{name}".*?</select>', page, re.DOTALL)
    chosen = [tag for tag in re.findall(r"<option[^>]*>", found[0] if found else "") if re.search(r"\bselected\b", tag)]
    return unquote(_attributes(chosen[0]).get("value", "")) if chosen else ""


def check_filters(page: str, category: str, slice_: str):
    wanted = {"category": category, **dict(parse_qsl(slice_))}
    for name, value in wanted.items():
        if (got := applied(page, name)) != value:
            raise FeedError(f"filter {name}={value!r} was not applied, the page shows {got!r}")


def _number(text: str) -> float:
    return float(re.sub(r"\s|&nbsp;", "", text).replace(",", "."))


def parse_dou(page: str) -> list[tuple[str, date, float]]:
    """(metric, month, value). The ratio is DOU's own: it counts only vacancies answered on the site."""
    found = _CSV.search(page)
    rows = re.findall(r"^(\d{4})-(\d\d),(\d+)\s*$", found[1], re.MULTILINE) if found else []
    if not rows:
        raise FeedError("no monthly series on the page")
    out = [("vacancies", date(int(y), int(m), 1), int(v)) for y, m, v in rows]
    start = page.find(_RATIO_CHART)
    chart = page[start : found.start()] if start >= 0 else ""
    top = max((_number(v) for v in _MARK.findall(chart)), default=0)
    points = _POINT.findall(chart)
    if not (top and points):
        raise FeedError("no applications chart on the page")
    for height, month, year, shown in points:
        value = float(height) * top / 100
        # the tooltip is the check that the height was read against the right axis
        if abs(value - _number(shown)) > max(1.0, value * 0.02):
            raise FeedError(f"applications chart: height gives {value:.1f}, the tooltip says {shown}")
        if value:  # a month with nothing to divide by is drawn as zero: it is not a figure
            out.append(("applications_per_vacancy", date(int(year), _UK_MONTHS[month], 1), round(value, 1)))
    return out


# Djinni's series name -> ours. Its "median" is the salary of people hired that month, the bounds are the range
# offered in vacancies, "jobs" are vacancies that got applications. It writes 0 where there was nothing to measure
_DJINNI_SERIES = {
    "jobs": "vacancies_with_applications",
    "applies_per_job": "applications_per_vacancy",
    "median": "hired_salary_median",
    "lower_bound": "offered_salary_low",
    "upper_bound": "offered_salary_high",
}
_CARD = r'id="{id}".*?<span class="fs-1" data-format="int">\s*(\d+)'


def parse_djinni(page: str, today: date) -> list[tuple[str, date, float]]:
    out = []
    for blob in re.findall(r'JSON\.parse\("(.*?)"\)', page):
        for point in json.loads(json.loads(f'"{blob}"')):
            if "salary_min" in point and "count" in point:  # what candidates online ask for, in bands of dollars
                out.append((f"{EXPECT}{int(point['salary_min'])}_now", today, point["count"]))
            if "month" in point:
                day = datetime.fromisoformat(point["month"]).date()
                out += [(ours, day, round(point[k], 1)) for k, ours in _DJINNI_SERIES.items() if point.get(k)]
    if all(day == today for _metric, day, _value in out):
        raise FeedError("no monthly series on the page")
    if found := re.search(r"avgRange\s*=\s*\[([\d.]+),\s*([\d.]+)\]", page):
        out += [
            ("expected_salary_low_now", today, float(found[1])),
            ("expected_salary_high_now", today, float(found[2])),
        ]
    for card, metric in (("candidates_card", "candidates_now"), ("jobs_card", "vacancies_now")):
        if found := re.search(_CARD.format(id=card), page, re.DOTALL):
            out.append((metric, today, int(found[1])))
    if found := re.search(r"applies:\s*(\d+),\s*pokes:\s*(\d+)", page):
        out += [("applications_30d_now", today, int(found[1])), ("offers_30d_now", today, int(found[2]))]
    return out


def fetch(fetcher, source: str, category: str, slice_: str, today: date) -> tuple[str, list]:
    """(page, points) of one category and slice. Raises FeedError when the page is not what was asked for."""
    query = urlencode({k: v for k, v in [("category", category), *parse_qsl(slice_)] if v})
    status, page = fetcher.get((DOU if source == "dou" else DJINNI) + (f"?{query}" if query else ""))
    if status != 200:
        raise FeedError(f"http {status}")
    check_filters(page, category, slice_)
    return page, parse_dou(page) if source == "dou" else parse_djinni(page, today)


def collect_source(fetcher, source: str, today: date) -> tuple[list[tuple], int]:
    """-> (rows of market_series, failed pages). One bad page loses only itself; a rate limit ends the site."""
    if source == "dou":
        targets = [("", ""), *((c, s) for c in ("", "QA") for s in MAIN_SLICES)]
        targets += [(c, s) for c in DOU_WATCH if c != "QA" for s in ALL_SLICES]
    else:
        targets = [(c, s) for c in DJINNI_CATEGORIES for s in ("", *DJINNI_SLICES.get(c, ()))]
    rows, failed, expanded = [], 0, source != "dou"
    while targets:
        category, slice_ = targets.pop(0)
        try:
            page, points = fetch(fetcher, source, category, slice_, today)
        except RateLimited:
            print(f"{source}: rate limited, {len(targets) + 1} pages skipped")
            return rows, failed + len(targets) + 1
        except (OSError, ValueError, FeedError) as exc:
            print(f"{source} {category or 'all'} {slice_}: ERROR {str(exc)[:200]}")
            failed += 1
            continue
        if not expanded:  # the first DOU page lists every category there is
            targets += [(c, "") for c in categories(page)]
            expanded = True
        # the bands are about ten rows a page every day: kept only for testing, to spare the small database
        keep = category in DJINNI_SLICES and not slice_
        rows += [(source, category, slice_, *p) for p in points if keep or not p[0].startswith(EXPECT)]
    return rows, failed


def save(conn, rows) -> int:
    """Months are restated by the sites, so the newest figure wins."""
    with conn.cursor() as cur:
        cur.executemany(
            "insert into market_series(source, category, slice, metric, period, value) values (%s,%s,%s,%s,%s,%s) "
            "on conflict (source, category, slice, metric, period) do update "
            "set value = excluded.value, observed_at = excluded.observed_at",
            rows,
        )
    conn.commit()
    return len(rows)


def allowed(conn) -> list[str]:
    """Sites with market figures that the owner allows reading."""
    return [
        source
        for (source,) in conn.execute(
            "select source from source_registry where source = any(%s) and owner_decision = any(%s) "
            "and permission_status <> 'prohibited' order by 1",
            (["dou", "djinni"], list(db.ALLOWED)),
        )
    ]


def due(conn, force=False) -> list[str]:
    """Allowed sites not read in the last MIN_AGE_HOURS."""
    fresh = conn.execute(
        "select source from market_series group by 1 having max(observed_at) > now() - make_interval(hours => %s)",
        (MIN_AGE_HOURS,),
    ).fetchall()
    return [s for s in allowed(conn) if force or (s,) not in fresh]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="fetch and parse only, no database")
    ap.add_argument("--force", action="store_true", help="read again even if read today")
    args = ap.parse_args(argv)
    conn = None
    if args.dry_run:
        sources = ["dou", "djinni"]
    else:
        conn = db.connect(os.environ["DATABASE_URL"])
        db.migrate(conn)
        db.sync_config(conn, config.SOURCES, [])
        sources = due(conn, args.force)
        conn.commit()  # reading the sites takes minutes: no transaction stays open meanwhile
    today, bad = datetime.now(UTC).date(), 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.map(lambda s: (s, *collect_source(Fetcher(), s, today)), sources)
        for source, rows, failed in results:
            if conn and rows:
                save(conn, rows)
            print(f"market {source}: {len(rows)} figures, {failed} pages failed")
            bad += failed
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
