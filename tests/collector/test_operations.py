"""Space accounting, retention behind a verified backup, and the compact skill schema on existing data."""

from datetime import date, timedelta

import pytest

from collector import backup, db, dedup, health, retention, skills, storage
from tests.collector.test_dedup import stored
from tests.collector.test_skills import small_dictionary


def test_growth_and_days_left_come_from_stored_measurements(conn, monkeypatch):
    assert storage.status(conn)["per_day"] is None
    storage.record(conn, date.today() - timedelta(days=4))
    conn.execute("update storage_stats set db_bytes = db_bytes - 4000")
    storage.record(conn)
    s = storage.status(conn)
    assert s["per_day"] > 0 and s["days_left"] > 0 and s["level"] == "ok"
    monkeypatch.setenv("DB_SIZE_LIMIT_MB", str(s["bytes"] / 1048576 / 0.75))
    monkeypatch.setattr(storage, "MIN_FREE_BYTES", 0)
    assert storage.status(conn)["level"] == "warn" and health.check_space(conn) == []
    monkeypatch.setenv("DB_SIZE_LIMIT_MB", str(s["bytes"] / 1048576))
    assert storage.status(conn)["level"] == "critical" and "limit" in health.check_space(conn)[0]


def analysed(conn, tmp_path, words):
    """Analyse the stored listings with a dictionary of its own version."""
    path = tmp_path / f"{len(words)}"
    path.mkdir()
    skills.analyze(conn, small_dictionary(path, *words))
    conn.execute("update skill_dictionary_versions set loaded_at = clock_timestamp() where loaded_at = now()")
    conn.commit()


def test_retention_deletes_only_after_a_backup_of_exactly_these_rows(conn, tmp_path):
    stored(conn)
    for words in (["word5"], ["word5", "word6"], ["word5", "word6", "word7"]):
        analysed(conn, tmp_path, words)
    facts = dedup.load_facts(conn)
    members, decisions, _ = dedup.build(facts, set(), set())
    for n in range(5):
        dedup.save(conn, facts, members, decisions[: len(decisions) - n % 2])
    counts = retention.plan(conn)
    assert counts["vacancy_text_analysis"] == 4 and counts["skill_hits"] == 4 and counts["vacancy_match_runs"] == 2
    raw = conn.execute("select count(*) from raw_items").fetchone()[0]

    with pytest.raises(RuntimeError, match="no manifest"):
        retention.apply(conn, tmp_path / "none")
    conn.rollback()
    backup.dump(conn, tmp_path / "bk")
    dedup.save(conn, facts, members, decisions[:-1])  # the archive is now older than the data
    with pytest.raises(RuntimeError, match="changed since the backup"):
        retention.apply(conn, tmp_path / "bk")
    conn.rollback()
    backup.dump(conn, tmp_path / "bk")
    assert retention.apply(conn, tmp_path / "bk")["skill_hits"] == 4
    assert retention.plan(conn) == dict.fromkeys(counts, 0)
    assert conn.execute("select count(*) from raw_items").fetchone()[0] == raw
    assert conn.execute("select count(distinct dict_version) from vacancy_skills").fetchone()[0] == 2
    summary = conn.execute("select sum(listings), sum(mentions) from skill_version_summary").fetchone()
    assert summary[0] == 4 and summary[1] >= 4


def test_compact_schema_migration_keeps_every_skill_row(conn):
    """Data written before 008 reads back identically through the views after it."""
    conn.execute("create schema if not exists pre_008")
    conn.execute("set search_path = pre_008")
    before = [f"{n:03}" for n in range(1, 8)]
    db.migrate(conn, only=[p.name for p in db.MIGRATIONS.glob("*.sql") if p.name[:3] in before])
    conn.execute(
        "insert into source_registry(source, host, permission_status, owner_decision) "
        "values ('dou', 'h', 'limited', 'accepted_risk')"
    )
    conn.execute("insert into listings(source, external_id, url, current_hash) values ('dou', '1', 'u', 'h1')")
    conn.execute("insert into skill_dictionary_versions values ('v1', now(), 1)")
    conn.execute("insert into skills(skill_id, name, category, aliases) values (7, 'Seven', 'process', '[]')")
    conn.execute(
        "insert into vacancy_text_analysis values ('dou', '1', 'h1', 'v1', 'feed', 10, 1, now()), "
        "('dou', '1', 'h0', 'v1', 'feed', 10, 1, now())"
    )
    conn.execute(
        "insert into vacancy_skills values ('dou','1','h1','v1',7,'title',2,'evidence one',0), "
        "('dou','1','h0','v1',7,'offer',1,'evidence two',5)"
    )
    query = "select * from vacancy_skills_current order by content_hash, section"
    old = conn.execute(query).fetchall()
    db.migrate(conn)
    assert conn.execute(query).fetchall() == old
    conn.execute("drop schema pre_008 cascade")
    conn.commit()


def test_quality_page_works_before_and_after_the_migration(conn):
    conn.execute("drop table storage_stats")
    assert storage.status(conn)["history"] == []
