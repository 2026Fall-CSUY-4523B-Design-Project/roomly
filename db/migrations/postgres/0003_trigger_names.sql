-- Roomly schema v3 (PostgreSQL): trigger names as in SSDS Table 11-2.
-- Mirrors ../sqlite/0003_trigger_names.sql; change both together.
--
-- Rules and error constraint names are unchanged, so the previous release still runs against
-- this schema. The one membership trigger becomes two, one per rule. Postgres fires BEFORE
-- triggers in name order, so eligibility is still checked before the six-member limit.

DROP TRIGGER group_membership_check ON group_membership;
DROP FUNCTION check_group_membership();

CREATE FUNCTION check_group_membership_eligible() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.left_at IS NULL AND EXISTS (SELECT 1 FROM app_user u
                                        WHERE u.id = NEW.user_id AND (u.role = 'admin' OR u.deleted_at IS NOT NULL)) THEN
        RAISE EXCEPTION 'administrators and deleted accounts cannot be group members'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'group_membership_eligible';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER group_membership_eligible BEFORE INSERT ON group_membership
    FOR EACH ROW EXECUTE FUNCTION check_group_membership_eligible();

CREATE FUNCTION check_group_membership_max_six() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.left_at IS NOT NULL THEN
        RETURN NEW;
    END IF;
    PERFORM 1 FROM user_group g WHERE g.id = NEW.group_id FOR UPDATE;  -- serialize joins per group
    IF (SELECT count(*) FROM group_membership m
        WHERE m.group_id = NEW.group_id AND m.left_at IS NULL AND m.id <> NEW.id) >= 6 THEN
        RAISE EXCEPTION 'a group has at most 6 current members'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'group_membership_max_six';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER group_membership_max_six BEFORE INSERT ON group_membership
    FOR EACH ROW EXECUTE FUNCTION check_group_membership_max_six();

ALTER TRIGGER commute_destination_limit ON commute_destination RENAME TO commute_destination_max_three;
ALTER TRIGGER poll_vote_open ON poll_vote RENAME TO poll_vote_poll_open;
