-- ============================================
-- THE BLOOM — Supabase table
-- Run in the Supabase SQL Editor (safe to re-run).
-- ============================================

-- One row per server: the pinned message plus the whole garden as JSON
CREATE TABLE IF NOT EXISTS bloom_gardens (
    guild_id    TEXT PRIMARY KEY,
    channel_id  TEXT,
    message_id  TEXT,
    data        JSONB NOT NULL,
    updated_at  TIMESTAMPTZ DEFAULT NOW()
);
