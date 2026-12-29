-- Résultats de chaque fournisseur, mis en cache indépendamment des profils.
-- Ajout seulement : « search_cache » reste en place, une version précédente
-- peut donc redémarrer sur cette base.
CREATE TABLE provider_cache (
    key TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    kind TEXT NOT NULL,             -- general, movie, series, season, episode
    media_type TEXT,
    imdb_id TEXT,
    tmdb_id INTEGER,
    title TEXT NOT NULL DEFAULT '', -- titre ou texte recherché, normalisé
    year INTEGER,
    season INTEGER,
    episode INTEGER,
    state TEXT NOT NULL,            -- positive, empty, partial, error
    release_ids TEXT NOT NULL,      -- JSON : releases conformes, avant tout profil
    report TEXT NOT NULL,           -- JSON : bilan du fournisseur
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX provider_cache_provider ON provider_cache (provider);
CREATE INDEX provider_cache_expiry ON provider_cache (expires_at);
CREATE INDEX provider_cache_created ON provider_cache (created_at);
