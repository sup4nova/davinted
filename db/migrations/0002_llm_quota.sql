-- Subscription-based LLM backends (claude-cli) report how much of the plan's usage windows is used.
-- Kept per call so the core can pause before the plan runs out and the studio can show it.
ALTER TABLE llm_usage ADD COLUMN quota jsonb;
