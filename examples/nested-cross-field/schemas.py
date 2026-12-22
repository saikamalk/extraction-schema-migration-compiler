"""Sample forms: a list of items, plus a new risk_tier box.

The new form adds ``discount`` inside each item and ``risk_tier`` on
the order. The plan (plan.yaml) declares that items are matched by
``id`` and that risk_tier must agree with the locked score:
high when score < 50, medium when 50 <= score < 80, low when
score >= 80. See docs/nested-and-cross-field.md.
"""
from typing import Literal

from pydantic import BaseModel


class ItemV1(BaseModel):
    id: str
    name: str
    price: float


class ItemV2(BaseModel):
    id: str
    name: str
    price: float
    discount: float | None = None  # new box inside each item


class OrderV1(BaseModel):
    customer: str
    score: int
    items: list[ItemV1]


class OrderV2(BaseModel):
    customer: str
    score: int
    items: list[ItemV2]
    risk_tier: Literal["high", "medium", "low"] | None = None  # new box
