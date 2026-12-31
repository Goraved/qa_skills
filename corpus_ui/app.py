"""Local analytics UI over the corpus in Postgres: `python -m corpus_ui` (DATABASE_URL in the environment)."""

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import psycopg
from flask import Flask, Response, abort, g, render_template, request, send_from_directory, url_for
from werkzeug.exceptions import HTTPException

from collector import db
from corpus_ui import ai_role, data, export, guide, snapshot, stats, trends

ROOT = Path(__file__).resolve().parent.parent
# Static files live in public/ because Vercel serves that folder from its CDN; Flask serves the same folder locally.
app = Flask(__name__, static_folder=str(ROOT / "public" / "static"))
_cache = {"at": 0, "value": None}
_refresh = threading.Lock()
CHECK_SECONDS = 60  # how long a copy of the corpus, and a page made from it, is used without asking the database
CATCH_UP_SECONDS = 1800  # a collection run changes the data for minutes before its last step stores the new snapshot
PAGES_MAX, PAGE_MAX_BYTES = 128, 256 * 1024  # rendered answers kept in memory: at most 32 MB
DOU_SALARY_REPORTS = (
    ("Літо 2026", "https://dou.ua/lenta/articles/salary-report-qa-summer-2026/"),
    ("Літо 2025", "https://dou.ua/lenta/articles/salary-report-qa-summer-2025/"),
)


def _asset_version():
    """Changes with the styles and the script, so browsers may keep them for long (see vercel.json)."""
    try:
        files = [(ROOT / "public" / "static" / name).read_bytes() for name in ("ui.css", "ui.js")]
    except OSError:  # the host may keep public/ on its CDN only
        return os.environ.get("VERCEL_GIT_COMMIT_SHA", "")[:10]
    return hashlib.sha256(b"".join(files)).hexdigest()[:10]


ASSETS = _asset_version()


@app.template_global()
def asset(name):
    return url_for("static", filename=name, **({"v": ASSETS} if ASSETS else {}))


def _page_key():
    """Everything a page depends on besides the corpus: its address, the host it prints and today's date."""
    return request.host_url, request.path, request.query_string, datetime.now(UTC).date()


@app.before_request
def kept_page():
    """The same address asked again within a minute is answered from memory: rendering is the costly part of a page."""
    entry = _cache.get("pages", {}).get(_page_key()) if request.method == "GET" else None
    if entry and time.time() - entry[0] < CHECK_SECONDS:
        g.kept = True
        return Response(entry[1], headers=entry[2])
    return None


# Flask runs these from the last one to the first, so this one sees the finished page
@app.after_request
def keep_page(resp):
    if (
        request.method != "GET"
        or resp.status_code != 200
        or resp.is_streamed
        or request.endpoint in ("static", "favicon", "service_worker")
    ):
        return resp
    pages = _cache.get("pages")
    if pages is not None and not g.get("kept") and len(body := resp.get_data()) <= PAGE_MAX_BYTES:
        pages[_page_key()] = (time.time(), body, list(resp.headers))
        while len(pages) > PAGES_MAX:
            try:
                pages.popitem(last=False)
            except KeyError:  # another thread emptied it first
                break
    resp.add_etag()
    return resp.make_conditional(request)  # a reader who has this very page gets 304 without the body


# between two tags, and after <br>: where a text extractor that just drops tags would glue two values into one
_GLUE = re.compile(r"(</[a-z][a-z0-9]*>)(?=<[a-z])|(<br>)")


@app.after_request
def separate_values(resp):
    """Scripts and agents read the text of a page, so neighbouring cells and figures need a space between them."""
    if resp.mimetype == "text/html" and not resp.is_streamed and not g.get("kept"):
        resp.set_data(_GLUE.sub(r"\1\2 ", resp.get_data(as_text=True)))
    return resp


@app.after_request
def noindex(resp):
    """The site is open to everyone but stays out of search engines for now."""
    if request.endpoint != "static":
        resp.headers.setdefault("X-Robots-Tag", "noindex")
    return resp


@app.after_request
def shared_cache(resp):
    """Everything is public and read-only and the data changes a few times a day, so the CDN may answer for 5 minutes
    (and serve the old copy while it refreshes). That keeps repeated and automated requests away from the database."""
    if (
        resp.status_code == 200
        and request.method == "GET"
        and request.endpoint not in (None, "static", "favicon", "service_worker")
    ):
        resp.headers.setdefault("Cache-Control", "public, max-age=0, s-maxage=300, stale-while-revalidate=3600")
    elif resp.status_code >= 400:
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(ROOT / "public", "favicon.ico", mimetype="image/x-icon", max_age=86400)


@app.route("/sw.js")
def service_worker():
    """At the root, because a service worker only serves addresses below its own."""
    return send_from_directory(ROOT / "public", "sw.js", mimetype="text/javascript", max_age=0)


def connect():
    url = os.environ.get("DATABASE_URL")
    if not url:
        abort(503, "Сайт не налаштовано: немає змінної середовища DATABASE_URL.")
    return db.connect(url, connect_timeout=5)


def corpus():
    """The corpus in memory. Once a minute one request asks the database whether it changed, a few times a day it did;
    the others go on with the copy they have. No forced reload from the URL: visitors could hammer the database."""
    if time.time() - _cache["at"] <= CHECK_SECONDS:
        return _cache["value"]
    have = _cache["value"] is not None
    if not _refresh.acquire(blocking=not have):
        return _cache["value"]
    try:
        if time.time() - _cache["at"] > CHECK_SECONDS:  # not done while this request waited
            if time.time() - _cache.get("failed", 0) < 5:  # those who waited must not each wait for a dead database
                raise psycopg.OperationalError("the database did not answer a moment ago")
            try:
                _reload()
            except psycopg.Error:
                if not have:
                    _cache["failed"] = time.time()
                    raise
                app.logger.exception("the database does not answer, the last copy stays")
            _cache["at"] = time.time()
        return _cache["value"]
    finally:
        _refresh.release()


def _reload():
    conn = connect()
    try:
        mark = snapshot.fingerprint(conn)
        if mark == _cache.get("mark"):
            return
        value = snapshot.stored(conn, mark)
        if value is None:
            behind = _cache.setdefault("behind", time.time())
            if _cache["value"] is not None and time.time() - behind < CATCH_UP_SECONDS:
                return  # collection is running: rebuilding everything each minute would load the database it writes to
            value = data.load(conn)
    finally:
        conn.close()
    _cache.update(value=value, mark=mark, pages=OrderedDict())
    _cache.pop("behind", None)


def filters():
    """Scope, period and sources from the query string; 400 on a malformed date."""
    try:
        start, end = export.parse_period(request.args.get("from") or None, request.args.get("to") or None)
    except ValueError:
        abort(400, "bad date: use YYYY-MM-DD and from <= to")
    return {
        "qa_only": request.args.get("scope", "qa") != "all",
        "start": start,
        "end": end,
        "sources": [s for s in request.args.getlist("source") if s in export.SOURCES],
        "type": kind if (kind := request.args.get("type", "")) in TYPES else "",
        "no_deftech": request.args.get("deftech") == "no",
    }


TYPES = {**stats.COMPANY_TYPES, stats.UNKNOWN_TYPE: "тип невідомий"}


def type_label(f):
    parts = [f"тип компанії: {TYPES[f['type']]}"] if f["type"] else []
    return ", ".join(parts + ["без дефтеху"] * f["no_deftech"])


def type_note():
    """What the company filter left, for the line under the filters; None when it is off."""
    f = filters()
    if not type_label(f):
        return None
    c = corpus()
    groups = stats.by_group(chosen(c, {**f, "type": "", "no_deftech": False}))
    return {
        "label": type_label(f),
        "n": len({r["group"] for r in chosen(c, f)}),
        "of": len(groups),
        "unknown": sum(1 for g in groups.values() if not stats.group_type(g))
        if f["type"] not in ("", stats.UNKNOWN_TYPE)
        else 0,
    }


def chosen(c, f):
    rows = stats.of_type(c["rows"], f["type"], f["no_deftech"])
    return stats.in_scope(stats.filter_period(rows, f["start"], f["end"]), f["qa_only"])


def scoped():
    """-> (corpus, filters, rows): listings in the chosen scope that were active in the chosen period."""
    c, f = corpus(), filters()
    rows = chosen(c, f)
    return c, f, rows


def period_label(f):
    fmt = lambda d: d.strftime("%d.%m.%Y")
    if f["start"] and f["end"]:
        return f"{fmt(f['start'])} – {fmt(f['end'] - timedelta(days=1))}"
    if f["start"]:
        return f"від {fmt(f['start'])}"
    return f"до {fmt(f['end'] - timedelta(days=1))}" if f["end"] else "весь час"


PRESETS = (("7 днів", 7), ("30 днів", 30), ("Весь час", None))
CATEGORY_LABELS = {
    "language": "Мови", "web_automation": "Веб-автоматизація", "mobile_automation": "Мобільна автоматизація",
    "mobile_tool": "Мобільні інструменти", "test_framework": "Тестові фреймворки", "bdd": "BDD",
    "api_tool": "API-інструменти", "protocol": "Протоколи", "perf_tool": "Навантаження", "ci_cd": "CI/CD",
    "build_tool": "Збірка", "vcs": "Контроль версій", "infra": "Інфраструктура", "cloud": "Хмари",
    "device_cloud": "Ферми пристроїв", "os": "Операційні системи", "database": "Бази даних",
    "messaging": "Черги повідомлень", "observability": "Моніторинг", "web_basics": "Веб-основи", "network": "Мережі",
    "embedded": "Embedded", "compliance": "Стандарти", "business_systems": "Бізнес-системи",
    "office_tools": "Офісні інструменти", "analytics": "Аналітика", "domain_knowledge": "Доменні знання",
    "collaboration": "Співпраця", "dev_framework": "Фреймворки розробки", "issue_tracking": "Трекери задач",
    "test_management": "Тест-менеджмент", "documentation": "Документація", "debug_tool": "Налагодження",
    "security": "Безпека", "testing_type": "Види тестування", "process": "Процеси", "methodology": "Методології",
    "certification": "Сертифікати", "architecture": "Архітектура", "ai_usage": "AI-інструменти",
    "ai_testing": "Тестування AI", "ai_mention": "Згадка AI", "ml": "ML",
}  # fmt: skip
SECTION_LABELS = {
    "title": "назва", "requirements": "вимоги", "nice_to_have": "буде плюсом", "responsibilities": "обов'язки",
    "offer": "пропозиція", "company": "про компанію", "unknown": "не визначено",
}  # fmt: skip
STALE_HOURS = 14  # the same limit collector.health uses: two missed runs


@app.template_filter("cat")
def category_label(value):
    """Ukrainian name of a skill category on the pages; CSV exports keep the stable keys."""
    return CATEGORY_LABELS.get(value, value)


@app.template_filter("section")
def section_label(value):
    return SECTION_LABELS.get(value, value)


def presets():
    """(label, href, active) for the period switch; the period is in UTC like every other date here."""
    today = datetime.now(UTC).date()
    frm, to = request.args.get("from", ""), request.args.get("to", "")
    out = []
    for label, days in PRESETS:
        start = (today - timedelta(days=days - 1)).isoformat() if days else ""
        out.append((label, request.path + qs(**{"from": start, "to": ""}), frm == start and not to))
    return out


def qs(**over):
    """The current scope and period as a query string, so navigation keeps them; `over` adds or replaces keys."""
    p = {
        "scope": "all" if request.args.get("scope") == "all" else "",  # the default is left out: one page, one address
        "from": request.args.get("from", ""),
        "to": request.args.get("to", ""),
        "type": request.args.get("type", ""),
        "deftech": request.args.get("deftech", ""),
    }
    p.update(over)
    # filters that belong to the current page survive a period change
    keep = [
        (k, v)
        for k, v in request.args.items(multi=True)
        if over and k in ("q", "source", "cat", "level", "remote", "by", "v", "age", "role") and v
    ]
    query = urlencode([(k, v) for k, v in p.items() if v not in ("", None)] + keep)
    return "?" + query if query else ""


@app.template_filter("uk")
def uk(value):
    """Decimal comma for Ukrainian readers: 28.7% -> 28,7%."""
    return re.sub(r"(?<=\d)\.(?=\d)", ",", str(value))


@app.template_filter("age")
def age(published):
    days = stats.age_days(published, datetime.now(UTC))
    return "" if days is None else "сьогодні" if days == 0 else f"{days} дн. тому"


app.jinja_env.filters["signed"] = trends.signed
app.jinja_env.filters["span"] = trends.span
app.jinja_env.filters["level"] = stats.LEVEL_NAMES.get
app.jinja_env.filters["company_type"] = stats.COMPANY_TYPES.get
app.jinja_env.globals["small_sample"] = stats.MIN_GROUPS  # a share of fewer is marked as a small sample


@app.template_filter("thousands")
def thousands(value):
    return "—" if value is None else f"{value:,}".replace(",", " ") if isinstance(value, int) else value


def _custom_period():
    """Label of the date picker when the period is not one of the presets."""
    if not (request.args.get("from") or request.args.get("to")) or any(on for _l, _h, on in presets()):
        return None
    try:
        start, end = export.parse_period(request.args.get("from") or None, request.args.get("to") or None)
    except ValueError:
        return None
    return period_label({"start": start, "end": end})


def last_collect():
    """Finish time of the last successful run, or None; a page without data must still render."""
    try:
        runs = corpus()["runs"]
    except psycopg.Error, HTTPException:
        return None
    return next((r[3] for r in runs if r[4] == "ok" and r[3]), None)


def widened():
    """(first collected, what) for every query added after the corpus began; empty when there is no data."""
    try:
        return corpus().get("widened", [])
    except psycopg.Error, HTTPException:
        return []


# (section, ((address, name, what is on the page), ...)): the sidebar and /llms.txt are both built from this
NAV = (
    ("Огляд", (
        ("/", "Головне", "ключові числа й висновки про ринок"),
        ("/new", "Що нового", "нові та більше не бачені вакансії за добу"),
    )),
    ("Ринок", (
        ("/skills", "Навички", "частка вакансій із кожною навичкою"),
        ("/levels", "Рівні", "навички за рівнем"),
        ("/stacks", "Стеки автоматизації", "фреймворк × мова, пари технологій"),
        ("/trends", "Динаміка ринку", "вакансії й відгуки за три роки, категорії, досвід, кандидати на вакансію"),
        ("/ai", "Вплив AI", "що означає AI у вакансіях, чим вони відрізняються і що сталося з ринком"),
        ("/companies", "Компанії", "роботодавці за кількістю вакансій"),
        ("/compare", "Порівняння", "рівень, компанія чи сегмент проти решти ринку"),
        ("/competition", "Конкуренція", "перегляди й відгуки на Djinni"),
        ("/salaries", "Зарплати", "зарплати, вказані в оголошеннях"),
        ("/market", "Інші розрізи", "ролі, формат роботи, галузі, досвід, англійська"),
    )),
    ("Дані", (
        ("/vacancies", "Вакансії", "список вакансій, перші 200 за фільтрами"),
        ("/quality", "Якість даних", "заповненість полів і покриття джерел"),
        ("/export", "Експорт", "усі файли з вибором періоду"),
        ("/report", "Звіт PDF", "звіт за період"),
        ("/guide", "Як користуватися", "словник, обмеження, поля файлів"),
    )),
)  # fmt: skip


def _base_url() -> str:
    scheme = "https" if request.headers.get("X-Forwarded-Proto") == "https" else request.scheme
    return f"{scheme}://{request.host}"


@app.route("/llms.txt")
def llms_txt():
    """The one address a script or an agent needs: what is here, how fresh it is and where every file lives."""
    text = render_template("llms.txt", base=_base_url(), nav=NAV, tables=export.TABLE_ABOUT, datasets=export.datasets())
    return Response(text, mimetype="text/plain")


@app.route("/robots.txt")
def robots_txt():
    return Response(
        # the two expensive builds are for a person's click, not for a crawler following links
        "User-agent: *\nDisallow: /report.pdf\nDisallow: /export/all.zip\n"
        f"# дані для програмного читання: {_base_url()}/llms.txt\n",
        mimetype="text/plain",
    )


@app.context_processor
def common():
    return {
        "scope": request.args.get("scope", "qa"),
        "types": TYPES,
        "type_": request.args.get("type", ""),
        "no_deftech": request.args.get("deftech") == "no",
        "type_note": type_note,
        "last_collect": last_collect,
        "utc": UTC,
        "path": request.path,
        "nav": NAV,
        "qs": qs,
        "from_": request.args.get("from", ""),
        "to_": request.args.get("to", ""),
        "presets": presets(),
        "custom_period": _custom_period(),
        "dou_reports": DOU_SALARY_REPORTS,
        "benchmarks": stats.BENCHMARKS,
        "widened": widened,
        "page_help": guide.HELP.get(request.endpoint),
    }


# ------------------------------------------------------------------------------------------------ errors
ERRORS = {
    400: ("Не той запит", "Дата має бути у форматі РРРР-ММ-ДД, а початок періоду — не пізніше за кінець."),
    404: ("Сторінку не знайдено", "Такої сторінки немає: можливо, вакансію чи навичку вже прибрано з вибірки."),
    500: ("Щось зламалося", "Сервер не зміг побудувати сторінку. Спробуйте ще раз за хвилину."),
    503: ("База зараз недоступна", "Не вдалося прочитати дані. Зазвичай допомагає повторити за кілька секунд."),
}


def _error(code, text=None):
    title, default = ERRORS[code]
    return render_template("error.html", code=code, title=title, text=text or default), code


@app.errorhandler(400)
def bad_request(_exc):
    return _error(400)


@app.errorhandler(404)
def not_found(_exc):
    return _error(404)


@app.errorhandler(503)
def unavailable(exc):
    return _error(503, exc.description if "DATABASE_URL" in str(exc.description) else None)


@app.errorhandler(psycopg.OperationalError)
def database_down(exc):
    app.logger.error("database unavailable: %s", type(exc).__name__)  # the message can carry the connection string
    return _error(503)


@app.errorhandler(500)
def server_error(_exc):
    return _error(500)


# ------------------------------------------------------------------------------------------------ pages
@app.route("/")
def overview():
    c, f, rows = scoped()
    o, info = stats.overview(rows), stats.group_info(rows)
    s = stats.stacks(rows)
    fw = [
        {
            "name": m["framework"],
            "n": m["total"],
            "pct": stats.pct(m["total"], s["automation_groups"]),
            "of": s["automation_groups"],
            "href": f"/skills/{m['framework']}{qs()}",
        }
        for m in s["matrix"]
    ]
    m, a = stats.market(rows), stats.ai(rows)
    skills = stats.skill_table(rows)["rows"][:10]
    share = lambda name: stats.pct(sum(1 for g in info.values() if name in g["skills"]), len(info))
    finished = next((r[3] for r in c["runs"] if r[4] == "ok" and r[3]), None)
    age = (datetime.now(UTC) - finished).total_seconds() / 3600 if finished else 0
    kpis = {
        "auto_pct": share("Test automation"),
        "manual_pct": share("Manual testing"),
        "auto_n": s["automation_groups"],
        "groups": len(info),
        "listings": len(rows),
        "companies": len({g["employer"] for g in info.values() if g["employer"]}),
    }
    return render_template(
        "overview.html",
        k=kpis,
        stale=round(age) if age > STALE_HOURS else None,
        f=f,
        # the split of AI by industry is one card here: "ai" says all three shares
        findings=[x for x in export.insights(rows, c["market"], a) if x["key"] != "ai_software"],
        ai=a,
        fw=fw,
        m=m,
        skills=[
            {"name": r["skill"], "n": r["groups"], "pct": r["pct"], "href": f"/skills/{r['skill']}{qs()}"}
            for r in skills
        ],
        tl=stats.timeline(rows),
        total=len(info),
        period=period_label(f),
        src=[
            {"name": x["source"], "n": x["groups"], "pct": stats.pct(x["groups"], len(info))} for x in o["per_source"]
        ],
    )


def _day_changes():
    """-> (corpus, finish of the last successful run, stats.changes) for the chosen scope; 404 before the first run."""
    c, as_of = corpus(), last_collect()
    if not as_of:
        abort(404)
    f = filters()
    rows = stats.in_scope(stats.of_type(c["rows"], f["type"], f["no_deftech"]), f["qa_only"])
    return c, as_of, stats.changes(rows, as_of, start=stats.backfill_end(c["rows"]))


@app.route("/new")
def new():
    c, as_of, d = _day_changes()
    newest = lambda rs: sorted(rs, key=lambda r: r["published"] or r["first_seen"], reverse=True)
    return render_template(
        "new.html",
        as_of=as_of,
        since=d["since"],
        groups=[
            ("Нові вакансії", "new", newest(d["new"])),
            ("Вперше побачені, але опубліковані раніше", "older", newest(d["older"])),
            ("Нові оголошення вже відомих вакансій", "again", newest(d["again"])),
            ("Не бачили вже добу", "gone", newest(d["gone"])),
        ],
        coverage=stats.quality([], c["coverage"])["coverage"],
    )


@app.route("/new.json")
def new_json():
    """The same as /new in one file for a script or an agent: the listings with their facts, no vacancy texts."""
    c, as_of, d = _day_changes()
    cols, rows = export.listings(None, c["rows"], None, None, None)
    by_key = {(r[0], r[1]): dict(zip(cols, r)) for r in rows}
    body = {
        "data_as_of": as_of,
        "since": d["since"],
        "scope": "qa" if filters()["qa_only"] else "all",
        "company_type": filters()["type"] or None,
        "without_deftech": filters()["no_deftech"],
        "sources_last_run": stats.quality([], c["coverage"])["coverage"],
        "coverage_changes": [{"first_collected": since, "added": what} for since, what in c.get("widened", [])],
        "note": "new and older hold one listing per vacancy; again is a new listing of a vacancy already known; gone means not seen on any site for a day; a saturated or failed query means a source was not read in full",
        **{k: [by_key[(r["source"], r["id"])] for r in d[k]] for k in ("new", "older", "again", "gone")},
    }
    return Response(json.dumps(body, ensure_ascii=False, default=lambda v: v.isoformat()), mimetype="application/json")


@app.route("/skills")
def skills():
    _c, _f, rows = scoped()
    cat = request.args.get("cat")
    h = stats.skill_history(rows)
    lines = [("ai", "Просять AI", h["ai"])]
    lines += [(n.lower(), n, h["skills"][n]) for n in ("Playwright", "Python", "TypeScript") if n in h["skills"]]
    return render_template(
        "skills.html",
        t=stats.skill_table(rows, cat),
        cat=cat,
        history=stats.history_lines(h, {k: counts for k, _n, counts in lines}),
        series=[[k, name, i % 2 == 1] for i, (k, name, _c) in enumerate(lines)],
        unit=h["unit"],
    )


@app.route("/skills/<path:name>")
def skill(name):
    c, _f, rows = scoped()
    found = stats.skill_vacancies(rows, name)
    if not found:
        if not any(name in r["skills"] for r in c["rows"]):
            abort(404)
        return render_template("skill.html", name=name, rows=[], groups=0)  # the filters left none of it
    co, groups = stats.co_skills(rows, name)
    h = stats.skill_history(rows)
    return render_template(
        "skill.html",
        name=name,
        rows=found,
        co=co,
        groups=groups,
        asked=next(x for x in stats.skill_table(rows)["rows"] if x["skill"] == name),
        history=stats.history_lines(h, {"skill": h["skills"].get(name, [0] * len(h["days"]))}),
        unit=h["unit"],
    )


@app.route("/market")
def market():
    _c, _f, rows = scoped()
    return render_template("market.html", m=stats.market(rows))


@app.route("/levels")
def levels():
    _c, _f, rows = scoped()
    t = stats.skills_by_level(rows)
    top = t["rows"][:12]
    cmp_data = {
        "levels": [[n, c] for n, c in t["levels"]],
        "skills": {r["skill"]: [c["pct"] for c in r["cells"]] for r in top},
    }
    return render_template("levels.html", t=t, top=top, cmp_json=json.dumps(cmp_data, ensure_ascii=False))


@app.route("/stacks")
def stacks():
    _c, _f, rows = scoped()
    return render_template("stacks.html", s=stats.stacks(rows))


@app.route("/ai")
def ai():
    c, _f, rows = scoped()
    y, a = trends.year(c["market"]), stats.ai(rows)
    ai_ml = {"ai": (trends.AI_ML, "", "vacancies"), "all": ("", "", "vacancies")}
    return render_template(
        "ai.html",
        a=a,
        findings=[x for x in stats.ai_findings(rows, a) if x["key"] != "ai_software"],  # the table above says it
        roles=stats.AI_ROLES,
        measured=ai_role.MEASURED,
        y=y,
        # both lines start from 100 at the year-ago months, because one is forty times bigger than the other
        growth=trends.lines(c["market"], ai_ml, base=y["before"]) if y else None,
    )


@app.route("/trends", endpoint="trends")
def trends_page():
    market = corpus()["market"]
    y = trends.year(market)
    qa, everything = (trends.QA, "", "vacancies"), ("", "", "vacancies")
    rate = "applications_per_vacancy"
    balance, fits = trends.balance(market), trends.qa_fit(market)
    return render_template(
        "trends.html",
        y=y,
        findings=trends.findings(market),
        balance=balance,
        volume=trends.lines(market, {"qa": qa, "all": everything}, base=y["before"]) if y else None,
        rates=trends.lines(market, {"qa": (trends.QA, "", rate), "all": ("", "", rate)}),
        # the map of the market: how demand changed against how crowded a vacancy is; the table below has the same figures
        chart=[
            {
                "name": x["category"],
                "x": x["pct"],
                "y": x["applications"],
                "n": x["now"],
                "main": x["category"] == trends.QA,
            }
            for x in y["categories"]
            if x["applications"]
        ]
        if y
        else [],
        defence=trends.shares(market, {"qa": trends.QA, "all": ""}, trends.DEFENCE),
        remote=trends.shares(market, {"qa": trends.QA, "all": ""}, trends.REMOTE),
        fits=fits,
        bands=trends.pay_bands(fits),
        pay=[b for b in balance if b["key"].startswith("qa_") and b["want_low"] and b["low"] and b["high"]],
        # offered pay against how crowded a vacancy is; the table below the chart has the same figures
        niches=[
            {
                "name": b["name"],
                "x": round((b["low"] + b["high"]) / 2),
                "y": b["applications"],
                "n": b["vacancies"],
                "main": b["key"].startswith("qa_"),
            }
            for b in balance
            if b["key"] and b["low"] and b["high"] and b["applications"]
        ],
        djinni=trends.lines(market, {"manual": ("qa_manual", "", rate), "auto": ("qa_automation", "", rate)}, "djinni"),
    )


@app.route("/companies")
def companies():
    _c, _f, rows = scoped()
    every = stats.companies(rows, 10**6)
    return render_template(
        "companies.html",
        rows=every[:60],
        total=len(every),
        rows_deftech=sum(1 for c in every if c["deftech"]),
        typed=sum(1 for c in every if c["type"]),
        hidden=sum(1 for i in stats.group_info(rows).values() if i["company"] != "?" and not i["employer"]),
    )


@app.route("/compare")
def compare():
    _c, _f, rows = scoped()
    by = request.args.get("by", "level")
    if by not in stats.SEGMENTS:
        abort(404)
    values = stats.segment_values(rows, by)
    value = request.args.get("v", "")
    if value not in {v for v, _n in values}:  # the kind of segment changed, or the period no longer has this value
        value = values[0][0] if values else ""
    return render_template(
        "compare.html",
        by=by,
        value=value,
        values=values,
        kinds={k: label for k, (label, _key) in stats.SEGMENTS.items()},
        d=stats.compare(rows, by, value) if value else None,
    )


@app.route("/companies/<path:name>")
def company(name):
    c, _f, rows = scoped()
    d = stats.compare(rows, "company", name)
    if not d["n"]:
        if not any(r["company"] == name for r in c["rows"]):
            abort(404)
        d = None  # the filters left none of its vacancies
    return render_template("compare.html", by="company", value=name, d=d, single=True)


@app.route("/competition")
def competition():
    _c, _f, rows = scoped()
    comp = stats.competition(rows)
    pts = [
        {
            "x": r["views"],
            "y": r["applications"],
            "t": r["title"][:48],
            "c": r["company"],
            "cat": r["work_format"] or "формат не вказано",
        }
        for r in rows
        if r["source"] == "djinni" and r["window"] == 30 and r["views"] is not None and r["applications"] is not None
    ]
    return render_template("competition.html", c=comp, pts_json=json.dumps(pts, ensure_ascii=False), n_pts=len(pts))


@app.route("/salaries")
def salaries():
    _c, _f, rows = scoped()
    lv = [{"name": "$" * x["name"], "n": x["n"], "pct": x["pct"]} for x in stats.salary_levels(rows)]
    return render_template("salaries.html", m=stats.market(rows), levels=lv)


def data_dictionary():
    """(title, file name, [(column, meaning)]) of every dataset. The column lists are kept in step by a test."""
    return [
        (export.DATASETS[name][0], name, [(c, guide.describe(c)) for c in columns])
        for name, columns in export.COLUMN_NAMES.items()
    ]


@app.route("/guide")
def guide_page():
    return render_template(
        "guide.html",
        questions=guide.QUESTIONS,
        terms=guide.TERMS,
        limits=guide.LIMITS,
        examples=guide.SQL_EXAMPLES,
        dictionary=data_dictionary(),
        root=request.url_root,
    )


@app.route("/quality")
def quality():
    c, _f, rows = scoped()
    return render_template("quality.html", q=stats.quality(rows, c["coverage"]), space=c.get("storage"))


PAGE = 200


@app.route("/vacancies")
def vacancies():
    c, _f, rows = scoped()
    q, source = request.args.get("q", "").lower(), request.args.get("source", "")
    level, remote = request.args.get("level", ""), request.args.get("remote") == "1"
    deferment = request.args.get("deferment") == "1"
    within = request.args.get("age", type=int)  # published in the last N days; a listing without a date never matches
    now, role = datetime.now(UTC), request.args.get("role", "")
    in_role = {gid for gid, g in stats.group_info(rows).items() if role in stats.roles_of(g)[0]} if role else ()
    found = [
        r
        for r in rows
        if (not source or r["source"] == source)
        and (not q or q in r["title"].lower() or q in r["company"].lower())
        and (not level or level in [stats.LEVEL_NAMES[x] for x in r["levels"]])
        and (not remote or r["remote"])
        and (not deferment or r["deferment"])
        and (not role or r["group"] in in_role)
        and (within is None or (r["published"] is not None and stats.age_days(r["published"], now) <= within))
    ]
    pages = max(1, -(-len(found) // PAGE))
    page = min(max(request.args.get("page", 1, type=int), 1), pages)
    return render_template(
        "vacancies.html",
        rows=stats.by_date(found, stats.backfill_end(c["rows"]))[(page - 1) * PAGE : page * PAGE],
        page=page,
        pages=pages,
        first=(page - 1) * PAGE + 1,
        age=within,
        total=len(found),
        q=q,
        source=source,
        level=level,
        role=role,
        roles=stats.ROLE_NAMES,
        levels=list(stats.LEVEL_NAMES.values()),
        remote=remote,
        deferment=deferment,
        asked=stats.skill_table(found)["rows"][:10],
        groups=len({r["group"] for r in found}),
    )


@app.route("/vacancy/<source>/<ext>")
def vacancy(source, ext):
    c = corpus()
    row = next((r for r in c["rows"] if r["source"] == source and r["id"] == ext), None)
    if row is None:
        abort(404)
    same = [r for r in c["rows"] if r["group"] == row["group"] and r is not row]
    values = stats.group_values(same).get(row["group"], {})
    borrowed = [
        (label, value, sources)
        for field, label in stats.SHARED_FACTS.items()
        for value, sources in values.get(field, {}).items()
        if value != row[field]
    ]
    return render_template("vacancy.html", r=row, same=same, borrowed=borrowed)


# ------------------------------------------------------------------------------------------------ downloads
def _qa_keys(c, f):
    if not f["qa_only"] and not type_label(f):
        return None
    rows = stats.of_type(c["rows"], f["type"], f["no_deftech"])
    return {(r["source"], r["id"]) for r in stats.in_scope(rows, f["qa_only"])}


def _file(body, mimetype, filename):
    """`body` is bytes or an iterator of byte chunks (streamed, so the size is not limited by the host's response cap)."""
    # text opens as text for whoever fetches the address; a person still downloads it, the links say `download`
    how = "inline" if mimetype == "text/csv" else "attachment"
    return Response(body, mimetype=mimetype, headers={"Content-Disposition": f'{how}; filename="{filename}"'})


def _streamed(make, conn):
    """Start a streamed download that owns `conn`. The first chunk is produced before the response starts, so a failing
    query is a 500 and not a silently truncated file; the connection is closed when the stream ends or is dropped."""
    try:
        it = make()
        first = next(it)
    except BaseException:
        conn.close()
        raise

    def chunks():
        try:
            yield b""  # consumed right below: close() on a generator that never started would skip the finally
            yield first
            yield from it
        finally:
            conn.close()

    stream = chunks()
    next(stream)
    return stream


def _label():
    return f"{request.args.get('from') or 'start'}_{request.args.get('to') or 'now'}"


def _excel():
    return request.args.get("excel") == "1"


def _csv(name, cols, rows):
    return _file(export.to_csv(cols, rows, _excel()), "text/csv", f"qa_skills_{name}_{_label()}.csv")


def _meta(c, f):
    return {
        "generated": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "period": period_label(f),
        "scope": ", ".join(filter(None, ("QA-подібні" if f["qa_only"] else "усі оголошення", type_label(f)))),
        "sources": ", ".join(f["sources"]) or "усі",
        "dict": c["dict"][0] if c["dict"] else "—",
        "dedup": c["match"][1] if c["match"] else "—",
    }


@app.route("/export")
def export_page():
    f = filters()
    counts = {}  # only for a chosen period: without one the page needs no database and opens when it is down
    if request.args.get("from") or request.args.get("to"):
        c, conn = corpus(), connect()
        try:
            counts = {
                n: export.count(conn, n, c["rows"], f["start"], f["end"], f["sources"], _qa_keys(c, f))
                for n in export.DATASETS
            }
        finally:
            conn.close()
    return render_template(
        "export.html",
        datasets=export.datasets(),
        tables=export.TABLE_ABOUT,
        excel=_excel(),
        counts=counts,
        sources=export.SOURCES,
        chosen=f["sources"],
    )


@app.route("/export/<name>.csv")
def export_csv(name):
    if name not in export.DATASETS:
        abort(404)
    f, c, conn, excel = filters(), corpus(), connect(), _excel()

    def rows():
        cols, data_rows = export.dataset(
            conn, name, c["rows"], f["start"], f["end"], f["sources"], _qa_keys(c, f), stream=True
        )
        return export.csv_chunks(cols, data_rows, excel=excel)

    return _file(_streamed(rows, conn), "text/csv", f"qa_skills_{name}_{_label()}.csv")


@app.route("/export/all.zip")
def export_zip():
    f, c, conn = filters(), corpus(), connect()
    zipped = _streamed(
        lambda: export.bundle(
            conn, c["rows"], f["start"], f["end"], f["sources"], _qa_keys(c, f), _meta(c, f), c["market"]
        ),
        conn,
    )
    return _file(zipped, "application/zip", f"qa_skills_{_label()}.zip")


@app.route("/table/<name>.csv")
def table_csv(name):
    if name not in export.TABLES:
        abort(404)
    c, f, rows = scoped()
    rows = [r for r in rows if not f["sources"] or r["source"] in f["sources"]]
    return _csv(name, *export.table(name, rows, c["market"]))


@app.route("/report")
def report_page():
    c, f = corpus(), filters()
    rows = chosen(c, f)
    rows = [r for r in rows if not f["sources"] or r["source"] in f["sources"]]
    return render_template(
        "report.html",
        n=len(rows),
        groups=len(stats.group_info(rows)),
        sources=export.SOURCES,
        chosen=f["sources"],
        period=period_label(f),
    )


@app.route("/report.pdf")
def report_pdf():
    from corpus_ui import report  # a third of the start-up time, and only this address needs it

    c, f = corpus(), filters()
    rows = chosen(c, f)
    rows = [r for r in rows if not f["sources"] or r["source"] in f["sources"]]
    return _file(
        report.build(rows, c["coverage"], _meta(c, f), c["market"]),
        "application/pdf",
        f"qa_skills_report_{_label()}.pdf",
    )
