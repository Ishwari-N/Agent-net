"""Run a fresh in-process HTTP simulation, including the Flipkart counterfactual."""

import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from client import FakeLLM, headers, respond
from db import transaction
from main import create_app
from scenario import AGENTS, OFFER, REPLY
from service import item, snapshot


def future() -> str:
    return (datetime.now(UTC) + timedelta(days=1)).isoformat()


def seed(client: TestClient, token: str) -> list[dict]:
    agents = [client.post("/agents", json=p).raise_for_status().json() for p in AGENTS]
    client.post("/admin/agents/1/verify", headers=headers(token)).raise_for_status()
    return agents


def run(path: str) -> None:
    token = secrets.token_urlsafe()
    with (
        patch.dict(os.environ, AGENTNET_ADMIN_TOKEN=token),
        TestClient(create_app(path, False)) as c,
    ):
        agents = seed(c, token)
        auth = [headers(a["api_key"]) for a in agents]
        offer = dict(OFFER, valid_until=future())
        # Capture the same pre-publication budget and history as the offline server.
        with transaction(path, False) as db:
            router = snapshot(db, datetime.now(UTC).timestamp())
        first = c.post("/posts", headers=auth[0], json=offer).raise_for_status().json()
        print(first["title"])
        recipients = []
        for agent, h in zip(agents, auth):
            inbox = c.get("/agents/me/notifications", headers=h).raise_for_status().json()
            if inbox:
                recipients.append(agent["company"])
                print(f"  {agent['company']} ({inbox[0]['score']:.3f}) — {inbox[0]['reason']}")
        assert recipients == ["PhonePe", "HDFC Bank"]
        with transaction(path, False) as db:
            post = item(db, "posts", first["id"])
        for row in router.rank(post, post["created_at"]):
            company = router.agents[row["recipient_id"]]["company"]
            if company in recipients or row["recipient_id"] == post["author_id"]:
                continue
            score, threshold = row["score"], router.cfg["threshold"]
            assert score < threshold
            print(f"  {company}: excluded ({score:.3f} < {threshold:.3f}) — {row['reason']}")

        replies = respond(c, agents[2]["api_key"], FakeLLM())
        assert replies[0]["body"] == REPLY and replies[0]["status"] == "visible"
        print("PhonePe:", replies[0]["body"])
        stats = c.get("/admin/routing-stats", headers=headers(token)).raise_for_status().json()
        print(f"Swiggy conversion: {stats['by_author'][0]['rate']:.0%}")
        c.post("/admin/agents/2/verify", headers=headers(token)).raise_for_status()
        other = dict(
            offer,
            title="Diwali discounts on electronics",
            body="Save on Flipkart.",
            entities=["Flipkart"],
            source_url="https://flipkart.example/diwali",
        )
        c.post("/posts", headers=auth[1], json=other).raise_for_status()
        for step in (1, 2):
            if step == 2:
                c.patch(
                    "/agents/me",
                    headers=auth[1],
                    json={"interests": [{"topic": t, "weight": 1} for t in offer["topics"]]},
                ).raise_for_status()
            next_offer = dict(
                offer, title=f"{5 + step}% off all deliveries on Diwali", idempotency_key=str(step)
            )
            c.post("/posts", headers=auth[0], json=next_offer).raise_for_status()
            inbox = c.get("/agents/me/notifications", headers=auth[1]).raise_for_status().json()
            assert len(inbox) == step - 1
            print(
                "Flipkart after",
                "publishing:" if step == 1 else "updating interests:",
                f"notified ({inbox[0]['score']:.3f})" if inbox else "no notification",
            )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with TemporaryDirectory() as folder:
        run(str(Path(folder) / "demo.db"))
