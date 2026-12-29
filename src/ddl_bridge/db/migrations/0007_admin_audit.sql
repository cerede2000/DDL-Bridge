-- Journal borné des opérations d'administration (sans secret ni lien).
CREATE TABLE admin_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    client TEXT NOT NULL DEFAULT '',
    via TEXT NOT NULL DEFAULT ''
);
