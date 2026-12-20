-- Evidence of a check, not an authorization or a permanently cached verdict.
CREATE TABLE research_v1.readiness_observations (
    source_id research_v1.identifier NOT NULL,
    adapter_version research_v1.identifier NOT NULL,
    data_class text NOT NULL CHECK (data_class IN ('fictional', 'historical')),
    purpose research_v1.identifier NOT NULL,
    destination research_v1.identifier NOT NULL,
    observed_at timestamptz NOT NULL CHECK (isfinite(observed_at)),
    source_ref research_v1.digest NOT NULL,
    configured boolean,
    authentication text NOT NULL CHECK (authentication IN ('unknown', 'not_required', 'authenticated', 'failed')),
    permission text NOT NULL CHECK (permission IN ('unknown', 'permitted', 'denied')),
    last_valid_receipt_at timestamptz,
    expected_cadence_seconds integer NOT NULL CHECK (expected_cadence_seconds > 0),
    max_age_seconds integer NOT NULL CHECK (max_age_seconds > 0),
    coverage text NOT NULL CHECK (coverage IN ('complete', 'partial', 'missing')),
    failure_category text CHECK (failure_category IN (
        'configuration', 'authentication', 'permission', 'transport', 'timeout', 'rate_limit',
        'validation', 'coverage', 'storage', 'unknown'
    )),
    PRIMARY KEY (source_id, adapter_version, data_class, purpose, destination, observed_at),
    CHECK (last_valid_receipt_at IS NULL OR
           (isfinite(last_valid_receipt_at) AND last_valid_receipt_at <= observed_at)),
    CHECK (coverage = 'missing' OR last_valid_receipt_at IS NOT NULL)
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.readiness_observations
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();
