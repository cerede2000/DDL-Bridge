-- Substitution d'édition : la taille vue en premier fait foi. Si la source change
-- de fichier sous la même référence, la ligne est retirée et une nouvelle
-- recherche crée une release d'identifiant différent.
ALTER TABLE releases ADD COLUMN base_id TEXT;
ALTER TABLE releases ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
ALTER TABLE releases ADD COLUMN size_ref INTEGER;
ALTER TABLE releases ADD COLUMN superseded INTEGER NOT NULL DEFAULT 0;
UPDATE releases SET base_id = id, size_ref = json_extract(payload, '$.size');
CREATE INDEX releases_base ON releases (base_id);

-- Tailles constatées par lien ou par sonde, pour les sources qui n'en déclarent pas.
CREATE TABLE observed (
    release_id TEXT NOT NULL,
    slot TEXT NOT NULL,
    size INTEGER NOT NULL,
    PRIMARY KEY (release_id, slot)
);
-- Les résolutions portent désormais l'empreinte de la configuration.
DELETE FROM resolutions;
