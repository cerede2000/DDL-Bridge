ALTER TABLE interactions ADD COLUMN account_scope TEXT NOT NULL DEFAULT '';
CREATE INDEX interactions_account ON interactions (account_scope, state, created_at);
ALTER TABLE interactions ADD COLUMN kind TEXT NOT NULL DEFAULT 'delivery';
ALTER TABLE interactions ADD COLUMN payload TEXT NOT NULL DEFAULT '';
ALTER TABLE interactions ADD COLUMN title TEXT NOT NULL DEFAULT '';
