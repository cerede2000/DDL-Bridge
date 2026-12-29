-- La génération clôt les écritures concurrentes ; une tentative ambiguë survit
-- aux redémarrages et aux nouvelles demandes du même postUrl.
ALTER TABLE deliveries ADD COLUMN generation INTEGER NOT NULL DEFAULT 0;
ALTER TABLE deliveries ADD COLUMN send_state TEXT NOT NULL DEFAULT 'none';
UPDATE deliveries SET send_state = CASE
    WHEN state = 'submitted' THEN 'accepted'
    WHEN post_attempted_at IS NOT NULL OR post_attempts > 0 THEN 'uncertain'
    ELSE 'none'
END;
ALTER TABLE deliveries ADD COLUMN attempt_id TEXT;
ALTER TABLE deliveries ADD COLUMN selected_sources TEXT NOT NULL DEFAULT '{}';
