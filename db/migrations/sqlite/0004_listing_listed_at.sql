-- Roomly schema v4 for the SQLite fallback: when a listing first entered search.
-- Mirrors ../postgres/0004_listing_listed_at.sql; change both together. Do not add BEGIN/COMMIT.
--
-- SQLite has no BEFORE trigger that can change NEW, so two AFTER triggers fill listed_at the
-- first time the status becomes 'searchable'. RETURNING does not see their change; nothing reads
-- listed_at from a row just written.

ALTER TABLE listing ADD COLUMN listed_at TEXT;
UPDATE listing SET listed_at = created_at WHERE status IN ('searchable', 'removed', 'merged');

CREATE TRIGGER listing_listed_at AFTER INSERT ON listing
WHEN NEW.status = 'searchable' AND NEW.listed_at IS NULL
BEGIN UPDATE listing SET listed_at = now() WHERE id = NEW.id; END;

CREATE TRIGGER listing_listed_at_update AFTER UPDATE OF status ON listing
WHEN NEW.status = 'searchable' AND NEW.listed_at IS NULL
BEGIN UPDATE listing SET listed_at = now() WHERE id = NEW.id; END;

CREATE INDEX listing_listed_at_idx ON listing (listed_at) WHERE status = 'searchable';
