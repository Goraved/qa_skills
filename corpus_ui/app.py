"""Local analytics UI over the corpus in Postgres: `python -m corpus_ui` (DATABASE_URL in the environment)."""
import os
import time

from flask import Flask, Response, abort, render_template, request

from collector import db
from corpus_ui import data, export, stats

app = Flask(__name__)
_cache = {"at": 0, "value": None}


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


def scoped():
    c = corpus()
    qa_only = request.args.get("scope", "qa") != "all"
    return c, qa_only, stats.in_scope(c["rows"], qa_only)


@app.context_processor
def common():
    return {"scope": request.args.get("scope", "qa"), "path": request.path}


@app.route("/")
def overview():
    c, qa_only, rows = scoped()
    return render_template("overview.html", c=c, o=stats.overview(rows), everything=stats.overview(c["rows"]),
                           qa_only=qa_only)


@app.route("/skills")
def skills():
    _c, _qa, rows = scoped()
    cat = request.args.get("cat")
    return render_template("skills.html", t=stats.skill_table(rows, cat), cat=cat)


@app.route("/skills/<name>")
def skill(name):
    _c, _qa, rows = scoped()
    found = stats.skill_vacancies(rows, name)
    if not found:
        abort(404)
    co, groups = stats.co_skills(rows, name)
    return render_template("skill.html", name=name, rows=found, co=co, groups=groups)


@app.route("/market")
def market():
    _c, _qa, rows = scoped()
    return render_template("market.html", m=stats.market(rows))


@app.route("/vacancies")
def vacancies():
    _c, _qa, rows = scoped()
    q, source = request.args.get("q", "").lower(), request.args.get("source", "")
    found = [r for r in rows if (not source or r["source"] == source)
             and (not q or q in r["title"].lower() or q in r["company"].lower())]
    return render_template("vacancies.html", rows=found[:200], total=len(found), q=q, source=source)


@app.route("/levels")
def levels():
    _c, _qa, rows = scoped()
    return render_template("levels.html", t=stats.skills_by_level(rows))


@app.route("/stacks")
def stacks():
    _c, _qa, rows = scoped()
    return render_template("stacks.html", s=stats.stacks(rows))


@app.route("/ai")
def ai():
    _c, _qa, rows = scoped()
    return render_template("ai.html", a=stats.ai(rows))


@app.route("/companies")
def companies():
    _c, _qa, rows = scoped()
    return render_template("companies.html", rows=stats.companies(rows, 40))


@app.route("/competition")
def competition():
    _c, _qa, rows = scoped()
    return render_template("competition.html", c=stats.competition(rows))


@app.route("/quality")
def quality():
    c, _qa, rows = scoped()
    return render_template("quality.html", q=stats.quality(rows, c["coverage"]))


@app.route("/vacancy/<source>/<ext>")
def vacancy(source, ext):
    c = corpus()
    row = next((r for r in c["rows"] if r["source"] == source and r["id"] == ext), None)
    if row is None:
        abort(404)
    same = [r for r in c["rows"] if r["group"] == row["group"] and r is not row]
    return render_template("vacancy.html", r=row, same=same)


def _export_args():
    """Validated period, sources and scope from the query string; 400 on anything malformed."""
    try:
        start, end = export.parse_period(request.args.get("from") or None, request.args.get("to") or None)
    except ValueError:
        abort(400, "bad date: use YYYY-MM-DD and from <= to")
    sources = [s for s in request.args.getlist("source") if s in export.SOURCES]
    return start, end, sources, request.args.get("scope", "qa") != "all"


def _dataset(name, start, end, sources, qa_only):
    c = corpus()
    keys = {(r["source"], r["id"]) for r in c["rows"] if r["qa_like"]} if qa_only else None
    conn = connect()
    try:
        return export.dataset(conn, name, c["rows"], start, end, sources, keys)
    finally:
        conn.close()


@app.route("/export")
def export_page():
    start, end, sources, qa_only = _export_args()
    counts = {}
    if request.args.get("from") or request.args.get("to"):
        counts = {n: len(_dataset(n, start, end, sources, qa_only)[1]) for n in export.DATASETS}
    return render_template("export.html", datasets=export.DATASETS, counts=counts, sources=export.SOURCES,
                           chosen=sources, frm=request.args.get("from", ""), to=request.args.get("to", ""))


@app.route("/export/<name>.csv")
def export_csv(name):
    if name not in export.DATASETS:
        abort(404)
    start, end, sources, qa_only = _export_args()
    cols, rows = _dataset(name, start, end, sources, qa_only)
    label = f"{request.args.get('from') or 'start'}_{request.args.get('to') or 'now'}"
    return Response(export.to_csv(cols, rows), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="qa_skills_{name}_{label}.csv"'})
