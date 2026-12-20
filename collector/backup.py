"""Full copy of the corpus outside the database, without pg_dump (its version must not be older than the server's).

`python -m collector.backup dump DIR`               one gzip CSV per table plus manifest.json (rows, sha256)
`python -m collector.backup verify DIR`             files match the manifest
`python -m collector.backup restore DIR --url URL`  into an EMPTY database, then compare every table with the manifest

DATABASE_URL is the source for `dump`. The archive holds the full texts: keep it private, never in a public repo or a CI
artifact of a public repo.
"""

import argparse
import gzip
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from graphlib import TopologicalSorter
from pathlib import Path

from psycopg import sql

from collector import db

MANIFEST = "manifest.json"


def tables(conn) -> list[str]:
    """Tables of the current schema, referenced ones first, so a restore never meets a missing foreign key."""
    names = [
        r[0]
        for r in conn.execute(
            "select c.relname from pg_class c where c.relkind = 'r' and c.relnamespace = current_schema()::regnamespace "
            "and c.relname <> 'schema_migrations' order by 1"
        )
    ]
    graph = {n: set() for n in names}
    for child, parent in conn.execute(
        "select c.relname, p.relname from pg_constraint k join pg_class c on c.oid = k.conrelid "
        "join pg_class p on p.oid = k.confrelid where k.contype = 'f' and c.relnamespace = current_schema()::regnamespace"
    ):
        if child != parent and child in graph and parent in graph:
            graph[child].add(parent)
    return list(TopologicalSorter(graph).static_order())


def _canonical(conn):
    """The same bytes for the same data on any server: CSV text depends on the session's time zone and date style."""
    conn.execute("set local timezone = 'UTC'")
    conn.execute("set local datestyle = 'ISO, YMD'")
    conn.execute("set local extra_float_digits = 1")


def _columns(conn, table) -> list[str]:
    cur = conn.execute(sql.SQL("select * from {} limit 0").format(sql.Identifier(table)))
    return [d.name for d in cur.description]


def _ordered(table, columns):
    """Rows in a fixed order, so the same data always gives the same checksum."""
    cols = sql.SQL(", ").join(map(sql.Identifier, columns))
    return sql.SQL("select {cols} from {table} order by {cols_text}").format(
        cols=cols,
        table=sql.Identifier(table),
        cols_text=sql.SQL(", ").join(sql.SQL('{}::text collate "C"').format(sql.Identifier(c)) for c in columns),
    )


def manifest(out: Path) -> dict:
    return json.loads((out / MANIFEST).read_text(encoding="utf-8"))


def checksum(conn, table, columns) -> tuple[int, str]:
    """(rows, sha256) of a table as it is now, comparable with its entry in a manifest."""
    _canonical(conn)
    return _copy_out(conn, table, columns, lambda _b: None)


def _copy_out(conn, table, columns, write) -> tuple[int, str]:
    """Stream one table as CSV into `write`; -> (rows, sha256 of the uncompressed bytes)."""
    digest = hashlib.sha256()
    query = sql.SQL("copy ({}) to stdout with (format csv, header true)").format(_ordered(table, columns))
    with conn.cursor() as cur, cur.copy(query) as copy:
        for block in copy:
            data = bytes(block)
            digest.update(data)
            write(data)
        rows = cur.rowcount
    return rows, digest.hexdigest()


def dump(conn, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    conn.commit()
    conn.execute("set transaction isolation level repeatable read")  # one consistent picture across tables
    _canonical(conn)
    manifest = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "migrations": [r[0] for r in conn.execute("select version from schema_migrations order by 1")],
        "tables": {},
    }
    for table in tables(conn):
        columns = _columns(conn, table)
        with gzip.open(out / f"{table}.csv.gz", "wb", compresslevel=9) as gz:
            rows, sha = _copy_out(conn, table, columns, gz.write)
        manifest["tables"][table] = {"rows": rows, "sha256": sha, "columns": columns}
    conn.commit()
    (out / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def verify(out: Path) -> list[str]:
    """Problems with the files themselves; empty = every file is present and unchanged."""
    if not (out / MANIFEST).is_file():
        return [f"no {MANIFEST} in {out}"]
    manifest, problems = json.loads((out / MANIFEST).read_text(encoding="utf-8")), []
    for table, meta in manifest["tables"].items():
        path = out / f"{table}.csv.gz"
        try:
            digest = hashlib.sha256()
            with gzip.open(path, "rb") as gz:
                while block := gz.read(1 << 20):
                    digest.update(block)
        except (OSError, EOFError) as exc:
            problems.append(f"{table}: unreadable ({type(exc).__name__})")
            continue
        if digest.hexdigest() != meta["sha256"]:
            problems.append(f"{table}: checksum mismatch")
    return problems


def restore(conn, out: Path) -> list[str]:
    """Load the archive into an empty, freshly migrated schema and compare every table with the manifest."""
    problems = verify(out)
    if problems:
        return problems
    archive = manifest(out)
    # load into the schema the archive was taken from, then apply the newer migrations to the data
    db.migrate(conn, only=archive["migrations"])
    _canonical(conn)
    order = tables(conn)
    busy = [t for t in order if conn.execute(sql.SQL("select 1 from {} limit 1").format(sql.Identifier(t))).fetchone()]
    if busy:
        conn.rollback()
        return [f"target is not empty: {', '.join(busy)}"]
    for table in order:
        meta = archive["tables"].get(table)
        if not meta:
            continue
        columns = sql.SQL(", ").join(map(sql.Identifier, meta["columns"]))
        query = sql.SQL("copy {} ({}) from stdin with (format csv, header true)").format(sql.Identifier(table), columns)
        with conn.cursor() as cur, cur.copy(query) as copy, gzip.open(out / f"{table}.csv.gz", "rb") as gz:
            while block := gz.read(1 << 20):
                copy.write(block)
    for table, column in conn.execute(
        "select table_name, column_name from information_schema.columns where table_schema = current_schema() "
        "and column_default like 'nextval(%'"
    ).fetchall():
        conn.execute(
            sql.SQL(
                "select setval(pg_get_serial_sequence({t}, {c}), coalesce(max({col}), 0) + 1, false) from {tbl}"
            ).format(t=sql.Literal(table), c=sql.Literal(column), col=sql.Identifier(column), tbl=sql.Identifier(table))
        )
    for table, meta in archive["tables"].items():
        rows, sha = _copy_out(conn, table, meta["columns"], lambda _b: None)
        if (rows, sha) != (meta["rows"], meta["sha256"]):
            problems.append(f"{table}: restored {rows} rows, expected {meta['rows']}")
    if problems:
        conn.rollback()
        return problems
    conn.commit()
    db.migrate(conn)
    return []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["dump", "verify", "restore"])
    ap.add_argument("dir", type=Path)
    ap.add_argument("--url", help="restore target (an empty database); never defaults to DATABASE_URL")
    args = ap.parse_args(argv)
    if args.action == "dump":
        with db.connect(os.environ["DATABASE_URL"]) as conn:
            manifest = dump(conn, args.dir)
        for table, meta in manifest["tables"].items():
            print(f"{table:32} {meta['rows']:8}")
        problems = verify(args.dir)
    elif args.action == "verify":
        problems = verify(args.dir)
    else:
        if not args.url:
            ap.error("restore needs --url")
        with db.connect(args.url) as conn:
            problems = restore(conn, args.dir)
    for p in problems:
        print(f"PROBLEM: {p}")
    if not problems:
        print("ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
