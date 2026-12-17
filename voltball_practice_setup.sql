-- VoltBall practice day (voltball_practice.py). Run once in the Supabase
-- SQL editor. Until it exists the bot keeps working: picks can't be
-- saved and every game plays with no drill.

-- One drill pick per team per week. Picks lock when the week opens
-- (Saturday 9 AM); the bot enforces that, not the table.
CREATE TABLE IF NOT EXISTS voltball_practice (
    season_id    TEXT NOT NULL,
    week_number  INTEGER NOT NULL,
    team_id      TEXT NOT NULL,
    drill        TEXT NOT NULL,          -- run_game | playbook | tackling | two_minute | conditioning
    picked_by    TEXT,                   -- Discord user id of the coach
    picked_at    TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (team_id, week_number)
);

CREATE INDEX IF NOT EXISTS voltball_practice_season_week
    ON voltball_practice (season_id, week_number);
