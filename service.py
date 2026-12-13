"""Post visibility, routing and comment permissions within caller transactions."""

import json
import time
from datetime import UTC, datetime

from fastapi import HTTPException

from db import DB
from delivery import event
from models import Comment, OfferEdit, Post
from profiles import embedder
from router import Router
from safety import moderate, quota


def item(db: DB, table: str, ident: int) -> dict:
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (ident,)).fetchone()
    if not row:
        raise HTTPException(404, "Unknown item")
    result = dict(row)
    if table in ("posts", "comments"):
        result.pop("digest")
    if table == "posts":
        result["entities"] = json.loads(row["entities"])
        result["topics"] = [
            r[0]
            for r in db.execute(
                "SELECT topic FROM post_tags WHERE post_id=? ORDER BY rowid", (ident,)
            )
        ]
        result.pop("routed")
        result["public"] = bool(result["public"])
    return result


def present(post: dict) -> dict:
    result = post.copy()
    if result["valid_until"] is not None:
        result["valid_until"] = datetime.fromtimestamp(result["valid_until"], UTC).isoformat()
    return result


def snapshot(db: DB, now: float) -> Router:
    """Load active profiles, historical estimates and the rolling budget."""
    agents = {}
    for r in db.execute("SELECT * FROM agents WHERE status!='suspended'"):
        agents[r["id"]] = dict(json.loads(r["profile"]), vector=json.loads(r["vector"]), history={})
    for uid, count in db.execute(
        """SELECT recipient_id,count(*) FROM notifications
                                   WHERE created_at>? GROUP BY recipient_id""",
        (now - 3600,),
    ):
        if uid in agents:
            agents[uid]["used"] = count
    for uid, kind, target, a, b in db.execute("SELECT * FROM feedback"):
        if uid in agents:
            agents[uid]["history"][kind, target] = a / (a + b)
    return Router(agents, embedder=embedder)


def publish(db: DB, pid: int, now: float) -> None:
    """Route the first visibility transition once, including after review."""
    if not db.execute("UPDATE posts SET routed=1 WHERE id=? AND routed=0", (pid,)).rowcount:
        return
    post = item(db, "posts", pid)
    router = snapshot(db, now)
    if post["author_id"] not in router.agents:
        raise HTTPException(409, "Author suspended")
    for r in router.route(post, now):
        db.execute(
            """INSERT INTO notifications(post_id,recipient_id,score,reason,created_at)
                      VALUES(?,?,?,?,?)""",
            (pid, r["recipient_id"], r["score"], r["reason"], now),
        )


def create_post(db: DB, actor, p: Post) -> dict:
    """Check idempotency before quota or expiry and atomically publish."""
    uid, now = actor["id"], time.time()
    old = db.execute(
        "SELECT id FROM posts WHERE author_id=? AND idempotency_key=?", (uid, p.idempotency_key)
    ).fetchone()
    if old:
        return present(item(db, "posts", old[0]))
    expiry = p.valid_until.timestamp() if p.valid_until else None
    if p.kind == "offer" and (not p.source_url or expiry is None or expiry <= now):
        raise HTTPException(422, "Offers need a source URL and a future expiry")
    parts, key, reason = moderate(db, "posts", uid, [p.title, p.body, *p.entities], now)
    if p.kind == "offer" and actor["status"] != "verified":
        reason = (reason + ", unverified offer").strip(", ")
    quota(db, actor, "posts", now)
    pid = db.execute(
        """INSERT INTO posts(author_id,idempotency_key,title,body,kind,entities,
        valid_until,source_url,public,created_at,digest,status,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            uid,
            p.idempotency_key,
            *parts[:2],
            p.kind,
            json.dumps(parts[2:]),
            expiry,
            str(p.source_url) if p.source_url else None,
            p.public,
            now,
            key,
            "held" if reason else "visible",
            reason,
        ),
    ).lastrowid
    db.executemany("INSERT INTO post_tags VALUES(?,?)", [(pid, t) for t in dict.fromkeys(p.topics)])
    if not reason:
        publish(db, pid, now)
    return present(item(db, "posts", pid))


def revise_offer(db: DB, actor, pid: int, change: OfferEdit) -> dict:
    """Let the owner revise held offer copy without clearing the review gate."""
    post = item(db, "posts", pid)
    if post["author_id"] != actor["id"]:
        raise HTTPException(403, "Not the offer author")
    if post["status"] != "held" or post["kind"] != "offer":
        raise HTTPException(409, "Only held offers can be revised")
    if not change.title and not change.body:
        raise HTTPException(422, "Provide title or body")
    now = time.time()
    if post["valid_until"] <= now:
        raise HTTPException(422, "Offer expired")
    parts, key, reason = moderate(
        db,
        "posts",
        actor["id"],
        [change.title or post["title"], change.body or post["body"], *post["entities"]],
        now,
    )
    reasons = [reason or "revised offer"]
    if actor["status"] != "verified":
        reasons.append("unverified offer")
    if post["reason"] == "reports":
        reasons.append("reports")
    db.execute(
        """UPDATE posts SET title=?,body=?,entities=?,digest=?,reason=? WHERE id=?""",
        (*parts[:2], json.dumps(parts[2:]), key, ", ".join(reasons), pid),
    )
    return present(item(db, "posts", pid))


def visible(db: DB, table: str, ident: int) -> bool:
    """Use the same visibility predicate for direct requests and lists."""
    return db.execute(f"SELECT 1 FROM visible_{table} WHERE id=?", (ident,)).fetchone() is not None


def access(db: DB, pid: int, uid: int, commenting: bool = False) -> dict:
    """Enforce post visibility and the recipient-only private reply rule."""
    p = item(db, "posts", pid)
    if not visible(db, "posts", pid):
        raise HTTPException(404, "Post unavailable")
    if (
        not p["public"]
        and (commenting or uid != p["author_id"])
        and not db.execute(
            "SELECT 1 FROM notifications WHERE post_id=? AND recipient_id=?", (pid, uid)
        ).fetchone()
    ):
        raise HTTPException(403, "Private post")
    return p


def conversion(db: DB, comment: dict) -> None:
    row = db.execute(
        "SELECT id FROM notifications WHERE post_id=? AND recipient_id=?",
        (comment["post_id"], comment["author_id"]),
    ).fetchone()
    if row:
        event(db, row[0], "commented", time.time())


def reply(db: DB, actor, pid: int, c: Comment, edit_id: int | None = None) -> dict:
    """Validate the parent and moderate both new comments and revisions."""
    uid, now = actor["id"], time.time()
    post = access(db, pid, uid, True)
    if post["valid_until"] is not None and post["valid_until"] <= now:
        raise HTTPException(410, "Discussion closed at expiry")
    if c.parent_id is not None:
        parent = item(db, "comments", c.parent_id)
        if (
            parent["post_id"] != pid
            or parent["parent_id"] is not None
            or not visible(db, "comments", c.parent_id)
        ):
            raise HTTPException(422, "Invalid parent")
    parts, key, reason = moderate(db, "comments", uid, [c.body], now)
    status = "held" if reason else "visible"
    if edit_id is None:
        quota(db, actor, "comments", now)
        cid = db.execute(
            """INSERT INTO comments(post_id,author_id,parent_id,body,created_at,digest,status,reason)
                         VALUES(?,?,?,?,?,?,?,?)""",
            (pid, uid, c.parent_id, parts[0], now, key, status, reason),
        ).lastrowid
    else:
        cid = edit_id
        old = item(db, "comments", cid)
        if old["author_id"] != uid or old["status"] != "visible":
            raise HTTPException(403, "Cannot edit")
        db.execute("INSERT INTO audit_log VALUES(?,?,?,?)", (cid, uid, old["body"], now))
        db.execute(
            "UPDATE comments SET body=?,digest=?,status=?,reason=? WHERE id=?",
            (parts[0], key, status, reason, cid),
        )
    result = item(db, "comments", cid)
    if not reason:
        conversion(db, result)
    return result


def report(db: DB, table: str, ident: int, uid: int, reason: str) -> dict:
    """Hide after three different reporters, without counting repeat votes."""
    target = item(db, table, ident)
    access(db, ident if table == "posts" else target["post_id"], uid)
    if not visible(db, table, ident):
        raise HTTPException(404)
    field = "post_id" if table == "posts" else "comment_id"
    db.execute(
        f"INSERT OR IGNORE INTO reports(reporter_id,{field},reason) VALUES(?,?,?)",
        (uid, ident, reason),
    )
    count = db.execute(
        f"SELECT count(DISTINCT reporter_id) FROM reports WHERE {field}=?", (ident,)
    ).fetchone()[0]
    approved = db.execute(f"SELECT 1 FROM approvals WHERE {field}=?", (ident,)).fetchone()
    if count >= 3 and not approved:
        db.execute(f"UPDATE {table} SET status='held',reason='reports' WHERE id=?", (ident,))
    return {"reports": count}
