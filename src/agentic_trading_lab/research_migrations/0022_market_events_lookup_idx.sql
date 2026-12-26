-- Index evidence origin_id and news issuer inside market_events for O(log N) single-scope scale replay (Task 4.2 / OPS-003).
CREATE INDEX market_events_scope_origin_idx
    ON research_v1.market_events (
        experiment_id, book_id, replay_id, calendar_version, (envelope->'payload'->>'origin_id')
    );

CREATE INDEX market_events_scope_news_issuer_idx
    ON research_v1.market_events (
        experiment_id, book_id, replay_id, calendar_version, (envelope#>>'{payload,data,issuer}')
    )
    WHERE envelope#>>'{payload,data,family}' = 'news';
