"""Settings: tunables from config.yaml, secrets from the environment (.env).

Every key of config.example.yaml has a default here, and unknown keys are refused so a typo
cannot silently fall back to a default.
"""

from __future__ import annotations

import os
import re
from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Paths(_Section):
    inbox: Path = Path("./inbox")
    done: Path = Path("./done")
    data: Path = Path("./data")

    @property
    def derived(self) -> Path:
        return self.data / "derived"

    @property
    def learnings(self) -> Path:
        return self.data / "learnings.md"


class VintedCfg(_Section):
    domain: str = "fr"


class LookCfg(_Section):
    """A consistent look across the shop (see intake/look.py). Applied to both derived copies, never to originals."""

    enabled: bool = True
    target_v: float = Field(0.70, ge=0.3, le=0.95)       # median brightness a dim photo is brought toward
    max_wb_shift: float = Field(0.15, ge=0, le=0.3)      # largest white-balance correction per channel
    max_gamma_shift: float = Field(0.5, ge=0, le=1)      # how much a dim photo may be brightened
    harmonize: bool = True                               # bring every backdrop to one brightness, reduce its warm cast
    target_bg_v: float = Field(0.82, ge=0.4, le=0.95)    # brightness of the backdrop (0-1)
    unify_wall: bool = True                              # bring a painted wall (worn photos) to one colour, garment and skin untouched
    wall_color: tuple[int, int, int] = (218, 198, 120)   # the shop's wall colour
    reframe: bool = True                                 # same 3:4 frame around the garment, clutter painted over
    frame_aspect: float = Field(0.75, ge=0.5, le=1.2)    # width / height of the shop's frame
    bg_wb_strength: float = Field(0.0, ge=0, le=1)       # share of the backdrop's warm cast removed; 0 = off (a yellow wall is paint, not a cast)


class IntakeCfg(_Section):
    bulk_prefix: str = "vrac"
    stable_seconds: int = Field(20, ge=0)
    scan_every_s: int = Field(30, ge=1)
    upload_max_px: int = Field(1600, ge=256)
    llm_max_px: int = Field(512, ge=128)
    llm_jpeg_quality: int = Field(70, ge=30, le=95)
    contact_sheet_size: int = Field(24, ge=4, le=48)
    look: LookCfg = LookCfg()


class TokenPrices(_Section):
    input: float = 0.27
    cached_input: float = 0.07
    output: float = 1.10


class ClaudeCliCfg(_Section):
    """Claude Code in print mode, on the Claude subscription (no per-token bill)."""

    path: str = "claude"                      # the claude binary
    model: str = "sonnet"                     # alias or full model name
    models: dict[str, str] = {"group": "haiku"}  # per-function overrides
    max_utilization: float = Field(0.7, gt=0, le=1)  # pause above this share of a usage window

    def model_for(self, function: str) -> str:
        return self.models.get(function, self.model)


class LlmCfg(_Section):
    backend: Literal["claude-cli", "openai"] = "claude-cli"
    daily_max_calls: int = Field(200, ge=0)  # 0 = no limit
    claude_cli: ClaudeCliCfg = ClaudeCliCfg()
    price_eur_per_mtok: TokenPrices = TokenPrices()  # openai backend only
    daily_budget_eur: float = Field(1.0, ge=0)       # openai backend only
    timeout_s: int = 90


class PrepareCfg(_Section):
    min_confidence: float = Field(0.6, ge=0, le=1)
    learnings_max: int = Field(15, ge=0)
    keyword_hints_max: int = Field(8, ge=0)
    default_package: str = ""             # package size title to use when a category offers several (e.g. "Petit")
    max_consecutive_errors: int = Field(3, ge=1)
    enrichment_ttl_h: float = Field(6, gt=0)


class PricingCfg(_Section):
    discount_pct: float = Field(0, ge=0, lt=100)
    rounding: float = Field(1, gt=0)


class PublishCfg(_Section):
    mode: Literal["draft", "publish"] = "draft"
    daily_quota: int = Field(100, ge=0)
    active_hours: str = "09:00-21:00"
    delay_min_s: int = Field(240, ge=0)
    delay_max_s: int = Field(600, ge=0)
    max_consecutive_errors: int = Field(3, ge=1)

    @field_validator("active_hours")
    @classmethod
    def _hours(cls, v: str) -> str:
        if not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", v):
            raise ValueError("active_hours must look like 09:00-21:00")
        return v

    def window(self) -> tuple[time, time]:
        a, b = self.active_hours.split("-")
        return time.fromisoformat(a), time.fromisoformat(b)


class EngageCfg(_Section):
    """A short message to whoever likes one of the published listings, sent by the worker on its own."""

    enabled: bool = True
    message: str = "Bonjour {login}, merci pour ton like ! N'hésite pas si tu as une question sur « {title} »."
    max_per_day: int = Field(8, ge=0)
    every_min: float = Field(5, gt=0)             # one message per run: the gap between messages is the schedule
    active_hours: str = "09:00-21:00"
    max_age_days: float = Field(3, gt=0)          # older likes are not worth a message


class CollectCfg(_Section):
    own_every_h: float = 3
    market_every_h: float = 6
    market_pages: int = 3
    retention_days: int = 90
    gone_checks_per_run: int = Field(40, ge=0)   # one request each: is this market listing still online?
    gone_after_days: int = Field(1, ge=1)        # only check listings not seen for this long
    detail_fetches_per_run: int = Field(20, ge=0)  # one request each: description, photo count, publication date


class LabCfg(_Section):
    min_sample: int = 30


class BoosterCfg(_Section):
    stale_days: int = 10
    drop_pct: float = 10
    relist_after_days: float = Field(30, gt=0)   # 1 = after 24 h online
    relist_max_favourites: int = Field(5, ge=1)  # relist only listings with fewer likes than this
    relist_popular_after_days: float | None = Field(None, gt=0)  # listings at or over that: relist after this (None: never)
    relist_check_every_h: float = Field(24, gt=0)  # how often the worker looks for listings to relist (no Vinted read)
    offers_check_every_h: float = Field(24, gt=0)  # how often the worker reads the likes and proposes offers
    offer_after_like_h: float = Field(0, ge=0)     # an offer only once the like is this old
    relist_offer_grace_h: float = Field(168, ge=0)  # no relist this long after an offer was made on the listing
    auto_kinds: list[str] = []                     # actions approved without a human: "offer_liker", "relist", "drop_price"
    relist_daily_max: int = 5
    relist_min_gap_h: float = Field(0, ge=0)     # at least this long between two relists (0: no gap)
    relist_rotate_cover: bool = False            # relist with the next photo as cover (less like a duplicate)
    relist_hours: str | None = None              # local hours relists are proposed in, e.g. "17:00-22:00" (None: any time)

    @field_validator("relist_hours")
    @classmethod
    def _relist_hours(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", v):
            raise ValueError("relist_hours must look like 17:00-22:00")
        return v
    max_relists_per_item: int = Field(1, ge=0)   # never a relist loop
    offer_discount_pct: float = Field(10, ge=0, lt=100)
    offer_cooldown_days: int = Field(7, ge=1)    # one offer per person and per item, per week
    offers_per_item: int = Field(1, ge=1)        # people of one listing offered a price within that week
    action_interval_s: int = Field(5, ge=1)      # pause between two account actions
    daily_max_actions: int = Field(30, ge=0)


class SourcingCfg(_Section):
    monitor_interval_s: int = Field(90, ge=10)
    jitter: float = Field(0.3, ge=0, lt=1)
    anon_max_req_per_min: int = Field(20, ge=1)
    monitor_hours: str = "07:00-23:00"
    min_comps: int = Field(8, ge=1)
    handling_cost_eur: float = Field(1.0, ge=0)
    resale_commission_pct: float = Field(0, ge=0, lt=100)   # Vinted charges the buyer, not the seller
    protection_pct: float = Field(5, ge=0)                  # estimate only; the quote from Vinted wins
    protection_fixed_eur: float = Field(0.70, ge=0)
    weights: dict[str, float] = {"margin": 0.4, "roi": 0.25, "speed": 0.15, "confidence": 0.2}
    margin_target_eur: float = Field(15, gt=0)              # margin that earns the full margin score
    roi_target: float = Field(1.0, gt=0)                    # 100 % return earns the full roi score
    instant_alert_score: float = Field(0.6, ge=0, le=1)
    digest_every_min: int = Field(30, ge=1)
    quiet_hours: str = "23:00-07:00"
    purchase_mode: Literal["native_link", "assisted"] = "native_link"
    max_item_price_eur: float = Field(40, gt=0)
    daily_spend_cap_eur: float = Field(100, ge=0)
    max_purchases_per_day: int = Field(5, ge=0)
    account_action_min_interval_s: int = Field(5, ge=1)
    daily_actions_max: int = Field(100, ge=0)
    price_watch_every_h: float = Field(6, gt=0)
    ai_check_threshold: float = Field(0.7, ge=0, le=1)
    ai_checks_daily_max: int = Field(50, ge=0)


class StockCfg(_Section):
    locations: list[str] = []


class NtfyCfg(_Section):
    server: str = "https://ntfy.sh"
    topic: str = ""   # empty: no notification. Anyone who knows a topic on a public server can read it
    token: str = ""   # access token, for a protected topic




class Settings(_Section):
    timezone: str = "Europe/Paris"  # defines "today" for quotas, budgets and active hours
    paths: Paths = Paths()
    vinted: VintedCfg = VintedCfg()
    intake: IntakeCfg = IntakeCfg()
    llm: LlmCfg = LlmCfg()
    prepare: PrepareCfg = PrepareCfg()
    pricing: PricingCfg = PricingCfg()
    publish: PublishCfg = PublishCfg()
    collect: CollectCfg = CollectCfg()
    engage: EngageCfg = EngageCfg()
    lab: LabCfg = LabCfg()
    booster: BoosterCfg = BoosterCfg()
    sourcing: SourcingCfg = SourcingCfg()
    stock: StockCfg = StockCfg()
    ntfy: NtfyCfg = NtfyCfg()


class Secrets(BaseModel):
    """Values that never go in config.yaml nor in logs."""

    database_url: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: str = ""
    llm_model: str = "deepseek-flash"
    vinted_session_file: str = ""
    core_api_token: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    def __repr__(self) -> str:  # never print secrets by accident
        return "Secrets(<hidden>)"

    __str__ = __repr__


def load_dotenv(path: Path) -> None:
    """Minimal .env reader: KEY=VALUE lines, existing environment wins."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def load_settings(path: Path | None = None) -> Settings:
    if path is None:
        explicit = os.environ.get("AUTOLISTER_CONFIG")
        path = Path(explicit) if explicit else next((c for c in (Path("config.yaml"), Path("../config.yaml"))
                                                      if c.is_file()), Path("config.yaml"))
    if not path.is_file():
        return Settings()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = Settings.model_validate(data)
    # relative paths mean "next to config.yaml", so running from core/ or from the repo root gives the same result
    base = path.resolve().parent
    for name in ("inbox", "done", "data"):
        p = getattr(cfg.paths, name)
        if not p.is_absolute():
            setattr(cfg.paths, name, base / p)
    return cfg


def load_secrets() -> Secrets:
    explicit = os.environ.get("AUTOLISTER_ENV")
    for candidate in ([Path(explicit)] if explicit else [Path(".env"), Path("..") / ".env"]):
        load_dotenv(candidate)
    return Secrets(**{k: os.environ[k.upper()] for k in Secrets.model_fields if k.upper() in os.environ})


@lru_cache
def settings() -> Settings:
    return load_settings()


@lru_cache
def secrets() -> Secrets:
    return load_secrets()
