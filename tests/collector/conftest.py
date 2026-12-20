import os
import uuid

import pytest

from collector import db


@pytest.fixture
def conn():
    """Fresh schema per test in the Postgres from TEST_DATABASE_URL; skipped when it is not set."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    schema = f"t_{uuid.uuid4().hex[:8]}"
    admin = db.connect(url, autocommit=True)
    admin.execute(f"create schema {schema}")
    c = db.connect(url, options=f"-c search_path={schema}")
    db.migrate(c)
    yield c
    c.close()
    admin.execute("set lock_timeout = '10s'")  # a leaked connection must fail the run, not hang it
    admin.execute(f"drop schema {schema} cascade")
    admin.close()
