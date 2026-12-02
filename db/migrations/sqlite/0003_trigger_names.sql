-- Roomly schema v3 for the SQLite fallback: trigger names as in SSDS Table 11-2.
-- Mirrors ../postgres/0003_trigger_names.sql; change both together. Do not add BEGIN/COMMIT.
--
-- The membership and commute triggers already carry their Table 11-2 names here. SQLite has no
-- INSERT OR UPDATE trigger, so the poll rule keeps two triggers: poll_vote_poll_open for inserts,
-- and poll_vote_poll_open_update for changed votes.

DROP TRIGGER poll_vote_open_insert;
DROP TRIGGER poll_vote_open_update;

CREATE TRIGGER poll_vote_poll_open BEFORE INSERT ON poll_vote
WHEN EXISTS (SELECT 1 FROM poll p WHERE p.id = NEW.poll_id AND p.state = 'closed')
BEGIN SELECT RAISE(ABORT, 'poll_vote_poll_open: poll is closed'); END;

CREATE TRIGGER poll_vote_poll_open_update BEFORE UPDATE ON poll_vote
WHEN EXISTS (SELECT 1 FROM poll p WHERE p.id = NEW.poll_id AND p.state = 'closed')
BEGIN SELECT RAISE(ABORT, 'poll_vote_poll_open: poll is closed'); END;
