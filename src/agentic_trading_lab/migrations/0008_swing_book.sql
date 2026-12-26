-- Append-only event log for swing paper books. State is rebuilt from the events.
CREATE TABLE swing_events (
    book TEXT NOT NULL,
    sequence INTEGER NOT NULL CHECK (sequence > 0),
    event_type TEXT NOT NULL,
    event_key TEXT NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (book, sequence),
    UNIQUE (book, event_key)
);

GRANT SELECT, INSERT ON swing_events TO d1_ledger_role;
