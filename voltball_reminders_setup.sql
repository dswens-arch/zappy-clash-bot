-- VoltBall lineup reminders (voltball_reminders.py). Run once in the
-- Supabase SQL editor. The bot works without these tables, but then a
-- restart can resend a reminder and /voltball_reminders can't save.

-- One row per reminder sent, so each team gets one per game.
CREATE TABLE IF NOT EXISTS voltball_lineup_reminders (
    schedule_id  TEXT NOT NULL,
    team_id      TEXT NOT NULL,
    sent_via     TEXT,                       -- dm | channel
    sent_at      TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (schedule_id, team_id)
);

-- Coaches who turned reminders off with /voltball_reminders off.
CREATE TABLE IF NOT EXISTS voltball_reminder_prefs (
    discord_user_id  TEXT PRIMARY KEY,
    opted_out        BOOLEAN DEFAULT FALSE,
    updated_at       TIMESTAMPTZ DEFAULT NOW()
);
