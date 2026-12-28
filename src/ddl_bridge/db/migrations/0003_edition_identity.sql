-- L'identité des releases a changé : les anciennes lignes pouvaient mêler deux
-- éditions. L'index et les caches se reconstruisent ; les remises ouvertes sont
-- abandonnées, à relancer depuis Sonarr ou Radarr.
DELETE FROM releases;
DELETE FROM search_cache;
DELETE FROM resolutions;
UPDATE deliveries SET state = 'failed', detail = 'mise_a_jour_relancer_le_grab'
WHERE state IN ('pending', 'waiting_rdt', 'waiting_user');
