ALTER TABLE disband_request
    ADD COLUMN self_review_override BOOLEAN NOT NULL DEFAULT FALSE,
    DROP CONSTRAINT disband_request_check,
    ADD CONSTRAINT disband_request_self_review_audit CHECK (
        self_review_override = (reviewer_id IS NOT DISTINCT FROM requester_id)
    );
