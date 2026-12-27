"""SQLite en mode WAL et migrations numérotées. Seul cache du service."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS = Path(__file__).parent / "migrations"


class Database:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "busy_timeout=5000"):
            self._conn.execute(f"PRAGMA {pragma}")
        self.migrate()

    def migrate(self) -> None:
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)"
            )
            done = {row[0] for row in self._conn.execute("SELECT version FROM schema_migrations")}
            for script in sorted(MIGRATIONS.glob("*.sql")):
                version = int(script.name.split("_", 1)[0])
                if version in done:
                    continue
                self._conn.executescript(
                    "BEGIN;\n"
                    + script.read_text(encoding="utf-8")
                    + f"\nINSERT INTO schema_migrations VALUES ({version});\nCOMMIT;"
                )

    def execute(self, sql: str, params: Iterable = ()) -> int:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).rowcount

    def fetchall(self, sql: str, params: Iterable = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    def fetchone(self, sql: str, params: Iterable = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchone()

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
        self.execute("DELETE FROM resolutions WHERE expires_at < ?", (now,))
        self.execute("DELETE FROM kv WHERE expires_at IS NOT NULL AND expires_at < ?", (now,))

    def close(self) -> None:
        with self._lock:
            self._conn.close()
