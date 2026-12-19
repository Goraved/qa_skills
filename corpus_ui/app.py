"""Local analytics UI over the corpus in Postgres: `python -m corpus_ui` (DATABASE_URL in the environment)."""

import hmac
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from flask import Flask, Response, abort, render_template, request, send_from_directory

from collector import db
from corpus_ui import data, export, report, stats

ROOT = Path(__file__).resolve().parent.parent
# Static files live in public/ because Vercel serves that folder from its CDN; Flask serves the same folder locally.
app = Flask(__name__, static_folder=str(ROOT / "public" / "static"))
_cache = {"at": 0, "value": None}
DOU_SALARY_REPORTS = (
    ("Літо 2026", "https://dou.ua/lenta/articles/salary-report-qa-summer-2026/"),
    ("Літо 2025", "https://dou.ua/lenta/articles/salary-report-qa-summer-2025/"),
)


@app.before_request
def gate():
    """The deployed site holds raw vacancy texts, so it is private: HTTP Basic with UI_PASSWORD (any user name).
    On Vercel a missing password closes the site instead of opening it; locally it stays open."""
    password = os.environ.get("UI_PASSWORD")
    if not password:
        return Response("UI_PASSWORD is not set", 503) if os.environ.get("VERCEL") else None
    auth = request.authorization
    if auth and hmac.compare_digest((auth.password or "").encode(), password.encode()):
        return None
    return Response("Потрібен пароль", 401, {"WWW-Authenticate": 'Basic realm="QA SKILLS", charset="UTF-8"'})


@app.after_request
def private(resp):
    if request.endpoint != "static":
        resp.headers.setdefault("Cache-Control", "private, no-store")
        resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    return resp


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(ROOT / "public", "favicon.ico", mimetype="image/x-icon", max_age=86400)


def connect():
    return db.connect(os.environ["DATABASE_URL"])


def corpus():
    """One snapshot per 60 s; the corpus changes a few times a day."""
    if time.time() - _cache["at"] > 60 or request.args.get("refresh"):
        conn = connect()
        try:
            _cache["value"] = data.load(conn)
        finally:
            conn.close()
        _cache["at"] = time.time()
    return _cache["value"]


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
    }


def scoped():
    """-> (corpus, filters, rows): listings in the chosen scope that were active in the chosen period."""
    c, f = corpus(), filters()
    rows = stats.in_scope(stats.filter_period(c["rows"], f["start"], f["end"]), f["qa_only"])
    return c, f, rows


def period_label(f):
    fmt = lambda d: d.strftime("%d.%m.%Y")
    if f["start"] and f["end"]:
        return f"{fmt(f['start'])} – {fmt(f['end'] - timedelta(days=1))}"
    if f["start"]:
        return f"від {fmt(f['start'])}"
    return f"до {fmt(f['end'] - timedelta(days=1))}" if f["end"] else "весь час"


def qs(**over):
    """The current scope and period as a query string, so navigation keeps them; `over` adds or replaces keys."""
    p = {
        "scope": request.args.get("scope", "qa"),
        "from": request.args.get("from", ""),
        "to": request.args.get("to", ""),
    }
    p.update(over)
    return "?" + urlencode({k: v for k, v in p.items() if v not in ("", None)})


@app.template_filter("uk")
def uk(value):
    """Decimal comma for Ukrainian readers: 28.7% -> 28,7%."""
    return re.sub(r"(?<=\d)\.(?=\d)", ",", str(value))


@app.template_filter("thousands")
def thousands(value):
    return f"{value:,}".replace(",", " ") if isinstance(value, int) else value


@app.context_processor
def common():
    return {
        "scope": request.args.get("scope", "qa"),
        "path": request.path,
        "qs": qs,
        "from_": request.args.get("from", ""),
        "to_": request.args.get("to", ""),
        "dou_reports": DOU_SALARY_REPORTS,
    }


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
            "href": f"/skills/{m['framework']}{qs()}",
        }
        for m in s["matrix"]
    ]
    m = stats.market(rows)
    skills = stats.skill_table(rows)["rows"][:15]
    last = c["runs"][0] if c["runs"] else None
    kpis = {
        "groups": len(info),
        "listings": len(rows),
        "companies": len({g["company"] for g in info.values() if g["company"] != "?"}),
        "cross": o["cross_groups"],
        "cross_pct": stats.pct(o["cross_groups"], len(info)),
    }
    return render_template(
        "overview.html",
        c=c,
        o=o,
        k=kpis,
        f=f,
        last=last,
        findings=stats.insights(rows),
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


@app.route("/skills")
def skills():
    _c, _f, rows = scoped()
    cat = request.args.get("cat")
    return render_template("skills.html", t=stats.skill_table(rows, cat), cat=cat)


@app.route("/skills/<path:name>")
def skill(name):
    _c, _f, rows = scoped()
    found = stats.skill_vacancies(rows, name)
    if not found:
        abort(404)
    co, groups = stats.co_skills(rows, name)
    return render_template("skill.html", name=name, rows=found, co=co, groups=groups)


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
    _c, _f, rows = scoped()
    a = stats.ai(rows)
    return render_template(
        "ai.html",
        a=a,
        ai_levels=[{"name": f"{x['level']} (n={x['n']})", "n": x["k"], "pct": x["pct"]} for x in a["levels"] if x["n"]],
        ai_sources=[
            {"name": x["source"], "n": round(x["n"] * x["pct"] / 100), "pct": x["pct"]} for x in a["by_source"]
        ],
        ai_domains=[
            {"name": x["domain"], "n": round(x["n"] * x["pct"] / 100), "pct": x["pct"]} for x in a["by_domain"]
        ],
    )


@app.route("/companies")
def companies():
    _c, _f, rows = scoped()
    return render_template("companies.html", rows=stats.companies(rows, 60))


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


@app.route("/quality")
def quality():
    c, _f, rows = scoped()
    return render_template("quality.html", q=stats.quality(rows, c["coverage"]))


@app.route("/vacancies")
def vacancies():
    _c, _f, rows = scoped()
    q, source = request.args.get("q", "").lower(), request.args.get("source", "")
    found = [
        r
        for r in rows
        if (not source or r["source"] == source) and (not q or q in r["title"].lower() or q in r["company"].lower())
    ]
    return render_template("vacancies.html", rows=found[:300], total=len(found), q=q, source=source)


@app.route("/vacancy/<source>/<ext>")
def vacancy(source, ext):
    c = corpus()
    row = next((r for r in c["rows"] if r["source"] == source and r["id"] == ext), None)
    if row is None:
        abort(404)
    same = [r for r in c["rows"] if r["group"] == row["group"] and r is not row]
    return render_template("vacancy.html", r=row, same=same)


# ------------------------------------------------------------------------------------------------ downloads
def _qa_keys(c, f):
    return {(r["source"], r["id"]) for r in c["rows"] if r["qa_like"]} if f["qa_only"] else None


def _file(body, mimetype, filename):
    """`body` is bytes or an iterator of byte chunks (streamed, so the size is not limited by the host's response cap)."""
    return Response(body, mimetype=mimetype, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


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
            yield first
            yield from it
        finally:
            conn.close()

    return chunks()


def _label():
    return f"{request.args.get('from') or 'start'}_{request.args.get('to') or 'now'}"


def _csv(name, cols, rows):
    return _file(export.to_csv(cols, rows), "text/csv", f"qa_skills_{name}_{_label()}.csv")


def _meta(c, f):
    return {
        "generated": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "period": period_label(f),
        "scope": "QA-подібні" if f["qa_only"] else "усі оголошення",
        "sources": ", ".join(f["sources"]) or "усі",
        "dict": c["dict"][0] if c["dict"] else "—",
        "dedup": c["match"][1] if c["match"] else "—",
    }


@app.route("/export")
def export_page():
    f = filters()
    counts = {}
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
        datasets=export.DATASETS,
        tables=list(export.TABLES),
        counts=counts,
        sources=export.SOURCES,
        chosen=f["sources"],
    )


@app.route("/export/<name>.csv")
def export_csv(name):
    if name not in export.DATASETS:
        abort(404)
    f, c, conn = filters(), corpus(), connect()

    def rows():
        cols, data_rows = export.dataset(
            conn, name, c["rows"], f["start"], f["end"], f["sources"], _qa_keys(c, f), stream=True
        )
        return export.csv_chunks(cols, data_rows)

    return _file(_streamed(rows, conn), "text/csv", f"qa_skills_{name}_{_label()}.csv")


@app.route("/export/all.zip")
def export_zip():
    f, c, conn = filters(), corpus(), connect()
    zipped = _streamed(
        lambda: export.bundle(conn, c["rows"], f["start"], f["end"], f["sources"], _qa_keys(c, f), _meta(c, f)), conn
    )
    return _file(zipped, "application/zip", f"qa_skills_{_label()}.zip")


@app.route("/table/<name>.csv")
def table_csv(name):
    if name not in export.TABLES:
        abort(404)
    _c, _f, rows = scoped()
    return _csv(name, *export.TABLES[name](rows))


@app.route("/report")
def report_page():
    c, f = corpus(), filters()
    rows = stats.in_scope(stats.filter_period(c["rows"], f["start"], f["end"]), f["qa_only"])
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
    c, f = corpus(), filters()
    rows = stats.in_scope(stats.filter_period(c["rows"], f["start"], f["end"]), f["qa_only"])
    rows = [r for r in rows if not f["sources"] or r["source"] in f["sources"]]
    return _file(report.build(rows, c["coverage"], _meta(c, f)), "application/pdf", f"qa_skills_report_{_label()}.pdf")
