-- Roomly schema v4 (PostgreSQL): when a listing first entered search.
-- Mirrors ../sqlite/0004_listing_listed_at.sql; change both together.
--
-- New-match alerts (R-6.1) look for listings that entered search since a saved search last
-- looked. A listing an administrator approves, or a held duplicate kept separate, enters search
-- after it was stored, so created_at would miss it. listed_at is set by trigger the first time
-- the status becomes 'searchable' and never changes after that: a listing removed and restored
-- is not new again.

ALTER TABLE listing ADD COLUMN listed_at timestamptz;
UPDATE listing SET listed_at = created_at WHERE status IN ('searchable', 'removed', 'merged');

CREATE FUNCTION set_listing_listed_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status = 'searchable' AND NEW.listed_at IS NULL THEN
        NEW.listed_at := now();
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER listing_listed_at BEFORE INSERT OR UPDATE OF status ON listing
    FOR EACH ROW EXECUTE FUNCTION set_listing_listed_at();
CREATE INDEX listing_listed_at_idx ON listing (listed_at) WHERE status = 'searchable';
