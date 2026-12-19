"""Run the whole test suite against a real Postgres.

Uses TEST_DATABASE_URL when it is set (CI does). Otherwise it starts a throwaway local cluster with `initdb` and `pg_ctl`
from PATH and removes it afterwards. A missing Postgres is a failure, not a skip: the database tests must not be skipped
silently, or the hook would pass without checking anything.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path


def pytest(url: str) -> int:
    cmd = [sys.executable, "-m", "pytest", "tests", "-q", "--tb=short", "-p", "no:cacheprovider", *sys.argv[1:]]
    return subprocess.run(cmd, env={**os.environ, "TEST_DATABASE_URL": url}, check=False).returncode


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    if url := os.environ.get("TEST_DATABASE_URL"):
        return pytest(url)
    initdb, pg_ctl = shutil.which("initdb"), shutil.which("pg_ctl")
    if not (initdb and pg_ctl):
        print(
            "run_tests: set TEST_DATABASE_URL or put Postgres (initdb, pg_ctl) on PATH, e.g. `brew install postgresql@17`."
        )
        return 1
    tmp = Path(
        tempfile.mkdtemp(prefix="qa_skills_pg_", dir="/tmp")
    )  # short path: unix socket names are limited to ~100 chars
    data, port = tmp / "data", free_port()
    try:
        subprocess.run(
            [initdb, "-D", str(data), "-U", "test", "--auth=trust", "-E", "UTF8"], check=True, capture_output=True
        )
        opts = f"-p {port} -k {tmp} -c listen_addresses=''"
        subprocess.run(
            [pg_ctl, "-D", str(data), "-o", opts, "-l", str(tmp / "pg.log"), "-w", "start"],
            check=True,
            capture_output=True,
        )
        try:
            return pytest(f"postgresql://test@/postgres?host={tmp}&port={port}")
        finally:
            subprocess.run([pg_ctl, "-D", str(data), "-m", "immediate", "stop"], check=False, capture_output=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
