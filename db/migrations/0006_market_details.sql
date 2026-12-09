-- Market watch: what the listing page adds to the search result (description, photo count, publication date).
-- published_at is the seller's own date: with gone_at it gives the real time online, independent of scan frequency.
ALTER TABLE market_listings
    ADD COLUMN description    text,
    ADD COLUMN photo_count    integer,
    ADD COLUMN published_at   timestamptz,
    ADD COLUMN details_at     timestamptz;   -- set once the page was read (even when it had nothing), so it is not asked twice
CREATE INDEX market_listings_details_idx ON market_listings (first_seen_at DESC) WHERE details_at IS NULL AND gone_at IS NULL;
