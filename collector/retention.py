"""Free space by removing what can be recomputed or was only a repeat. Raw texts and listings are never removed.

`python -m collector.retention`                       what would be removed (changes nothing)
`python -m collector.retention --apply --backup DIR`  remove it; DIR must be a backup taken just before, and every
                                                      table to be changed must still match it byte for byte

Removed: skill rows of dictionary versions older than the current and the previous one (their totals stay in
skill_version_summary), duplicate-matching runs older than the last three, and, for listing metrics older than 30 days,
all but the last observation of a day.
"""

import argparse
import os
import sys
from pathlib import Path

from psycopg import sql

from collector import backup, db

KEEP_DICT_VERSIONS = 2
KEEP_MATCH_RUNS = 3
OBSERVATION_DAYS = 30

_OLD_VERSIONS = "select dict_version from skill_dictionary_versions order by loaded_at desc offset " + str(
    KEEP_DICT_VERSIONS
)
_OLD_RUNS = "select match_run_id from vacancy_match_runs order by match_run_id desc offset " + str(KEEP_MATCH_RUNS)
_OLD_OBSERVATIONS = (
    "select id from (select id, row_number() over (partition by source, external_id, "
    "(observed_at at time zone 'UTC')::date order by observed_at desc, id desc) as n "
    "from vacancy_metric_observations where observed_at < now() - make_interval(days => "
    + str(OBSERVATION_DAYS)
    + ")) x where n > 1"
)
# table -> how many of its rows would go; skill_hits leave with their analysis row (on delete cascade)
_COUNTS = {
    "skill_hits": "select count(*) from skill_hits h join vacancy_text_analysis a using (analysis_id) "
    f"where a.dict_version in ({_OLD_VERSIONS})",
    "vacancy_text_analysis": f"select count(*) from vacancy_text_analysis where dict_version in ({_OLD_VERSIONS})",
    "vacancy_match_decisions": f"select count(*) from vacancy_match_decisions where match_run_id in ({_OLD_RUNS})",
    "vacancy_match_groups": f"select count(*) from vacancy_match_groups where match_run_id in ({_OLD_RUNS})",
    "vacancy_match_runs": f"select count(*) from vacancy_match_runs where match_run_id in ({_OLD_RUNS})",
    "vacancy_metric_observations": f"select count(*) from ({_OLD_OBSERVATIONS}) o",
}


def plan(conn) -> dict[str, int]:
    return {table: conn.execute(query).fetchone()[0] for table, query in _COUNTS.items()}


def unarchived(conn, archive: Path, tables) -> list[str]:
    """Why `archive` is not good enough to delete from `tables`; empty = it holds exactly their current rows."""
    problems = backup.verify(archive)
    if problems:
        return problems
    manifest = backup.manifest(archive)
    for table in tables:
        meta = manifest["tables"].get(table)
        if not meta or backup.checksum(conn, table, meta["columns"]) != (meta["rows"], meta["sha256"]):
            problems.append(f"{table}: changed since the backup, or missing from it")
    return problems


def apply(conn, archive: Path) -> dict[str, int]:
    conn.commit()
    with conn.transaction():
        counts = plan(conn)
        touched = [t for t, n in counts.items() if n]
        for table in touched:  # nobody writes between the comparison with the archive and the delete
            conn.execute(sql.SQL("lock table {} in exclusive mode").format(sql.Identifier(table)))
        problems = unarchived(conn, archive, touched)
        if problems:
            raise RuntimeError("; ".join(problems))
        conn.execute(
            "insert into skill_version_summary(dict_version, skill_id, listings, mentions) "
            "select a.dict_version, h.skill_id, count(distinct (a.source, a.external_id)), sum(h.mentions) "
            "from skill_hits h join vacancy_text_analysis a using (analysis_id) "
            f"where a.dict_version in ({_OLD_VERSIONS}) group by 1, 2 on conflict do nothing"
        )
        conn.execute(f"delete from vacancy_text_analysis where dict_version in ({_OLD_VERSIONS})")
        for table in ("vacancy_match_decisions", "vacancy_match_groups", "vacancy_match_runs"):
            conn.execute(f"delete from {table} where match_run_id in ({_OLD_RUNS})")
        conn.execute(f"delete from vacancy_metric_observations where id in ({_OLD_OBSERVATIONS})")
    conn.commit()
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--backup", type=Path, help="folder written by `python -m collector.backup dump`")
    args = ap.parse_args(argv)
    if args.apply and not args.backup:
        ap.error("--apply needs --backup DIR")
    with db.connect(os.environ["DATABASE_URL"]) as conn:
        counts = plan(conn) if not args.apply else apply(conn, args.backup)
    for table, n in counts.items():
        print(f"{'removed' if args.apply else 'would remove'} {n:8} rows from {table}")
    if args.apply:
        print("Space returns to the files after Postgres vacuums; `vacuum full <table>` returns it at once.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
