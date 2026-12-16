-- Idempotency-Key records: one per (caller, key). A retried POST with the same key and the same
-- request gets the stored response; a different request with the same key is refused.
CREATE TABLE idempotency_record (
    subject          text        NOT NULL,           -- IdP subject of the caller
    key              text        NOT NULL CHECK (length(key) BETWEEN 1 AND 128),
    request_hash     bytea       NOT NULL,           -- SHA-256 of method, path, query and body
    method           text        NOT NULL,
    path             text        NOT NULL,
    state            text        NOT NULL CHECK (state IN ('in_progress', 'completed')),
    response_status  int,
    response_headers jsonb,
    response_body    bytea,
    created_at       timestamptz NOT NULL DEFAULT now(),
    locked_at        timestamptz NOT NULL DEFAULT now(), -- when the current attempt started
    expires_at       timestamptz NOT NULL,
    PRIMARY KEY (subject, key)
);
CREATE INDEX idx_idempotency_record_expires ON idempotency_record (expires_at);
