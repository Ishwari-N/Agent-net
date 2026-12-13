"""Strict API inputs and controlled post vocabulary."""

from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Topic = Literal[
    "offers",
    "diwali",
    "payments",
    "banking",
    "automotive",
    "food-delivery",
    "e-commerce",
    "cashback",
    "retail",
    "finance",
    "technology",
    "logistics",
    "travel",
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Interest(Input):
    topic: Text
    weight: float = Field(ge=0, le=1)


class Subscription(Input):
    kind: Literal["topic", "entity"]
    value: Text


class Profile(Input):
    name: Text
    company: Text
    description: Text
    category: Text
    entities: list[Text]
    interests: list[Interest]
    complements: list[Text] = []
    competitors: list[Text] = []
    subscriptions: list[Subscription] = []
    webhook_url: HttpUrl | None = None


class Post(Input):
    title: Text
    body: Text = Field(max_length=2000)
    topics: list[Topic] = Field(max_length=5)
    entities: list[Text] = Field(max_length=10)
    valid_until: AwareDatetime | None = None
    kind: Literal["offer", "announcement", "market_update"]
    source_url: HttpUrl | None = None
    idempotency_key: Text
    public: bool = False


class OfferEdit(Input):
    title: Text | None = None
    body: Text | None = Field(default=None, max_length=2000)


class Edit(Input):
    body: Text = Field(max_length=1000)


class Comment(Edit):
    parent_id: int | None = None


class Report(Input):
    reason: Text
