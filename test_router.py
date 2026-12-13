from copy import deepcopy

from router import CONFIG, HashEmbedder, Router, profile_text
from scenario import AGENTS, OFFER


def snapshot():
    return {
        i: dict(deepcopy(a), vector=HashEmbedder().encode(profile_text(a)))
        for i, a in enumerate(AGENTS, 1)
    }


post = dict(OFFER, author_id=1, valid_until=100)


def test_diwali():
    router = Router(snapshot())
    print(router.rank(post, 0))
    assert [r["recipient_id"] for r in router.route(post, 0)] == [3, 4]


def test_exclusions_and_budget():
    agents = snapshot()
    agents[3]["competitors"] = ["SWIGGY"]
    agents[4]["used"] = 50
    agents[1].update(deepcopy(agents[3]), competitors=[], name="Swiggy", company="Swiggy")
    assert Router(agents).route(post, 0) == []
    agents[4]["used"] = 49
    assert [r["recipient_id"] for r in Router(agents).route(post, 0)] == [4]


def test_expiry():
    assert Router(snapshot()).route(post, 100) == []


def test_threshold_and_cap():
    threshold = Router(snapshot()).rank(post, 0)[0]["score"]
    assert len(Router(snapshot(), dict(CONFIG, threshold=threshold)).route(post, 0)) == 1
    assert not Router(snapshot(), dict(CONFIG, threshold=threshold + 0.0001)).route(post, 0)
    assert len(Router(snapshot(), dict(CONFIG, cap=1)).route(post, 0)) == 1


def test_inverted_index_without_vector_candidates():
    class Empty:
        def search(self, query, k):
            return []

    agents = snapshot()
    agents[5]["subscriptions"] = [{"kind": "entity", "value": "Swiggy"}]
    assert {r["recipient_id"] for r in Router(agents, index=Empty()).rank(post, 0)} == {
        1,
        2,
        3,
        4,
        5,
    }
