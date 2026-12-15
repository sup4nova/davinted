-- Offers to people who liked a listing: one open offer per (listing, person) instead of one per listing,
-- so several people who liked the same listing can each get one (booster.offers_per_item). Price drops and
-- relists keep one open action per listing.
DROP INDEX booster_actions_open_idx;
CREATE UNIQUE INDEX booster_actions_open_idx ON booster_actions (item_id, kind)
    WHERE status IN ('proposed', 'approved') AND kind <> 'offer_liker';
CREATE UNIQUE INDEX booster_actions_open_offer_idx ON booster_actions (item_id, ((params->>'user_id')))
    WHERE status IN ('proposed', 'approved') AND kind = 'offer_liker';
