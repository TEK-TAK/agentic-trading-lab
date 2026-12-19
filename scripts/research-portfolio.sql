-- Owner setup on the new fictional portfolio project, not the operational D1 ledger.
BEGIN;
CREATE TABLE research.portfolio_steps (
    market text NOT NULL CHECK (market IN ('BOTH', 'NSE', 'BSE')),
    portfolio text NOT NULL CHECK (portfolio IN ('standard', 'low-cash', 'issuer-cap')),
    step integer NOT NULL CHECK (step >= 0),
    as_of timestamptz NOT NULL,
    decision_id text REFERENCES research.decisions(decision_id),
    snapshot jsonb NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (market, portfolio, step),
    UNIQUE (market, portfolio, as_of),
    CHECK (jsonb_typeof(snapshot) = 'object'),
    CHECK ((snapshot->>'cash')::numeric >= 0 AND (snapshot->>'shares')::integer >= 0)
);
GRANT SELECT, INSERT ON research.portfolio_steps TO "www-data";
COMMIT;
