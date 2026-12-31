-- ============================================
-- ZAPPESE — Supabase tables
-- Run in the Supabase SQL Editor (safe to re-run).
--
-- This file holds no words. The dictionary goes in with a separate private
-- seed file that is never committed (the repo is public).
--
-- Row Level Security is switched on with no policies, so the public anon
-- key (used by the VoltBall site) can't read the dictionary. The bot must
-- use the service_role / secret key, which isn't affected by RLS.
-- /zappese-admin status shows which kind of key the bot has.
-- ============================================

-- Settings and secrets: two rows, key 'settings' and key 'secrets'.
CREATE TABLE IF NOT EXISTS zappese_config (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_at  TIMESTAMPTZ DEFAULT NOW()
);

-- One row per word. Synonyms share a meaning_key.
-- kind: job | day | hero | outcome | number
-- pool: background:<Colour> | shared | mouth:<group> | rare | hero | report
-- Hero words: kind 'hero', hero = the Hero's name as the bot knows it
-- (e.g. 'Porcupine'), or hero_asset_id for a one-off asset like King Zappy.
CREATE TABLE IF NOT EXISTS zappese_words (
    word           TEXT PRIMARY KEY,
    kind           TEXT NOT NULL,
    dialect        TEXT,
    pool           TEXT,
    meaning_key    TEXT NOT NULL,
    meaning_text   TEXT,
    time_hours     NUMERIC DEFAULT 4,
    pay_mult       NUMERIC DEFAULT 1,
    risk           TEXT DEFAULT 'mid',
    p_hit          NUMERIC,
    day_rules      JSONB DEFAULT '{}'::jsonb,
    hero           TEXT,
    hero_asset_id  BIGINT,
    effect         JSONB,
    glyph_id       INTEGER,
    active         BOOLEAN DEFAULT TRUE,
    created_at     TIMESTAMPTZ DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS zappese_words_one_per_hero
    ON zappese_words (lower(hero)) WHERE kind = 'hero' AND active AND hero IS NOT NULL;

-- One row per glyph: its strokes, and the bot-owned emoji for each of its
-- four hands once uploaded ({"0": "<:name:id>", ...}).
CREATE TABLE IF NOT EXISTS zappese_glyphs (
    glyph_id    INTEGER PRIMARY KEY,
    spec        JSONB NOT NULL,
    emoji       JSONB DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

-- One row per job. kind 'part' rows are later payments of a job that pays
-- in parts. test = an admin test job: never pays ALGO or NFTs.
CREATE TABLE IF NOT EXISTS zappese_jobs (
    id              BIGSERIAL PRIMARY KEY,
    kind            TEXT NOT NULL DEFAULT 'job',
    parent_id       BIGINT,
    discord_user_id TEXT NOT NULL,
    wallet          TEXT NOT NULL,
    zappy_asset_id  BIGINT NOT NULL,
    zappy_name      TEXT,
    card_date       DATE NOT NULL,
    card_slot       INTEGER,
    shown_words     JSONB,
    chosen_word     TEXT,
    pressed_glyph   INTEGER,
    pressed_hand    INTEGER,
    decoy           BOOLEAN DEFAULT FALSE,
    meta            JSONB DEFAULT '{}'::jsonb,
    started_at      TIMESTAMPTZ DEFAULT NOW(),
    returns_at      TIMESTAMPTZ NOT NULL,
    status          TEXT NOT NULL DEFAULT 'working',
    resolved_at     TIMESTAMPTZ,
    outcome         TEXT,
    payout          NUMERIC DEFAULT 0,
    paid            BOOLEAN DEFAULT FALSE,
    tx_id           TEXT,
    nft_prize       BIGINT,
    nft_name        TEXT,
    translator      BOOLEAN DEFAULT FALSE,
    report_text     TEXT,
    test            BOOLEAN DEFAULT FALSE
);
-- A Zappy works once a day (a Zappy sold today works for its new holder tomorrow).
CREATE UNIQUE INDEX IF NOT EXISTS zappese_jobs_zappy_day
    ON zappese_jobs (zappy_asset_id, card_date) WHERE kind = 'job' AND NOT test;
-- One press per card.
CREATE UNIQUE INDEX IF NOT EXISTS zappese_jobs_card
    ON zappese_jobs (discord_user_id, card_date, card_slot) WHERE kind = 'job';
CREATE INDEX IF NOT EXISTS zappese_jobs_due ON zappese_jobs (status, returns_at);
CREATE INDEX IF NOT EXISTS zappese_jobs_user ON zappese_jobs (discord_user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS zappese_jobs_unpaid ON zappese_jobs (paid) WHERE status = 'complete' AND payout > 0;

-- One row per holder: Translators, words they've translated, today's swap.
CREATE TABLE IF NOT EXISTS zappese_items (
    discord_user_id  TEXT PRIMARY KEY,
    translators      INTEGER NOT NULL DEFAULT 0,
    translated_words JSONB DEFAULT '[]'::jsonb,
    last_swap_date   DATE,
    swap             JSONB,
    updated_at       TIMESTAMPTZ DEFAULT NOW()
);

ALTER TABLE zappese_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE zappese_words  ENABLE ROW LEVEL SECURITY;
ALTER TABLE zappese_glyphs ENABLE ROW LEVEL SECURITY;
ALTER TABLE zappese_jobs   ENABLE ROW LEVEL SECURITY;
ALTER TABLE zappese_items  ENABLE ROW LEVEL SECURITY;
