-- Les recherches négatives et partielles ne doivent pas devenir des succès
-- silencieux au passage par le cache. Aucun changement de l'index ou de RDT.
ALTER TABLE search_cache ADD COLUMN reports TEXT NOT NULL DEFAULT '[]';
DELETE FROM search_cache;
