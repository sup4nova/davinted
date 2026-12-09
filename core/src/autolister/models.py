"""ORM view of the tables defined in db/migrations (the SQL is authoritative)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ARRAY, BigInteger, Boolean, ForeignKey, Integer, Numeric, SmallInteger, String, Text, func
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
    location: Mapped[str | None] = mapped_column(Text)
    cost: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    sold_at: Mapped[datetime | None] = mapped_column(TS)
    sold_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    price_set_at: Mapped[datetime | None] = mapped_column(TS)
    relist_count: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str | None] = mapped_column(Text)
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
    rotation: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")  # clockwise degrees, derived copies only
    retouch: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")  # regions erased on derived copies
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


class PublishAttempt(Base):
    __tablename__ = "publish_attempts"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    mode: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    outcome: Mapped[str | None] = mapped_column(Text)
    vinted_id: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None] = mapped_column(Text)


class ItemSnapshot(Base):
    __tablename__ = "item_snapshots"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    ts: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    views: Mapped[int | None] = mapped_column(Integer)
    favourites: Mapped[int | None] = mapped_column(Integer)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    flags: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class MarketQuery(Base):
    __tablename__ = "market_queries"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    label: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text, default="")
    catalog_id: Mapped[int | None] = mapped_column(Integer)
    brand_id: Mapped[int | None] = mapped_column(Integer)
    price_from: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    price_to: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(TS)


class MarketListing(Base):
    __tablename__ = "market_listings"
    vinted_item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    query_id: Mapped[int | None] = mapped_column(ForeignKey("market_queries.id"))
    first_seen_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    gone_at: Mapped[datetime | None] = mapped_column(TS)
    title: Mapped[str] = mapped_column(Text)
    brand: Mapped[str | None] = mapped_column(Text)
    catalog_id: Mapped[int | None] = mapped_column(Integer)
    size: Mapped[str | None] = mapped_column(Text)
    condition: Mapped[str | None] = mapped_column(Text)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    total_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    favourites: Mapped[int | None] = mapped_column(Integer)
    views: Mapped[int | None] = mapped_column(Integer)
    seller_id: Mapped[int | None] = mapped_column(BigInteger)
    url: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    photo_count: Mapped[int | None] = mapped_column(Integer)
    published_at: Mapped[datetime | None] = mapped_column(TS)
    details_at: Mapped[datetime | None] = mapped_column(TS)


class MarketPrice(Base):
    __tablename__ = "market_price_history"
    vinted_item_id: Mapped[int] = mapped_column(ForeignKey("market_listings.vinted_item_id"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(TS, primary_key=True, server_default=func.now())
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))


class Keyword(Base):
    __tablename__ = "keywords"
    term: Mapped[str] = mapped_column(Text, primary_key=True)
    catalog_id: Mapped[int] = mapped_column(Integer, primary_key=True, default=0)
    listings: Mapped[int] = mapped_column(Integer)
    gone_share: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    avg_favs: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    median_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    score: Mapped[Decimal] = mapped_column(Numeric(8, 4))
    computed_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class Experiment(Base):
    __tablename__ = "experiments"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    hypothesis: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    variable: Mapped[str] = mapped_column(Text)
    variants: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(Text, default="draft")
    started_at: Mapped[datetime | None] = mapped_column(TS)
    ended_at: Mapped[datetime | None] = mapped_column(TS)


class BoosterAction(Base):
    __tablename__ = "booster_actions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    kind: Mapped[str] = mapped_column(Text)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="proposed")
    proposed_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(TS)
    executed_at: Mapped[datetime | None] = mapped_column(TS)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class Expense(Base):
    __tablename__ = "expenses"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    kind: Mapped[str] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"))
    note: Mapped[str | None] = mapped_column(Text)


class Monitor(Base):
    __tablename__ = "monitors"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    filters: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    local_rules: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    interval_s: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    paused_reason: Mapped[str | None] = mapped_column(Text)
    last_run_at: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class SellerList(Base):
    __tablename__ = "seller_lists"
    seller_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class SourcingSeen(Base):
    __tablename__ = "sourcing_seen"
    vinted_item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    monitor_id: Mapped[int | None] = mapped_column(ForeignKey("monitors.id"))
    first_seen_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(TS)
    title: Mapped[str] = mapped_column(Text)
    brand: Mapped[str | None] = mapped_column(Text)
    size: Mapped[str | None] = mapped_column(Text)
    condition: Mapped[str | None] = mapped_column(Text)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    total_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    seller_id: Mapped[int | None] = mapped_column(BigInteger)
    url: Mapped[str | None] = mapped_column(Text)
    photo: Mapped[str | None] = mapped_column(Text)
    score: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(Text, default="new")
    alerted_at: Mapped[datetime | None] = mapped_column(TS)


class PriceWatch(Base):
    __tablename__ = "price_watches"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    vinted_item_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    title: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    last_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    alert_below: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    status: Mapped[str] = mapped_column(Text, default="active")
    last_checked_at: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class Purchase(Base):
    __tablename__ = "purchases"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    vinted_item_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str | None] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, default="PREPARED")
    quoted_total: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    confirmed_total: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    vinted_purchase_id: Mapped[str | None] = mapped_column(Text)
    checkout_url: Mapped[str | None] = mapped_column(Text)
    est_resale: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    est_margin: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    monitor_id: Mapped[int | None] = mapped_column(ForeignKey("monitors.id"))
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(Text, default="queued")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(TS)
    finished_at: Mapped[datetime | None] = mapped_column(TS)


class LikeMessage(Base):
    __tablename__ = "like_messages"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    vinted_item_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    login: Mapped[str | None] = mapped_column(Text)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(Text, default="sending")
    message: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    liked_at: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(TS)


class ScheduleState(Base):
    __tablename__ = "schedule_state"
    task: Mapped[str] = mapped_column(Text, primary_key=True)
    last_at: Mapped[datetime] = mapped_column(TS)
