-- Sourcing: watch vinted.fr, score deals, alert, buy (a human always confirms), feed the stock.

CREATE TABLE monitors (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name          text        NOT NULL,
    url           text,                                   -- the pasted vinted.fr search, kept for reference
    filters       jsonb       NOT NULL DEFAULT '{}'::jsonb,  -- sent to the API: text, catalog_ids, brand_ids, price...
    local_rules   jsonb       NOT NULL DEFAULT '{}'::jsonb,  -- applied here: words, photos, lots, sellers
    interval_s    integer,                                -- null = config default
    active        boolean     NOT NULL DEFAULT true,
    paused_reason text,                                   -- set automatically on a refusal
    last_run_at   timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE seller_lists (
    seller_id  bigint      PRIMARY KEY,
    kind       text        NOT NULL CHECK (kind IN ('black', 'white')),
    reason     text,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Every listing a monitor matched, once (the primary key is the deduplication).
CREATE TABLE sourcing_seen (
    vinted_item_id bigint      PRIMARY KEY,
    monitor_id     bigint      REFERENCES monitors(id) ON DELETE SET NULL,
    first_seen_at  timestamptz NOT NULL DEFAULT now(),
    published_at   timestamptz,
    title          text        NOT NULL,
    brand          text,
    size           text,
    condition      text,
    price          numeric(10,2),
    total_price    numeric(10,2),
    seller_id      bigint,
    url            text,
    photo          text,
    score          jsonb       NOT NULL DEFAULT '{}'::jsonb,   -- resale, margin, roi, speed, confidence, deal_score, flags
    status         text        NOT NULL DEFAULT 'new' CHECK (status IN
                       ('new', 'alerted', 'digest', 'favourited', 'offered', 'buying', 'bought', 'ignored', 'filtered')),
    alerted_at     timestamptz
);
CREATE INDEX sourcing_seen_status_idx ON sourcing_seen (status, first_seen_at);

CREATE TABLE price_watches (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    vinted_item_id bigint      NOT NULL UNIQUE,            -- one watch per listing
    title          text,
    url            text,
    last_price     numeric(10,2),
    alert_below    numeric(10,2),
    status         text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'dropped', 'reserved', 'gone', 'stopped')),
    last_checked_at timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- A purchase never skips AWAITING_HUMAN: money moves only after a person confirmed this exact total.
CREATE TABLE purchases (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    vinted_item_id  bigint      NOT NULL,
    title           text,
    mode            text        NOT NULL CHECK (mode IN ('native_link', 'assisted')),
    state           text        NOT NULL DEFAULT 'PREPARED' CHECK (state IN
                        ('PREPARED', 'AWAITING_HUMAN', 'PAID', 'UNCERTAIN', 'CANCELLED', 'IN_TRANSIT', 'RECEIVED')),
    quoted_total    numeric(10,2),                         -- what Vinted said the full price is
    confirmed_total numeric(10,2),                         -- what the person typed back
    vinted_purchase_id text,
    checkout_url    text,
    est_resale      numeric(10,2),                         -- estimates at purchase time, to compare with reality
    est_margin      numeric(10,2),
    monitor_id      bigint      REFERENCES monitors(id) ON DELETE SET NULL,
    item_id         bigint      REFERENCES items(id),      -- the stock item created at purchase
    note            text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
-- one purchase in progress per listing: no double payment by construction
CREATE UNIQUE INDEX purchases_open_idx ON purchases (vinted_item_id) WHERE state IN ('PREPARED', 'AWAITING_HUMAN', 'UNCERTAIN', 'PAID', 'IN_TRANSIT');

-- The optional vision check of a deal is an LLM call too (counted in the same daily cap and costs).
ALTER TABLE llm_usage DROP CONSTRAINT llm_usage_function_check;
ALTER TABLE llm_usage ADD CONSTRAINT llm_usage_function_check
    CHECK (function IN ('group', 'describe', 'fix', 'learn', 'weekly', 'check'));
