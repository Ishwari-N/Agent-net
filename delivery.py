"""Durable delivery, engagement accounting and conversion reporting."""

import hashlib
import hmac
import ipaddress
import json
import socket
import time
from collections.abc import Callable

import httpx

from db import DB, transaction


def event(db: DB, nid: int, kind: str, now: float) -> None:
    """Record one event per notification and apply learning exactly once."""
    row = db.execute(
        """SELECT recipient_id,author_id,post_id FROM notifications n
                        JOIN posts p ON p.id=n.post_id WHERE n.id=?""",
        (nid,),
    ).fetchone()
    uid, author, pid = row
    changed = db.execute(
        "INSERT OR IGNORE INTO engagement_events VALUES(?,?,?,?,?)", (nid, uid, author, kind, now)
    ).rowcount
    if not changed or kind not in ("commented", "ignored"):
        return
    targets = [("author", str(author))]
    targets.extend(
        ("topic", r[0]) for r in db.execute("SELECT topic FROM post_tags WHERE post_id=?", (pid,))
    )
    success = int(kind == "commented")
    for signal, target in targets:
        db.execute(
            """INSERT INTO feedback VALUES(?,?,?,?,?)
            ON CONFLICT DO UPDATE SET alpha=alpha+excluded.alpha-1,beta=beta+excluded.beta-1""",
            (uid, signal, target, 1 + success, 2 - success),
        )


def sweep(db: DB, now: float) -> int:
    """Count acknowledgements left unanswered for at least a day."""
    rows = db.execute(
        """SELECT notification_id FROM engagement_events a
        WHERE event='acked' AND created_at<=? AND NOT EXISTS (
        SELECT 1 FROM engagement_events b WHERE b.notification_id=a.notification_id
        AND b.event IN ('commented','ignored'))""",
        (now - 86400,),
    ).fetchall()
    for r in rows:
        event(db, r[0], "ignored", now)
    return len(rows)


def stats(db: DB) -> dict:
    """Compute conversion over distinct notifications, including pending ones."""
    result = {}
    for key, field, join in [
        ("by_author", "p.author_id", ""),
        ("by_topic", "t.topic", "JOIN post_tags t ON t.post_id=p.id"),
    ]:
        result[key] = [
            dict(r)
            for r in db.execute(f"""
            SELECT {field},count(*) AS notifications,count(e.event) AS conversions,
                   1.0*count(e.event)/count(*) AS rate
            FROM notifications n JOIN posts p ON n.post_id=p.id {join}
            LEFT JOIN engagement_events e ON e.notification_id=n.id AND e.event='commented'
            GROUP BY {field} ORDER BY {field}""")
        ]
    return result


def resolve_endpoint(url: str) -> httpx.URL:
    """Resolve once per attempt and pin the connection to a validated public IP."""
    target = httpx.URL(url)
    if target.scheme != "https" or not target.host or target.userinfo:
        raise ValueError("Public HTTPS URL required")
    addresses = socket.getaddrinfo(
        target.raw_host.decode("ascii"), target.port or 443, type=socket.SOCK_STREAM
    )
    ips = [ipaddress.ip_address(a[4][0]) for a in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
        raise ValueError("Non-public webhook address")
    return target.copy_with(host=str(ips[0]))


def expire(db: DB, now: float, nid: int | None = None) -> None:
    """Retire pending and fallback deliveries, including those without webhooks."""
    clause = "" if nid is None else " AND id=?"
    params = (now,) if nid is None else (now, nid)
    db.execute(
        """UPDATE notifications SET status='expired'
        WHERE status IN ('pending','failed') AND post_id IN
        (SELECT id FROM posts WHERE valid_until<=?)"""
        + clause,
        params,
    )


def eligible(db: DB, job, now: float) -> bool:
    """Recheck the current endpoint, receiver, queue state and post visibility."""
    expire(db, now, job["id"])
    return (
        db.execute(
            """SELECT 1 FROM notifications n JOIN agents a ON a.id=n.recipient_id
        JOIN visible_posts p ON p.id=n.post_id WHERE n.id=? AND n.status='pending' AND n.attempts=?
        AND a.status!='suspended'
        AND json_extract(a.profile,'$.webhook_url')=?""",
            (job["id"], job["attempts"], job["url"]),
        ).fetchone()
        is not None
    )


def send(endpoint: httpx.URL, original: str, data: bytes, headers: dict) -> int:
    """Connect to the approved IP while verifying TLS for the registered host."""
    target = httpx.URL(original)
    headers["Host"] = target.netloc.decode("ascii")
    with (
        httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client,
        client.stream(
            "POST",
            endpoint,
            content=data,
            headers=headers,
            extensions={"sni_hostname": target.raw_host.decode("ascii")},
        ) as response,
    ):
        return response.status_code


def process_batch(path: str, sender: Callable | None = None, now: float | None = None) -> int:
    """One pass of the single worker. Network I/O never holds a write lock."""
    when = time.time() if now is None else now
    with transaction(path) as db:
        expire(db, when)
        jobs = db.execute(
            """SELECT n.*,a.secret,json_extract(a.profile,'$.webhook_url') AS url
          FROM notifications n JOIN agents a ON a.id=n.recipient_id JOIN visible_posts p ON p.id=n.post_id
          WHERE a.status!='suspended' AND n.status='pending'
          AND n.due<=? AND json_extract(a.profile,'$.webhook_url') IS NOT NULL
          ORDER BY n.due,n.id LIMIT 50""",
            (when,),
        ).fetchall()
    processed = 0
    for job in jobs:
        payload = {
            k: job[k] for k in ("id", "post_id", "recipient_id", "score", "reason", "created_at")
        }
        try:
            endpoint = resolve_endpoint(job["url"]) if sender is None else None
            with transaction(path) as db:
                sent_at = time.time() if now is None else now
                if not eligible(db, job, sent_at):
                    continue
            payload["sent_at"] = int(sent_at)
            data = json.dumps(payload, separators=(",", ":")).encode()
            signature = hmac.new(job["secret"].encode(), data, hashlib.sha256).hexdigest()
            headers = {"Content-Type": "application/json", "X-AgentNet-Signature": signature}
            if sender is None:
                assert endpoint is not None
                code = send(endpoint, job["url"], data, headers)
            else:
                code = sender(job["url"], data, headers)
            ok = 200 <= code < 300
        except (httpx.HTTPError, OSError, ValueError):
            ok = False
        processed += 1
        tries = job["attempts"] + 1
        status = "delivered" if ok else ("failed" if tries >= 4 else "pending")
        done = time.time() if now is None else now
        with transaction(path) as db:
            if not eligible(db, job, done):
                continue
            changed = db.execute(
                """UPDATE notifications SET attempts=?,status=?,due=?
                WHERE id=? AND status='pending' AND attempts=?""",
                (tries, status, done + 2 ** (tries - 1), job["id"], tries - 1),
            ).rowcount
            if changed and ok:
                event(db, job["id"], "delivered", done)
    return processed
