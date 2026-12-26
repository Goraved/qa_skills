import json
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest

from corpus_ui import app as ui
from corpus_ui import data, snapshot


class Conn:
    def close(self):
        pass


@pytest.fixture
def site(monkeypatch):
    """The site over a fake database: `state` says what it holds, `calls` what was asked of it."""
    state, calls = {"mark": "a", "stored": True, "down": False}, []

    def connect():
        calls.append("connect")
        time.sleep(0.02)
        if state["down"]:
            raise psycopg.OperationalError("down")
        return Conn()

    def corpus(name):
        calls.append(name)
        return {"rows": [], "runs": [], "name": f"{name} {state['mark']}"}

    monkeypatch.setattr(ui, "connect", connect)
    monkeypatch.setattr(snapshot, "fingerprint", lambda _c: state["mark"])
    monkeypatch.setattr(snapshot, "stored", lambda _c, _m: corpus("stored") if state["stored"] else None)
    monkeypatch.setattr(data, "load", lambda _c: corpus("full"))
    monkeypatch.setattr(ui, "_cache", {"at": 0, "value": None})
    return state, calls


def expire():
    ui._cache["at"] = 0


def test_many_readers_make_one_load_and_unchanged_data_none(site):
    _state, calls = site
    with ThreadPoolExecutor(12) as pool:
        assert {c["name"] for c in pool.map(lambda _: ui.corpus(), range(12))} == {"stored a"}
    assert calls == ["connect", "stored"]
    expire()
    ui.corpus()
    assert calls == ["connect", "stored", "connect"]  # the fingerprint is the same, so nothing is read again


def test_readers_do_not_wait_for_the_refresh(site, monkeypatch):
    ui.corpus()
    expire()
    entered, leave = threading.Event(), threading.Event()
    monkeypatch.setattr(ui, "_reload", lambda: (entered.set(), leave.wait(5)))
    slow = threading.Thread(target=ui.corpus)
    slow.start()
    assert entered.wait(5) and ui.corpus()["name"] == "stored a"  # answered while the other one is still asking
    leave.set()
    slow.join()


def test_a_collection_run_does_not_rebuild_the_corpus_every_minute(site):
    state, calls = site
    ui.corpus()
    state.update(mark="b", stored=False)  # new rows are coming in, the snapshot of them is not stored yet
    expire()
    assert ui.corpus()["name"] == "stored a" and "full" not in calls
    ui._cache["behind"] -= ui.CATCH_UP_SECONDS  # the snapshot never came
    expire()
    assert ui.corpus()["name"] == "full b"
    state.update(mark="c", stored=True)
    expire()
    assert ui.corpus()["name"] == "stored c"


def test_a_dead_database_leaves_the_last_copy_and_is_not_asked_by_everyone(site):
    state, calls = site
    state["down"] = True
    for _ in range(3):
        with pytest.raises(psycopg.OperationalError):
            ui.corpus()
    assert calls == ["connect"]
    state["down"] = False
    ui._cache["failed"] = 0
    ui.corpus()
    state["down"] = True
    expire()
    assert ui.corpus()["name"] == "stored a"


def test_a_page_is_rendered_once_a_minute_and_not_sent_twice(site, monkeypatch):
    rendered = []
    real = ui.render_template
    monkeypatch.setattr(ui, "render_template", lambda *a, **k: (rendered.append(a[0]), real(*a, **k))[1])
    ui.corpus()
    client = ui.app.test_client()
    first, again = client.get("/guide"), client.get("/guide")
    assert rendered == ["guide.html"] and first.data == again.data
    for header in ("Cache-Control", "Content-Type", "X-Robots-Tag", "ETag"):
        assert first.headers[header] == again.headers[header], header
    same = client.get("/guide", headers={"If-None-Match": first.headers["ETag"]})
    assert same.status_code == 304 and same.data == b"" and "s-maxage" in same.headers["Cache-Control"]
    assert client.get("/guide?scope=all").data != first.data  # another address is another page
    ui._cache["pages"] = OrderedDict()  # as after new data
    client.get("/guide")
    assert rendered == ["guide.html"] * 3
    for i in range(ui.PAGES_MAX + 5):
        client.get(f"/guide?x={i}")
    assert len(ui._cache["pages"]) == ui.PAGES_MAX
    client.get("/no-such-page")
    assert "/no-such-page" not in {key[1] for key in ui._cache["pages"]}


def test_styles_and_script_carry_the_version_that_the_long_cache_needs(site):
    ui.corpus()
    page = ui.app.test_client().get("/guide").get_data(as_text=True)
    assert f"/static/ui.css?v={ui.ASSETS}" in page and f"/static/ui.js?v={ui.ASSETS}" in page
    rules = json.loads(Path("vercel.json").read_text())["headers"]
    long = [r for r in rules if "immutable" in r["headers"][0]["value"]]
    assert all("fonts" in r["source"] or r["has"] == [{"type": "query", "key": "v"}] for r in long)
    assert "?scope=qa" not in page  # the default scope has one address, so it is cached once
