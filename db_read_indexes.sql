-- db_read_indexes.sql
-- Indexes for the columns the bot's background loops filter on, so each
-- poll reads a few index pages instead of scanning the whole table.
-- Safe to run more than once (IF NOT EXISTS). Run in the Supabase SQL
-- editor when the database is healthy; each one takes a moment on a
-- small table. Nothing here changes any data.

-- VoltBall resolver + lineup reminders + watchdog:
--   unresolved pairings ordered by kickoff time
CREATE INDEX IF NOT EXISTS voltball_schedule_unresolved_kickoff
    ON voltball_schedule (scheduled_kickoff_at)
    WHERE resolved_at IS NULL;

-- VoltBall kickoff post poller
CREATE INDEX IF NOT EXISTS voltball_matches_kickoff_unposted
    ON voltball_matches (kickoff_post_at)
    WHERE kickoff_posted_at IS NULL;

-- VoltBall recap post poller
CREATE INDEX IF NOT EXISTS voltball_matches_recap_unposted
    ON voltball_matches (recap_post_at)
    WHERE recap_posted_at IS NULL;

-- Lineup reminder "has this team set a lineup?" check
CREATE INDEX IF NOT EXISTS voltball_lineups_team_week
    ON voltball_lineups (team_id, week_number);

-- Auction checker
CREATE INDEX IF NOT EXISTS clash_auctions_status_ends
    ON clash_auctions (status, ends_at);

-- Spark Jobs / Spark Office resolvers (every 5 minutes)
CREATE INDEX IF NOT EXISTS spark_job_log_working_resolve
    ON spark_job_log (resolve_at)
    WHERE status = 'working';

CREATE INDEX IF NOT EXISTS spark_office_log_working_resolve
    ON spark_office_log (resolve_at)
    WHERE status = 'working';

-- News "breaking upset" check (late-round upsets in the last 3 hours)
CREATE INDEX IF NOT EXISTS battles_upset_played
    ON battles (played_at DESC)
    WHERE is_upset = true;
