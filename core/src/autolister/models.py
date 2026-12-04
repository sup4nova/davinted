"""ORM view of the tables defined in db/migrations (the SQL is authoritative)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ARRAY, BigInteger, Boolean, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

TS = TIMESTAMP(timezone=True)


class Base(DeclarativeBase):
    pass


class IntakeBatch(Base):
    __tablename__ = "intake_batches"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_path: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(Text)
    signature: Mapped[str] = mapped_column(Text)
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class Item(Base):
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("intake_batches.id"))
    folder: Mapped[str | None] = mapped_column(Text)
    label: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, default="DETECTED")
    prev_state: Mapped[str | None] = mapped_column(Text)
    fail_reason: Mapped[str | None] = mapped_column(Text)
    review_reasons: Mapped[list[str]] = mapped_column(JSONB, default=list)
    questions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    notes_raw: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    catalog_id: Mapped[int | None] = mapped_column(Integer)
    category_path: Mapped[str | None] = mapped_column(Text)
    condition_id: Mapped[int | None] = mapped_column(Integer)
    brand_id: Mapped[int | None] = mapped_column(Integer)
    brand_title: Mapped[str | None] = mapped_column(Text)
    size_id: Mapped[int | None] = mapped_column(Integer)
    color_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    package_size_id: Mapped[int | None] = mapped_column(Integer)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    price_source: Mapped[str | None] = mapped_column(Text)
    floor_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    confidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    enrichment: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    enriched_at: Mapped[datetime | None] = mapped_column(TS)
    llm_output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    vinted_item_id: Mapped[int | None] = mapped_column(BigInteger)
    vinted_draft_id: Mapped[int | None] = mapped_column(BigInteger)
    published_mode: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(TS)
    variant: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    approved_at: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now(), onupdate=func.now())

    photos: Mapped[list[Photo]] = relationship(back_populates="item", order_by="Photo.position")


class Photo(Base):
    __tablename__ = "photos"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("intake_batches.id"))
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"))
    position: Mapped[int | None] = mapped_column(Integer)
    original_path: Mapped[str] = mapped_column(Text)
    upload_path: Mapped[str | None] = mapped_column(Text)
    llm_path: Mapped[str | None] = mapped_column(Text)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    format: Mapped[str | None] = mapped_column(Text)
    taken_at: Mapped[datetime | None] = mapped_column(TS)
    error: Mapped[str | None] = mapped_column(Text)
    excluded: Mapped[bool] = mapped_column(Boolean, default=False)
    exclude_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())

    item: Mapped[Item | None] = relationship(back_populates="photos")


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"))
    ts: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    kind: Mapped[str] = mapped_column(Text)
    from_state: Mapped[str | None] = mapped_column(Text)
    to_state: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class LlmUsage(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    function: Mapped[str] = mapped_column(Text)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"))
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("intake_batches.id"))
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_eur: Mapped[Decimal] = mapped_column(Numeric(10, 5), default=0)
    ok: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(Text)
    quota: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class DecisionTrace(Base):
    __tablename__ = "decision_trace"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    ts: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    field: Mapped[str] = mapped_column(Text)
    ai_value: Mapped[Any] = mapped_column(JSONB)
    human_value: Mapped[Any] = mapped_column(JSONB)
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    learned_at: Mapped[datetime | None] = mapped_column(TS)
