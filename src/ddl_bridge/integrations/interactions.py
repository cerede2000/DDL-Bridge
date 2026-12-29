"""Attentes humaines privées, sans solveur ni transfert de session navigateur."""

from __future__ import annotations

import hashlib
import time
import uuid

from ddl_bridge.db.database import Database
from ddl_bridge.sdk import InteractionResume, InteractionSignal

_VISIBLE = (
    "SELECT i.id,i.release_id,i.member_id,i.profile,i.provider,i.stage,i.reason,"
    "i.http_status,i.created_at,i.expires_at,i.state,i.generation,i.kind, "
    "COALESCE(d.title,i.title) AS title "
    "FROM interactions i LEFT JOIN deliveries d ON i.kind='delivery' "
    "AND d.release_id=i.release_id AND d.profile=i.profile "
    "WHERE i.state IN ('waiting','opened','resume','checking','expired','skipped') "
)


class Interactions:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def fingerprint(instance) -> str:
        # Inclut la version réelle du plugin et les secrets désignés.
        return hashlib.sha256(
            (instance.fingerprint + instance.code_digest + instance.secrets()).encode()
        ).hexdigest()

    def expire(self) -> None:
        self.db.execute(
            "UPDATE interactions SET state='closed', generation=generation+1 "
            "WHERE state IN ('waiting','opened','resume','checking','expired','skipped') "
            "AND kind='delivery' AND NOT EXISTS (SELECT 1 FROM deliveries d "
            "WHERE d.release_id=interactions.release_id "
            "AND d.profile=interactions.profile AND d.state IN "
            "('pending','waiting_rdt','waiting_user') AND d.send_state='none')"
        )
        self.db.execute(
            "UPDATE interactions SET state='expired', generation=generation+1 "
            "WHERE state IN ('waiting','opened','resume','checking','skipped') AND expires_at <= ?",
            (time.time(),),
        )

    def purge(self) -> None:
        self.db.execute(
            "DELETE FROM interactions WHERE state IN ('closed','expired') AND expires_at<?",
            (time.time() - 86400,),
        )

    def decision(
        self, release: str, profile: str, member: str, fingerprint: str
    ) -> tuple[bool, InteractionResume | None]:
        with self.db.transaction():
            self.expire()
            row = self.db.fetchone(
                "SELECT * FROM interactions WHERE release_id=? AND profile=? AND member_id=? "
                "AND state IN ('waiting','opened','resume','checking','skipped') "
                "ORDER BY created_at DESC LIMIT 1",
                (release, profile, member),
            )
            if row is None:
                return False, None
            if row["fingerprint"] != fingerprint:
                self.db.execute(
                    "UPDATE interactions SET state='closed', generation=generation+1 WHERE id=?",
                    (row["id"],),
                )
                return False, None
            if row["state"] == "resume":
                if (
                    self.db.execute(
                        "UPDATE interactions SET state='checking', generation=generation+1 "
                        "WHERE id=? AND generation=? AND state='resume'",
                        (row["id"], row["generation"]),
                    )
                    == 1
                ):
                    return False, InteractionResume(
                        id=row["id"],
                        signal=InteractionSignal(
                            stage=row["stage"],
                            reason=row["reason"],
                            http_status=row["http_status"],
                            expires_at=row["expires_at"],
                        ),
                    )
            return True, None

    def checking(self, request: InteractionResume) -> bool:
        self.expire()
        return bool(
            self.db.fetchone(
                "SELECT 1 FROM interactions WHERE id=? AND state='checking'", (request.id,)
            )
        )

    def record(
        self,
        release: str,
        profile: str,
        member: str,
        provider: str,
        fingerprint: str,
        signal: InteractionSignal,
        account_scope: str = "",
    ) -> None:
        now = time.time()
        with self.db.transaction():
            self.expire()
            delivery = self.db.fetchone(
                "SELECT deadline_at FROM deliveries WHERE release_id=? AND profile=? "
                "AND state IN ('pending','waiting_rdt','waiting_user') AND send_state='none'",
                (release, profile),
            )
            if not delivery:
                return
            deadline = min(delivery["deadline_at"], signal.expires_at or now + 900, now + 900)
            if deadline <= now:
                return
            self.db.execute(
                "UPDATE interactions SET state='closed',generation=generation+1 "
                "WHERE release_id=? AND profile=? AND member_id=? "
                "AND state IN ('checking','expired')",
                (release, profile, member),
            )
            if self.db.fetchone(
                "SELECT 1 FROM interactions WHERE release_id=? AND profile=? AND member_id=? "
                "AND state IN ('waiting','opened','resume','checking','skipped')",
                (release, profile, member),
            ):
                return
            self.db.execute(
                "INSERT INTO interactions (id,release_id,profile,member_id,provider,fingerprint,"
                "stage,reason,http_status,created_at,expires_at,account_scope,state) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'waiting')",
                (
                    uuid.uuid4().hex,
                    release,
                    profile,
                    member,
                    provider,
                    fingerprint,
                    signal.stage,
                    signal.reason,
                    signal.http_status,
                    now,
                    deadline,
                    account_scope or fingerprint,
                ),
            )

    def close(self, release: str, profile: str) -> None:
        self.db.execute(
            "UPDATE interactions SET state='closed', generation=generation+1 "
            "WHERE release_id=? AND profile=? "
            "AND state IN ('waiting','opened','resume','checking','expired','skipped')",
            (release, profile),
        )

    def _visible(self, clause: str, *values) -> list[dict]:
        self.expire()
        return [
            dict(row)
            for row in self.db.fetchall(
                # Les clauses ajoutées sont des constantes du code.
                _VISIBLE + clause,
                values,
            )
        ]

    def list(self) -> list[dict]:
        # Les remises attendues d'abord : une recherche se refait toujours.
        return self._visible(
            "ORDER BY (i.state='expired'),(i.kind!='delivery'),i.created_at LIMIT 100"
        )

    def get(self, ident: str) -> dict | None:
        rows = self._visible("AND i.id=?", ident)
        return rows[0] if rows else None

    def _active_account(self, row) -> bool:
        return bool(
            self.db.fetchone(
                "SELECT 1 FROM interactions WHERE account_scope=? AND id<>? "
                "AND state IN ('opened','resume','checking')",
                (row["account_scope"], row["id"]),
            )
        )

    def open(self, ident: str, generation: int, fingerprint: str) -> bool:
        with self.db.transaction():
            self.expire()
            row = self.db.fetchone(
                "SELECT * FROM interactions WHERE id=? AND generation=? "
                "AND state IN ('waiting','opened') AND fingerprint=?",
                (ident, generation, fingerprint),
            )
            if not row or self._active_account(row):
                return False
            return bool(
                self.db.execute(
                    "UPDATE interactions SET state='opened',generation=generation+1 WHERE id=?",
                    (ident,),
                )
            )

    def release_open(self, ident: str, generation: int, fingerprint: str) -> bool:
        """Close a browser without signalling success; release the account reservation."""
        with self.db.transaction():
            self.expire()
            return bool(
                self.db.execute(
                    "UPDATE interactions SET state='waiting', generation=generation+1 "
                    "WHERE id=? AND generation=? AND fingerprint=? AND state='opened'",
                    (ident, generation, fingerprint),
                )
            )

    def skip(self, ident: str, generation: int, fingerprint: str) -> bool:
        with self.db.transaction():
            self.expire()
            return bool(
                self.db.execute(
                    "UPDATE interactions SET state='skipped',generation=generation+1 "
                    "WHERE id=? AND generation=? AND fingerprint=? "
                    "AND state IN ('waiting','opened')",
                    (ident, generation, fingerprint),
                )
            )

    def resume(self, ident: str, generation: int, fingerprint: str) -> bool:
        with self.db.transaction():
            self.expire()
            row = self.db.fetchone(
                "SELECT * FROM interactions WHERE id=? AND generation=? "
                "AND state IN ('waiting','opened') AND fingerprint=?",
                (ident, generation, fingerprint),
            )
            if not row or self._active_account(row):
                return False
            changed = self.db.execute(
                "UPDATE interactions SET state='resume',generation=generation+1 "
                "WHERE id=? AND generation=? AND state IN ('waiting','opened')",
                (ident, generation),
            )
            if changed:
                self.db.execute(
                    "UPDATE deliveries SET next_attempt_at=? WHERE release_id=? AND profile=? "
                    "AND send_state='none'",
                    (time.time(), row["release_id"], row["profile"]),
                )
            return bool(changed)

    def cancel(self, ident: str, generation: int, fingerprint: str) -> bool:
        with self.db.transaction():
            self.expire()
            row = self.db.fetchone(
                "SELECT release_id,profile,kind FROM interactions WHERE id=? AND generation=? "
                "AND state IN ('waiting','opened','resume','checking','expired','skipped') "
                "AND fingerprint=?",
                (ident, generation, fingerprint),
            )
            if not row:
                return False
            if row["kind"] != "delivery":
                return bool(
                    self.db.execute(
                        "UPDATE interactions SET state='closed',generation=generation+1 WHERE id=?",
                        (ident,),
                    )
                )
            changed = self.db.execute(
                "UPDATE deliveries SET state='failed',detail='annulation_admin',"
                "generation=generation+1,updated_at=? WHERE release_id=? AND profile=? "
                "AND send_state='none' AND state IN ('pending','waiting_rdt','waiting_user')",
                (time.time(), row["release_id"], row["profile"]),
            )
            if changed:
                self.close(row["release_id"], row["profile"])
            return bool(changed)

    def record_before(
        self,
        *,
        kind: str,
        member: str,
        profile: str,
        provider: str,
        fingerprint: str,
        account_scope: str,
        signal: InteractionSignal,
        title: str,
        payload: str = "",
    ) -> None:
        """Une demande avant publication : aucun NZB, aucune remise RDT."""
        if kind not in {"search", "qualification"}:
            raise ValueError("type d'interaction")
        now = time.time()
        deadline = min(now + 900, signal.expires_at or now + 900)
        if deadline <= now:
            return
        with self.db.transaction():
            self.expire()
            if self.db.fetchone(
                "SELECT 1 FROM interactions WHERE kind=? AND member_id=? AND profile=? "
                "AND provider=? AND fingerprint=? "
                "AND state IN ('waiting','opened','resume','checking','skipped')",
                (kind, member, profile, provider, fingerprint),
            ):
                return
            if (
                self.db.count(
                    "SELECT COUNT(*) FROM interactions WHERE kind!='delivery' "
                    "AND state IN ('waiting','opened','resume','checking','skipped')"
                )
                >= 100
            ):
                return
            self.db.execute(
                "INSERT INTO interactions (id,kind,release_id,member_id,profile,provider,"
                "fingerprint,account_scope,stage,reason,http_status,created_at,expires_at,"
                "state,title,payload) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'waiting',?,?)",
                (
                    uuid.uuid4().hex,
                    kind,
                    "",
                    member,
                    profile,
                    provider,
                    fingerprint,
                    account_scope,
                    signal.stage,
                    signal.reason,
                    signal.http_status,
                    now,
                    deadline,
                    title[:300],
                    payload,
                ),
            )

    def matches(self, ident: str, fingerprint: str) -> bool:
        return bool(
            self.db.fetchone(
                "SELECT 1 FROM interactions WHERE id=? AND fingerprint=?", (ident, fingerprint)
            )
        )

    def discard_before(self, ident: str) -> None:
        self.db.execute(
            "UPDATE interactions SET state='closed',generation=generation+1 "
            "WHERE id=? AND kind!='delivery' AND state='resume'",
            (ident,),
        )

    def before(self, ident: str) -> dict | None:
        row = self.db.fetchone(
            "SELECT * FROM interactions WHERE id=? AND kind!='delivery'", (ident,)
        )
        return dict(row) if row else None

    def claim_before(self, ident: str, fingerprint: str) -> InteractionResume | None:
        with self.db.transaction():
            self.expire()
            row = self.before(ident)
            if not row or row["fingerprint"] != fingerprint or row["state"] != "resume":
                return None
            self.db.execute(
                "UPDATE interactions SET state='checking',generation=generation+1 WHERE id=?",
                (ident,),
            )
            return InteractionResume(
                id=ident,
                signal=InteractionSignal(
                    stage=row["stage"],
                    reason=row["reason"],
                    http_status=row["http_status"],
                    expires_at=row["expires_at"],
                ),
            )

    def finish_before(self, request: InteractionResume, success: bool, fingerprint: str) -> bool:
        with self.db.transaction():
            self.expire()
            changed = self.db.execute(
                "UPDATE interactions SET state=?,generation=generation+1 "
                "WHERE id=? AND fingerprint=? AND state='checking' AND kind!='delivery'",
                ("closed" if success else "waiting", request.id, fingerprint),
            )
            return bool(changed and success)

    def close_before(
        self, kind: str, member: str, profile: str, provider: str, fingerprint: str
    ) -> None:
        self.db.execute(
            "UPDATE interactions SET state='closed',generation=generation+1 WHERE "
            "kind=? AND member_id=? AND profile=? AND provider=? AND fingerprint=? "
            "AND state IN ('waiting','opened','resume','checking','expired','skipped')",
            (kind, member, profile, provider, fingerprint),
        )
