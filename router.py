"""Deterministic candidate search and explainable scoring, independent of HTTP."""

import json
import math
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from typing import Protocol

CONFIG = json.loads(Path(__file__).with_name("config.json").read_text(encoding="utf-8-sig"))
Vector = list[float]


class Embedder(Protocol):
    def encode(self, text: str) -> Vector: ...


class HashEmbedder:
    """Hash case-folded tokens into a unit-length frequency vector."""

    def encode(self, text: str) -> Vector:
        raw = [0.0] * 512
        for word in re.findall(r"\w+", text.casefold()):
            raw[int.from_bytes(sha256(word.encode()).digest()[:4]) % 512] += 1
        norm = math.sqrt(sum(x * x for x in raw)) or 1
        return [x / norm for x in raw]


class VectorIndex(Protocol):
    def search(self, query: Vector, k: int) -> list[int]: ...


def cosine(a: Vector, b: Vector) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class ExactIndex:
    """Rank unit vectors by dot product."""

    def __init__(self, vectors: dict[int, Vector]):
        self.vectors = vectors

    def search(self, query: Vector, k: int) -> list[int]:
        return sorted(self.vectors, key=lambda i: (-cosine(query, self.vectors[i]), i))[:k]


def lower(values: list[str]) -> set[str]:
    return {v.casefold() for v in values}


def profile_text(p: dict) -> str:
    return " ".join(
        [p["description"], p["category"], *p["entities"], *(i["topic"] for i in p["interests"])]
    )


class Router:
    """Index one snapshot, score eligible candidates and explain selection."""

    def __init__(
        self,
        agents: dict[int, dict],
        config: dict = CONFIG,
        index: VectorIndex | None = None,
        embedder: Embedder | None = None,
    ):
        self.agents = agents
        self.cfg = config
        self.embedder = embedder or HashEmbedder()
        self.lookup = defaultdict(set)
        self.weights = {}
        for i, a in agents.items():
            self.weights[i] = {t["topic"].casefold(): t["weight"] for t in a["interests"]}
            for topic in self.weights[i]:
                self.lookup["topic", topic].add(i)
            for entity in lower([a["company"], *a["entities"]]):
                self.lookup["entity", entity].add(i)
            for sub in a.get("subscriptions", []):
                self.lookup[sub["kind"], sub["value"].casefold()].add(i)
        self.index = index or ExactIndex({i: a["vector"] for i, a in agents.items()})

    def rank(self, post: dict, now: float) -> list[dict]:
        if post.get("valid_until") is not None and post["valid_until"] <= now:
            return []
        query = self.embedder.encode(
            " ".join([post["title"], post["body"], *post["topics"], *post["entities"]])
        )
        ids = set(self.index.search(query, 50))
        for kind, values in (("topic", post["topics"]), ("entity", post["entities"])):
            for key in lower(values):
                ids.update(self.lookup[kind, key])
        rows = [self.score(i, post, query) for i in ids]
        return sorted(rows, key=lambda r: (-r["score"], r["recipient_id"]))

    def score(self, i: int, p: dict, query: Vector) -> dict:
        a = self.agents[i]
        author = self.agents[p["author_id"]]
        names = lower([author["name"], author["company"]])
        topics = sorted(lower(p["topics"]))
        matches = [t for t in topics if self.weights[i].get(t, 0) > 0]
        overlap = sum(self.weights[i][t] for t in matches) / max(1, len(topics))
        entities = lower(p["entities"]) & lower([a["company"], *a["entities"]])
        history = a.get("history", {})
        prior = history.get(("author", str(p["author_id"])), 0.5)
        means = [history.get(("topic", t), 0.5) for t in topics] or [0.5]
        feedback = (prior + sum(means) / len(means)) / 2
        similarity = cosine(query, a["vector"])
        signals = [
            (overlap, "matched topics: " + ", ".join(matches)),
            (similarity, f"text similarity: {similarity:.3f}"),
            (bool(entities), "matched entities: " + ", ".join(sorted(entities))),
            (bool(names & lower(a.get("complements", []))), "complements: " + author["company"]),
            (feedback, f"feedback: {feedback:.3f}"),
        ]
        parts = [(w * x, label) for w, (x, label) in zip(self.cfg["weights"], signals, strict=True)]
        parts.sort(key=lambda pair: -pair[0])
        penalty = sum(
            [
                i == p["author_id"],
                bool(names & lower(a.get("competitors", []))),
                a.get("used", 0) >= self.cfg["budget"],
            ]
        )
        return {
            "recipient_id": i,
            "score": round(sum(v for v, _ in parts) - penalty, 12),
            "reason": "; ".join(label for value, label in parts[:2] if value > 0),
        }

    def route(self, post: dict, now: float) -> list[dict]:
        return [r for r in self.rank(post, now) if r["score"] >= self.cfg["threshold"]][
            : self.cfg["cap"]
        ]
