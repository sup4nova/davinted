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
