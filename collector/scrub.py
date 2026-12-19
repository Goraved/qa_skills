"""One-off: redact emails/phones in rows stored before redaction existed. `python -m collector.scrub`."""

import json
import os
import sys
from collections import Counter

from psycopg.types.json import Jsonb

from collector import db, redact


def scrub(conn) -> Counter:
    stats = Counter()
    with conn.cursor() as cur:
        cur.execute("select id, payload from raw_items where redaction_version is null")
        for row_id, payload in cur.fetchall():
            try:  # robota rows are JSON: touch string values only, never numbers
                data = json.loads(payload)
                clean, n = redact.redact_obj(data)
                new = json.dumps(clean, ensure_ascii=False, sort_keys=True) if n else payload
            except ValueError:
                new, n = redact.redact_text(payload)
            cur.execute(
                "update raw_items set payload = %s, redaction_version = %s, redaction_count = %s where id = %s",
                (new, redact.VERSION, n, row_id),
            )
            stats["raw_items_redacted" if n else "raw_items_clean"] += 1
        cur.execute("select id, payload from listing_details where redaction_version is null and payload is not null")
        for row_id, payload in cur.fetchall():
            clean, n = redact.redact_obj(payload)
            cur.execute(
                "update listing_details set payload = %s, redaction_version = %s, redaction_count = %s where id = %s",
                (Jsonb(clean), redact.VERSION, n, row_id),
            )
            stats["details_redacted" if n else "details_clean"] += 1
        cur.execute(
            "update listing_details set redaction_version = %s, redaction_count = 0 "
            "where redaction_version is null and payload is null",
            (redact.VERSION,),
        )
    conn.commit()
    return stats


if __name__ == "__main__":
    connection = db.connect(os.environ["DATABASE_URL"])
    db.migrate(connection)
    print(dict(scrub(connection)))
    sys.exit(0)
