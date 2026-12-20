"""Backup: a restored archive holds exactly the rows of the source, and damage or a busy target is reported."""

import gzip
import os

from collector import backup, db, skills
from tests.collector.test_dedup import stored
from tests.collector.test_skills import small_dictionary


def empty_schema(conn, name):
    admin = db.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
    admin.execute(f"drop schema if exists {name} cascade")
    admin.execute(f"create schema {name}")
    admin.close()
    return db.connect(os.environ["TEST_DATABASE_URL"], options=f"-c search_path={name}")


def test_round_trip_keeps_every_row_across_time_zones(conn, tmp_path):
    stored(conn)
    skills.analyze(conn, small_dictionary(tmp_path, "word5"))
    manifest = backup.dump(conn, tmp_path / "a")
    assert manifest["tables"]["listings"]["rows"] == 4 and backup.verify(tmp_path / "a") == []
    target = empty_schema(conn, f"r_{os.getpid()}")
    try:
        target.execute("set timezone = 'Asia/Tokyo'")  # the restore must not depend on the session's settings
        target.commit()
        assert backup.restore(target, tmp_path / "a") == []
        for table, meta in manifest["tables"].items():
            assert target.execute(f"select count(*) from {table}").fetchone()[0] == meta["rows"], table
        # new rows after a restore get fresh ids, so the sequences were moved past the restored ones
        run_id = db.start_run(target, "test")
        assert run_id > max(r[0] for r in conn.execute("select run_id from collection_runs"))
        assert "not empty" in backup.restore(target, tmp_path / "a")[0]
    finally:
        target.execute(f"drop schema r_{os.getpid()} cascade")
        target.commit()
        target.close()


def test_verify_reports_a_changed_or_missing_file(conn, tmp_path):
    stored(conn)
    backup.dump(conn, tmp_path / "a")
    with gzip.open(tmp_path / "a" / "listings.csv.gz", "ab") as gz:
        gz.write(b"extra\n")
    (tmp_path / "a" / "raw_items.csv.gz").unlink()
    problems = " ".join(backup.verify(tmp_path / "a"))
    assert "listings: checksum mismatch" in problems and "raw_items: unreadable" in problems
    assert backup.verify(tmp_path / "nowhere") != []
