-- Core operational tables. Owned by core/, read by studio/.
-- Item states are mirrored in core/src/autolister/pipeline.py (State). Change both together.

CREATE TABLE intake_batches (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_path   text        NOT NULL,
    mode          text        NOT NULL CHECK (mode IN ('folder', 'bulk')),
    signature     text        NOT NULL,          -- names, sizes and mtimes of the files when taken
    report        jsonb       NOT NULL DEFAULT '{}'::jsonb,  -- duplicates, unreadable files, grouping outcome
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE items (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id         bigint      REFERENCES intake_batches(id),
    folder           text,                       -- source folder (folder mode) or batch folder (bulk mode)
    label            text,                       -- short name: folder name or the grouping LLM's name
    state            text        NOT NULL DEFAULT 'DETECTED' CHECK (state IN (
                        'DETECTED', 'GROUPED', 'ENRICHING', 'DESCRIBING', 'NEEDS_REVIEW', 'READY',
                        'APPROVED', 'PUBLISHING', 'DRAFTED', 'PUBLISHED', 'REJECTED', 'FAILED', 'PAUSED')),
    prev_state       text,                       -- state to return to after PAUSED
    fail_reason      text,
    review_reasons   jsonb       NOT NULL DEFAULT '[]'::jsonb,  -- why NEEDS_REVIEW, readable
    questions        jsonb       NOT NULL DEFAULT '[]'::jsonb,  -- questions for the human

    notes_raw        text,                       -- notes.txt as written
    notes            jsonb       NOT NULL DEFAULT '{}'::jsonb,  -- parsed overrides; always beat the AI

    -- listing fields (filled by prepare, edited in review)
    title            text,
    description      text,
    catalog_id       integer,
    category_path    text,
    condition_id     integer,
    brand_id         integer,
    brand_title      text,
    size_id          integer,
    color_ids        integer[]   NOT NULL DEFAULT '{}',
    package_size_id  integer,
    attributes       jsonb       NOT NULL DEFAULT '{}'::jsonb,  -- {code: [option ids]}
    price            numeric(10,2),
    price_source     text,                       -- notes | vinted_mid | llm
    floor_price      numeric(10,2),
    confidence       jsonb       NOT NULL DEFAULT '{}'::jsonb,
    enrichment       jsonb,                      -- what Vinted proposed (zero-token step)
    enriched_at      timestamptz,
    llm_output       jsonb,                      -- the describe call's raw validated output

    -- publication
    vinted_item_id   bigint,
    vinted_draft_id  bigint,
    published_mode   text CHECK (published_mode IN ('draft', 'publish')),
    published_at     timestamptz,
    variant          jsonb,                      -- A/B assignment at publish time
    approved_at      timestamptz,

    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX items_state_idx ON items (state);
CREATE UNIQUE INDEX items_vinted_item_idx ON items (vinted_item_id) WHERE vinted_item_id IS NOT NULL;

CREATE TABLE photos (
    id              text        PRIMARY KEY,     -- 'ph_' + first 16 hex of sha256: stable across scans
    sha256          char(64)    NOT NULL UNIQUE,
    batch_id        bigint      NOT NULL REFERENCES intake_batches(id),
    item_id         bigint      REFERENCES items(id),
    position        integer,                     -- order inside the item; 0 is the main photo
    original_path   text        NOT NULL,
    upload_path     text,                        -- <= upload_max_px, EXIF/GPS removed
    llm_path        text,                        -- <= llm_max_px, JPEG
    width           integer,
    height          integer,
    format          text,
    taken_at        timestamptz,                 -- EXIF DateTimeOriginal when present
    error           text,                        -- decoding error; the photo stays visible
    excluded        boolean     NOT NULL DEFAULT false,
    exclude_reason  text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (NOT excluded OR exclude_reason IS NOT NULL),
    CHECK (error IS NULL OR excluded)
);
CREATE INDEX photos_item_idx ON photos (item_id, position);

CREATE TABLE events (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id     bigint      REFERENCES items(id),
    ts          timestamptz NOT NULL DEFAULT now(),
    kind        text        NOT NULL,            -- transition | intake | recover | error | note
    from_state  text,
    to_state    text,
    detail      jsonb       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX events_item_idx ON events (item_id, ts);

CREATE TABLE llm_usage (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts             timestamptz NOT NULL DEFAULT now(),
    function       text        NOT NULL CHECK (function IN ('group', 'describe', 'fix', 'learn', 'weekly')),
    item_id        bigint      REFERENCES items(id),
    batch_id       bigint      REFERENCES intake_batches(id),
    provider       text        NOT NULL,
    model          text        NOT NULL,
    input_tokens   integer     NOT NULL DEFAULT 0,
    cached_tokens  integer     NOT NULL DEFAULT 0,
    output_tokens  integer     NOT NULL DEFAULT 0,
    cost_eur       numeric(10,5) NOT NULL DEFAULT 0,
    ok             boolean     NOT NULL,
    error          text
);
CREATE INDEX llm_usage_day_idx ON llm_usage (ts);

-- Gap between what the AI proposed and what the human kept. `learn` condenses it into learnings.md.
CREATE TABLE decision_trace (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id     bigint      NOT NULL REFERENCES items(id),
    ts          timestamptz NOT NULL DEFAULT now(),
    field       text        NOT NULL,            -- catalog_id | attribute:<code> | condition_id | price | ...
    ai_value    jsonb,
    human_value jsonb,
    context     jsonb       NOT NULL DEFAULT '{}'::jsonb,
    learned_at  timestamptz
);
