-- One row per (listing, person) we messaged because they liked the listing. The row is written before the
-- message is sent, so a crash or a retry can never message the same person twice.
CREATE TABLE like_messages (
    id              bigserial PRIMARY KEY,
    vinted_item_id  bigint      NOT NULL,
    user_id         bigint      NOT NULL,
    login           text,
    item_id         integer REFERENCES items(id) ON DELETE SET NULL,
    status          text        NOT NULL DEFAULT 'sending' CHECK (status IN ('sending', 'sent', 'failed', 'uncertain')),
    message         text,
    error           text,
    liked_at        timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    sent_at         timestamptz,
    UNIQUE (vinted_item_id, user_id)
);
CREATE INDEX like_messages_sent_at ON like_messages (sent_at);
