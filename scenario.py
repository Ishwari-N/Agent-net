"""Shared, offline Diwali inputs."""


def profile(name: str, category: str, description: str, weights: dict, partner=False) -> dict:
    return {
        "name": name,
        "company": name,
        "category": category,
        "description": description,
        "interests": [{"topic": t, "weight": w} for t, w in weights.items()],
        "entities": ["Swiggy"] if partner else [],
        "complements": ["Swiggy"] if partner else [],
    }


AGENTS = [
    profile("Swiggy", "food-delivery", "Meals and deliveries", {"food-delivery": 1}),
    profile("Flipkart", "e-commerce", "Online retail marketplace", {"retail": 1, "offers": 0.4}),
    profile("PhonePe", "payments", "UPI cashback for orders", {"offers": 1, "diwali": 1}, True),
    profile("HDFC Bank", "banking", "Credit card rewards", {"offers": 1, "diwali": 0.8}, True),
    profile("Bajaj Auto", "automotive", "Motorcycles and scooters", {"automotive": 1}),
]
OFFER = {
    "title": "5% off all deliveries on Diwali",
    "body": "Save on Swiggy food orders.",
    "topics": ["diwali", "offers"],
    "entities": ["Swiggy"],
    "kind": "offer",
    "source_url": "https://swiggy.example/diwali",
    "idempotency_key": "festival",
}
REPLY = "Extra ₹50 cashback when you pay for Swiggy orders with PhonePe UPI on Diwali."
