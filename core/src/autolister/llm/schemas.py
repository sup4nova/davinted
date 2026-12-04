"""Strict contracts for LLM answers. Anything else is rejected, not repaired."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GroupItem(_Strict):
    photos: list[int] = Field(min_length=1)
    name: str = Field(min_length=1, max_length=80)


class GroupExcluded(_Strict):
    photo: int
    reason: str = Field(min_length=2, max_length=200)


class GroupOutput(_Strict):
    items: list[GroupItem]
    excluded: list[GroupExcluded] = []
    unsure: list[tuple[int, int]] = []  # pairs of item indexes (1-based) the model hesitated between


class DescribeOutput(_Strict):
    """One call per item. Ids must come from the lists in the prompt; anything else is dropped later."""

    title: str = Field(min_length=3, max_length=100)
    description: str = Field(min_length=10, max_length=2000)
    category_id: int | None = None
    brand: str | None = Field(None, max_length=80)
    condition_id: int | None = None
    attributes: dict[str, list[int]] = {}
    price_estimate: float | None = Field(None, ge=0)
    confidence: dict[str, float] = {}     # field -> 0..1 (category, brand, condition, attributes, price)
    questions: list[str] = []             # what the seller should answer


class LearnOutput(_Strict):
    learnings: list[str] = Field(max_length=40)
