"""Local analytics UI over the corpus in Postgres: `python -m corpus_ui` (DATABASE_URL in the environment)."""
import os
import time

from flask import Flask, abort, render_template, request

from collector import db
from corpus_ui import data, stats

app = Flask(__name__)
_cache = {"at": 0, "value": None}


def corpus():
    """One snapshot per 60 s; the corpus changes a few times a day."""
    if time.time() - _cache["at"] > 60 or request.args.get("refresh"):
        conn = db.connect(os.environ["DATABASE_URL"])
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
    return render_template("skill.html", name=name, rows=found)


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


@app.route("/vacancy/<source>/<ext>")
def vacancy(source, ext):
    c = corpus()
    row = next((r for r in c["rows"] if r["source"] == source and r["id"] == ext), None)
    if row is None:
        abort(404)
    same = [r for r in c["rows"] if r["group"] == row["group"] and r is not row]
    return render_template("vacancy.html", r=row, same=same)

