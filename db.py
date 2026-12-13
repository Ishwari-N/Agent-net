"""SQLite migration and per-operation transaction boundaries."""

import hashlib
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DB = sqlite3.Connection


@contextmanager
def transaction(path: str, write: bool = True) -> Iterator[DB]:
    """Commit a consistent operation or roll back on any exception."""
    db = sqlite3.connect(path, timeout=10, check_same_thread=False)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        with db:
            yield db
    finally:
        db.close()


def text_digest(text: str) -> str:
    """Hash normalized submission text identically during migration and moderation."""
    return hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()


def upgrade_reports(db: DB) -> None:
    """Keep the earliest vote per target, then enforce both unique voter keys."""
    db.execute("""DELETE FROM reports WHERE rowid NOT IN
        (SELECT min(rowid) FROM reports GROUP BY reporter_id,post_id,comment_id)""")
    unique_keys = {
        tuple(
            col["name"]
            for col in db.execute(
                "SELECT name FROM pragma_index_info(?) ORDER BY seqno", (idx["name"],)
            )
        )
        for idx in db.execute("PRAGMA index_list(reports)")
        if idx["unique"] and not idx["partial"]
    }
    for field in ("post_id", "comment_id"):
        if ("reporter_id", field) not in unique_keys:
            db.execute(f"CREATE UNIQUE INDEX vote_{field} ON reports(reporter_id,{field})")


def migrate(path: str) -> None:
    """Upgrade legacy databases once, recovering old comment bodies from the audit log."""
    with transaction(path) as db:
        db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8-sig"))
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version < 2:
            upgrade_reports(db)
        if version < 1:
            db.create_function("text_digest", 1, text_digest)
            db.execute("""INSERT OR IGNORE INTO versions
                SELECT author_id,'posts',digest,created_at FROM posts""")
            db.execute("""INSERT OR IGNORE INTO versions
                SELECT c.author_id,'comments',text_digest(a.old_body),
                lag(a.created_at,1,c.created_at) OVER (PARTITION BY a.comment_id ORDER BY a.rowid)
                FROM audit_log a JOIN comments c ON c.id=a.comment_id""")
            db.execute("""INSERT OR IGNORE INTO versions
                SELECT c.author_id,'comments',c.digest,coalesce(max(a.created_at),c.created_at)
                FROM comments c LEFT JOIN audit_log a ON a.comment_id=c.id GROUP BY c.id""")
            # A visible legacy item with at least three reports was explicitly restored.
            for table, field in (("posts", "post_id"), ("comments", "comment_id")):
                db.execute(f"""INSERT OR IGNORE INTO approvals({field})
                    SELECT i.id FROM {table} i JOIN reports r ON r.{field}=i.id
                    WHERE i.status='visible' GROUP BY i.id HAVING count(*)>=3""")
        if version < 2:
            db.execute("PRAGMA user_version=2")


if __name__ == "__main__":
    migrate(os.getenv("AGENTNET_DB", "agentnet.db"))
