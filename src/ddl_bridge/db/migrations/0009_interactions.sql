CREATE TABLE interactions (
    id TEXT PRIMARY KEY,
    release_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    provider TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    stage TEXT NOT NULL,
    reason TEXT NOT NULL,
    http_status INTEGER,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    state TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX interactions_delivery ON interactions (release_id, profile, state);
