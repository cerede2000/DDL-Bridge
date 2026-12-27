-- Nombre d'envois de liens, distinct des sondages et des attentes.
ALTER TABLE deliveries ADD COLUMN post_attempts INTEGER NOT NULL DEFAULT 0;
