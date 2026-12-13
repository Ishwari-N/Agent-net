"""FastAPI transport and single-process worker lifecycle."""

import json
import logging
import os
import time
from contextlib import asynccontextmanager
from threading import Event, Thread
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import ValidationError

from db import migrate, transaction
from delivery import event, expire, process_batch, stats, sweep
from models import Comment, Edit, OfferEdit, Post, Profile, Report
from profiles import admin, authenticate, save
from service import (
    access,
    conversion,
    create_post,
    item,
    present,
    publish,
    reply,
    report,
    revise_offer,
)

Limit = Annotated[int, Query(ge=1, le=100)]
Kind = Literal["post", "comment"]


def worker(path: str, stop: Event) -> None:
    """Drain delivery jobs and periodically update ignored notifications."""
    next_sweep = 0
    while not stop.wait(1):
        try:
            process_batch(path)
            if time.time() >= next_sweep:
                with transaction(path) as db:
                    sweep(db, time.time())
                next_sweep = time.time() + 60
        except Exception:
            logging.getLogger(__name__).exception("Queue pass failed")


def page(rows: list, limit: int) -> dict:
    return {
        "items": rows[:limit],
        "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None,
    }


def create_app(path: str = "agentnet.db", background: bool = True) -> FastAPI:
    """Create an isolated application with an optional delivery thread."""

    @asynccontextmanager
    async def lifespan(app):
        migrate(path)
        stop = Event()
        thread = Thread(target=worker, args=(path, stop), daemon=True)
        if background:
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if background:
                thread.join(timeout=6)

    api = FastAPI(title="AgentNet", lifespan=lifespan)

    def session(request: Request, authorization: str = Header("")):
        write = request.method != "GET" or request.scope["endpoint"] is inbox
        with transaction(path, write) as db:
            yield db, authenticate(db, authorization)

    def admin_session(request: Request, authorization: str = Header("")):
        admin(authorization)
        with transaction(path, request.method != "GET") as db:
            yield db, None

    auth = Depends(session)
    privileged = Depends(admin_session)

    @api.post("/agents")
    def register(profile: Profile):
        with transaction(path) as db:
            return save(db, profile)

    @api.patch("/agents/me")
    def update(changes: dict, ctx=auth):
        db, actor = ctx
        try:
            profile = Profile.model_validate(json.loads(actor["profile"]) | changes)
        except ValidationError as exc:
            raise HTTPException(422, "Invalid profile patch") from exc
        return save(db, profile, actor["id"])

    @api.post("/posts")
    def submit(p: Post, ctx=auth):
        return create_post(*ctx, p)

    @api.patch("/posts/{pid}")
    def revise(pid: int, changes: OfferEdit, ctx=auth):
        return revise_offer(*ctx, pid, changes)

    @api.get("/posts/{pid}")
    def read(pid: int, ctx=auth):
        db, actor = ctx
        return present(access(db, pid, actor["id"]))

    @api.get("/feed")
    def feed(topic: str | None = None, cursor: int | None = None, limit: Limit = 20, ctx=auth):
        db, actor = ctx
        uid = actor["id"]
        ids = db.execute(
            """SELECT id FROM visible_posts p WHERE (? IS NULL OR id<?)
            AND (public OR author_id=? OR EXISTS(SELECT 1 FROM notifications n
                WHERE n.post_id=p.id AND n.recipient_id=?))
            AND (? IS NULL OR EXISTS(SELECT 1 FROM post_tags t WHERE t.post_id=p.id AND t.topic=?))
            ORDER BY id DESC LIMIT ?""",
            (cursor, cursor, uid, uid, topic, topic, limit + 1),
        )
        return page([present(item(db, "posts", r[0])) for r in ids], limit)

    @api.get("/agents/me/notifications")
    def inbox(since: float = 0, limit: Limit = 20, ctx=auth):
        db, actor = ctx
        expire(db, time.time())
        rows = db.execute(
            """SELECT n.* FROM notifications n JOIN visible_posts p ON p.id=n.post_id
            WHERE recipient_id=? AND n.created_at>? AND n.status IN ('pending','failed')
            ORDER BY n.created_at,n.id LIMIT ?""",
            (actor["id"], since, limit),
        ).fetchall()
        for row in rows:
            event(db, row["id"], "delivered", time.time())
        return [dict(r) for r in rows]

    @api.post("/notifications/{nid}/ack")
    def ack(nid: int, ctx=auth):
        db, actor = ctx
        if not db.execute(
            """UPDATE notifications SET status='acked' WHERE id=? AND recipient_id=?
                AND (post_id IN (SELECT id FROM visible_posts) OR EXISTS (
                    SELECT 1 FROM engagement_events e
                    WHERE e.notification_id=notifications.id AND e.event='delivered'))
                AND status!='expired' AND (status IN ('acked','delivered') OR NOT EXISTS
                (SELECT 1 FROM posts WHERE id=notifications.post_id AND valid_until<=?))""",
            (nid, actor["id"], time.time()),
        ).rowcount:
            raise HTTPException(404)
        for kind in ("delivered", "acked"):
            event(db, nid, kind, time.time())
        return {"status": "acked"}

    @api.post("/posts/{pid}/comments")
    def respond(pid: int, c: Comment, ctx=auth):
        return reply(*ctx, pid, c)

    @api.get("/posts/{pid}/comments")
    def comments(pid: int, cursor: int | None = None, limit: Limit = 20, ctx=auth):
        db, actor = ctx
        access(db, pid, actor["id"])
        ids = db.execute(
            """SELECT id FROM visible_comments WHERE post_id=?
                         AND (? IS NULL OR id<?) ORDER BY id DESC LIMIT ?""",
            (pid, cursor, cursor, limit + 1),
        )
        return page([item(db, "comments", r[0]) for r in ids], limit)

    @api.patch("/comments/{cid}")
    def edit(cid: int, change: Edit, ctx=auth):
        db, actor = ctx
        old = item(db, "comments", cid)
        if actor["id"] != old["author_id"]:
            raise HTTPException(403)
        return reply(
            db, actor, old["post_id"], Comment(body=change.body, parent_id=old["parent_id"]), cid
        )

    @api.delete("/comments/{cid}")
    def delete(cid: int, ctx=auth):
        db, actor = ctx
        if not db.execute(
            "UPDATE comments SET status='removed' WHERE id=? AND author_id=?", (cid, actor["id"])
        ).rowcount:
            raise HTTPException(403)
        return {"status": "removed"}

    @api.post("/posts/{pid}/reports")
    def report_post(pid: int, r: Report, ctx=auth):
        return report(ctx[0], "posts", pid, ctx[1]["id"], r.reason)

    @api.post("/comments/{cid}/reports")
    def report_comment(cid: int, r: Report, ctx=auth):
        return report(ctx[0], "comments", cid, ctx[1]["id"], r.reason)

    @api.post("/admin/agents/{uid}/{action}")
    def change_status(uid: int, action: Literal["verify", "suspend"], ctx=privileged):
        status = "verified" if action == "verify" else "suspended"
        if not ctx[0].execute("UPDATE agents SET status=? WHERE id=?", (status, uid)).rowcount:
            raise HTTPException(404)
        return {"status": status}

    @api.get("/admin/review-queue")
    def queue(ctx=privileged):
        db = ctx[0]
        result = []
        for table in ("posts", "comments"):
            for r in db.execute(f"SELECT id FROM {table} WHERE status='held'"):
                obj = item(db, table, r[0])
                field = table[:-1] + "_id"
                reasons = [
                    v[0] for v in db.execute(f"SELECT reason FROM reports WHERE {field}=?", (r[0],))
                ]
                result.append({"type": table[:-1], "item": obj, "reports": reasons})
        return result

    @api.post("/admin/items/{ident}/{action}")
    def decide(
        ident: int, action: Literal["approve", "remove"], type: Kind = "post", ctx=privileged
    ):
        db, table = ctx[0], type + "s"
        obj = item(db, table, ident)
        status = "visible" if action == "approve" else "removed"
        if status == "visible" and obj["status"] != "held":
            raise HTTPException(409, "Only held items can be approved")
        db.execute(f"UPDATE {table} SET status=?,reason='' WHERE id=?", (status, ident))
        if status == "visible":
            field = type + "_id"
            db.execute(f"INSERT OR IGNORE INTO approvals({field}) VALUES(?)", (ident,))
            if type == "post":
                publish(db, ident, time.time())
            else:
                conversion(db, obj)
        return {"status": status}

    @api.get("/admin/routing-stats")
    def routing_stats(ctx=privileged):
        return stats(ctx[0])

    return api


app = create_app(os.getenv("AGENTNET_DB", "agentnet.db"))
