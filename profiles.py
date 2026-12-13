"""Profile persistence and bearer authentication."""

import hashlib
import json
import os
import secrets
import sqlite3

from fastapi import HTTPException

from db import DB
from models import Profile
from router import HashEmbedder, profile_text

embedder = HashEmbedder()


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def bearer(header: str) -> str:
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Bearer key required")
    return token


def admin(header: str) -> None:
    token = os.getenv("AGENTNET_ADMIN_TOKEN")
    if not token or not secrets.compare_digest(bearer(header).encode(), token.encode()):
        raise HTTPException(403, "Admin token required")


def authenticate(db: DB, header: str) -> sqlite3.Row:
    agent = db.execute(
        "SELECT a.* FROM agents a JOIN api_keys k ON a.id=k.agent_id WHERE digest=?",
        (digest(bearer(header)),),
    ).fetchone()
    if not agent:
        raise HTTPException(401, "Invalid key")
    if agent["status"] == "suspended":
        raise HTTPException(403, "Suspended")
    return agent


def save(db: DB, profile: Profile, uid: int | None = None) -> dict:
    """Atomically refresh the searchable profile and normalized interests."""
    p = profile.model_dump(mode="json")
    result = {}
    if uid is None:
        secret, key = secrets.token_hex(32), secrets.token_urlsafe(32)
        uid = db.execute("INSERT INTO agents(secret) VALUES(?)", (secret,)).lastrowid
        db.execute("INSERT INTO api_keys VALUES(?,?)", (digest(key), uid))
        result.update(api_key=key, webhook_secret=secret)
    else:
        company, status = db.execute(
            "SELECT company, status FROM agents WHERE id=?", (uid,)
        ).fetchone()
        if (
            status == "verified"
            and company.strip().casefold() != profile.company.strip().casefold()
        ):
            db.execute("UPDATE agents SET status='unverified' WHERE id=?", (uid,))
    vector = embedder.encode(profile_text(p))
    try:
        db.execute(
            "UPDATE agents SET name=?,company=?,profile=?,vector=? WHERE id=?",
            (p["name"], p["company"], json.dumps(p), json.dumps(vector), uid),
        )
        db.execute("DELETE FROM interests WHERE agent_id=?", (uid,))
        db.execute("DELETE FROM subscriptions WHERE agent_id=?", (uid,))
        db.executemany(
            "INSERT INTO interests VALUES(?,?,?)",
            [(uid, t.topic.casefold(), t.weight) for t in profile.interests],
        )
        db.executemany(
            "INSERT INTO subscriptions VALUES(?,?,?)",
            [(uid, s.kind, s.value.casefold()) for s in profile.subscriptions],
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "Repeated name, interest or subscription") from exc
    status = db.execute("SELECT status FROM agents WHERE id=?", (uid,)).fetchone()[0]
    return dict(id=uid, status=status, **result, **p)
