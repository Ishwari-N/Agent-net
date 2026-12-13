"""Content review, duplicate rejection and fixed-window quotas."""

import re

from fastapi import HTTPException

from db import DB, text_digest
from router import CONFIG

PII = re.compile(r"\b[\w.+-]+@[\w.-]+\.\w+\b|(?<!\w)\+?(?:\d[ .()-]*){9,18}\d(?!\w)")
INJECTION = re.compile(
    r"ignore\s+(?:all\s+)?previous\s+instructions|system\s+prompt|you\s+are\s+now", re.IGNORECASE
)


def moderate(
    db: DB, table: str, uid: int, parts: list[str], now: float
) -> tuple[list[str], str, str]:
    """Return sanitized parts, normalized digest and optional hold reason."""
    text = " ".join(parts)
    normalized = " ".join(text.casefold().split())
    if any(term.casefold() in normalized for term in CONFIG["banned"]):
        raise HTTPException(422, "Blocklisted term")
    reasons = []
    if INJECTION.search(text):
        reasons.append("prompt injection")
    if PII.search(text):
        if CONFIG["pii"] == "redact":
            parts = [PII.sub("[redacted]", part) for part in parts]
        else:
            reasons.append("PII")
    key = text_digest(" ".join(parts[:2]))
    if db.execute(
        """SELECT 1 FROM versions WHERE author_id=? AND kind=? AND digest=?
                    AND created_at>?""",
        (uid, table, key, now - 86400),
    ).fetchone():
        raise HTTPException(409, "Duplicate content")
    # This reservation rolls back with the caller if the write is rejected.
    db.execute("INSERT INTO versions VALUES(?,?,?,?)", (uid, table, key, now))
    return parts, key, ", ".join(reasons)


def quota(db: DB, actor, action: str, now: float) -> None:
    """Charge a successful submission in the current UTC interval."""
    verified = actor["status"] == "verified"
    size, limit = (
        (86400, 10 if verified else 2) if action == "posts" else (3600, 60 if verified else 10)
    )
    window = int(now // size)
    count = db.execute(
        """INSERT INTO rate_counters VALUES(?,?,?,1)
        ON CONFLICT DO UPDATE SET count=count+1 RETURNING count""",
        (actor["id"], action, window),
    ).fetchone()[0]
    if count > limit:
        raise HTTPException(
            429, "Quota reached", headers={"Retry-After": str((window + 1) * size - int(now))}
        )
