"""SQLite en mode WAL et migrations numérotées. Seul cache du service."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS = Path(__file__).parent / "migrations"


def _statements(script: str) -> Iterator[str]:
    """Les ordres d'un script, un à un : ``executescript`` validerait la transaction."""
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""


class Database:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._enter_wal()
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self.migrate()

    def _enter_wal(self) -> None:
        """Le changement de journal ne respecte pas ``busy_timeout`` : un autre
        processus qui démarre au même instant est attendu ici."""
        for attempt in range(50):
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError:
                if attempt == 49:
                    raise
                time.sleep(0.1)

    def migrate(self) -> None:
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)"
            )
            for script in sorted(MIGRATIONS.glob("*.sql")):
                version = int(script.name.split("_", 1)[0])
                # Verrou d'écriture avant de regarder : deux processus qui démarrent
                # ensemble n'appliquent la migration qu'une fois.
                with self.transaction():
                    if self.fetchone(
                        "SELECT 1 FROM schema_migrations WHERE version = ?", [version]
                    ):
                        continue
                    for statement in _statements(script.read_text(encoding="utf-8")):
                        self._conn.execute(statement)
                    self._conn.execute("INSERT INTO schema_migrations VALUES (?)", (version,))

    def execute(self, sql: str, params: Iterable = ()) -> int:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).rowcount

    def fetchall(self, sql: str, params: Iterable = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    def fetchone(self, sql: str, params: Iterable = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchone()

    def count(self, sql: str, params: Iterable = ()) -> int:
        """Première colonne d'un ``SELECT COUNT(*)``."""
        row = self.fetchone(sql, params)
        return int(row[0]) if row else 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def purge_expired(self) -> None:
        now = time.time()
        self.execute("DELETE FROM search_cache WHERE expires_at < ?", (now,))
        self.execute("DELETE FROM provider_cache WHERE expires_at < ?", (now,))
        self.execute("DELETE FROM resolutions WHERE expires_at < ?", (now,))
        self.execute("DELETE FROM kv WHERE expires_at IS NOT NULL AND expires_at < ?", (now,))

    def close(self) -> None:
        with self._lock:
            self._conn.close()
