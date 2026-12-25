-- A completed 1C import can leave payment rows unchanged. Publish the journal
-- change itself so that an open Payments page refreshes its import date.
CREATE TRIGGER payment_sync_lock
    BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON import_run
    FOR EACH STATEMENT EXECUTE FUNCTION payment_sync_lock();

CREATE TRIGGER payment_sync_record
    AFTER INSERT OR UPDATE OR DELETE ON import_run
    FOR EACH ROW EXECUTE FUNCTION payment_sync_record();

CREATE TRIGGER payment_sync_prune
    AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON import_run
    FOR EACH STATEMENT EXECUTE FUNCTION payment_sync_prune();
