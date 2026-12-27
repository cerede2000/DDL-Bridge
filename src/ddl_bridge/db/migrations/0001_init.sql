CREATE TABLE releases (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    media_type TEXT NOT NULL,
    norm_title TEXT NOT NULL,
    year INTEGER,
    imdb_id TEXT,
    tmdb_id INTEGER,
    season INTEGER,
    payload TEXT NOT NULL,          -- Release (JSON)
    media_title TEXT,               -- titre canonique retenu pour les Arr
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE INDEX releases_seen ON releases (first_seen DESC);
CREATE INDEX releases_title ON releases (norm_title);

CREATE TABLE search_cache (
    profile TEXT NOT NULL,
    key TEXT NOT NULL,
    release_ids TEXT NOT NULL,      -- JSON
    expires_at REAL NOT NULL,
    PRIMARY KEY (profile, key)
);

CREATE TABLE resolutions (
    release_id TEXT NOT NULL,
    link_key TEXT NOT NULL,         -- empreinte du lien candidat
    payload TEXT NOT NULL,          -- Resolution (JSON)
    expires_at REAL NOT NULL,
    PRIMARY KEY (release_id, link_key)
);

-- Identité stable d'une release chez RDT : jamais modifiée après émission.
CREATE TABLE posts (
    profile TEXT NOT NULL,
    release_id TEXT NOT NULL,
    post_url TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    PRIMARY KEY (profile, release_id)
);

CREATE TABLE deliveries (
    post_url TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    release_id TEXT NOT NULL,
    title TEXT NOT NULL,
    state TEXT NOT NULL,            -- pending, waiting_rdt, waiting_user, submitted, expired, failed
    torrent_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    deadline_at REAL NOT NULL,
    post_attempted_at REAL,         -- POST DdlLinks émis : réconcilier avant tout nouvel essai
    notified_at REAL,
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX deliveries_due ON deliveries (state, next_attempt_at);

CREATE TABLE tokens (
    token_hash TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    revoked_at REAL
);

CREATE TABLE kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    expires_at REAL
);
