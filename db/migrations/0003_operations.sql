-- Phases 3-8: stock, publication, collection, market, keywords, lab, booster, costs.
-- Written by core/ (Vinted side) and studio/ (stock and review side); never by two writers on the same column.

ALTER TABLE items
    ADD COLUMN location       text,                 -- bin or shelf
    ADD COLUMN cost           numeric(10,2),        -- what it cost to get this item
    ADD COLUMN sold_at        timestamptz,
    ADD COLUMN sold_price     numeric(10,2),
    ADD COLUMN price_set_at   timestamptz,          -- last time the asking price changed (booster uses it)
    ADD COLUMN relist_count   integer NOT NULL DEFAULT 0,
    ADD COLUMN source         text;                 -- inbox | sourcing:<purchase id>

CREATE INDEX items_sold_idx ON items (sold_at) WHERE sold_at IS NOT NULL;

-- Every attempt to create a listing, kept even when it failed.
CREATE TABLE publish_attempts (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id      bigint      NOT NULL REFERENCES items(id),
    mode         text        NOT NULL CHECK (mode IN ('draft', 'publish')),
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    outcome      text        CHECK (outcome IN ('ok', 'failed', 'uncertain', 'blocked')),
    vinted_id    bigint,
    error        text
);
CREATE INDEX publish_attempts_day_idx ON publish_attempts (started_at);

-- Collect: views and favourites of my own listings over time.
CREATE TABLE item_snapshots (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id     bigint      NOT NULL REFERENCES items(id),
    ts          timestamptz NOT NULL DEFAULT now(),
    views       integer,
    favourites  integer,
    price       numeric(10,2),
    flags       jsonb       NOT NULL DEFAULT '{}'::jsonb      -- reserved, closed, hidden...
);
CREATE INDEX item_snapshots_item_idx ON item_snapshots (item_id, ts);

-- Market watch: what is listed, one row per listing, with price history.
CREATE TABLE market_queries (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    label       text        NOT NULL,
    text        text        NOT NULL DEFAULT '',
    catalog_id  integer,
    brand_id    integer,
    price_from  numeric(10,2),
    price_to    numeric(10,2),
    active      boolean     NOT NULL DEFAULT true,
    last_run_at timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE market_listings (
    vinted_item_id  bigint      PRIMARY KEY,
    query_id        bigint      REFERENCES market_queries(id) ON DELETE SET NULL,
    first_seen_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at    timestamptz NOT NULL DEFAULT now(),
    gone_at         timestamptz,             -- not seen any more: probably sold or removed
    title           text        NOT NULL,
    brand           text,
    catalog_id      integer,
    size            text,
    condition       text,
    price           numeric(10,2),
    total_price     numeric(10,2),
    favourites      integer,
    views           integer,
    seller_id       bigint,
    url             text
);
CREATE INDEX market_listings_cohort_idx ON market_listings (catalog_id, brand);
CREATE INDEX market_listings_seen_idx ON market_listings (last_seen_at);

CREATE TABLE market_price_history (
    vinted_item_id bigint      NOT NULL REFERENCES market_listings(vinted_item_id) ON DELETE CASCADE,
    ts             timestamptz NOT NULL DEFAULT now(),
    price          numeric(10,2) NOT NULL,
    PRIMARY KEY (vinted_item_id, ts)
);

-- Keywords: terms from titles, scored by how fast and how well the listings that carry them move.
CREATE TABLE keywords (
    term        text        NOT NULL,
    catalog_id  integer     NOT NULL DEFAULT 0,
    listings    integer     NOT NULL,
    gone_share  numeric(5,4),                -- share of those listings no longer online
    avg_favs    numeric(8,2),
    median_price numeric(10,2),
    score       numeric(8,4) NOT NULL,
    computed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (term, catalog_id)
);

-- Lab: experiments run on my own listings.
CREATE TABLE experiments (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text        NOT NULL,
    hypothesis  text,
    kind        text        NOT NULL CHECK (kind IN ('ab', 'regression')),
    variable    text        NOT NULL,        -- title_style | price_discount | photo_count | ...
    variants    jsonb       NOT NULL DEFAULT '[]'::jsonb,   -- [{"name": "A", "params": {...}}, ...]
    status      text        NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'running', 'stopped')),
    started_at  timestamptz,
    ended_at    timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Booster: proposals first, a human approves, then the Core executes one by one.
CREATE TABLE booster_actions (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id      bigint      NOT NULL REFERENCES items(id),
    kind         text        NOT NULL CHECK (kind IN ('drop_price', 'relist', 'offer_liker')),
    params       jsonb       NOT NULL DEFAULT '{}'::jsonb,
    reason       text        NOT NULL,
    status       text        NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'done', 'skipped', 'failed')),
    proposed_at  timestamptz NOT NULL DEFAULT now(),
    decided_at   timestamptz,
    executed_at  timestamptz,
    result       jsonb
);
CREATE INDEX booster_actions_status_idx ON booster_actions (status, proposed_at);
CREATE UNIQUE INDEX booster_actions_open_idx ON booster_actions (item_id, kind) WHERE status IN ('proposed', 'approved');

-- Costs other than the LLM (llm_usage already has those): a manual ledger.
CREATE TABLE expenses (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts        timestamptz NOT NULL DEFAULT now(),
    kind      text        NOT NULL,           -- purchase | shipping | supplies | other
    amount    numeric(10,2) NOT NULL,
    item_id   bigint      REFERENCES items(id),
    note      text
);
