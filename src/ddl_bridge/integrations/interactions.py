"""Attentes humaines privées liées à la seule remise existante.

Une demande de reprise n'est jamais une confirmation de session : le fournisseur
doit rendre des liens de nouveau, via sa propre session autorisée. Ni navigateur
automatisé, ni transfert de cookies, ni appel direct à RDT.
"""

from __future__ import annotations

import hashlib
import time
import uuid

from ddl_bridge.db.database import Database
from ddl_bridge.sdk import InteractionSignal


class Interactions:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def fingerprint(instance) -> str:
        # Relire les secrets désignés : un changement de compte invalide l'attente.
        return hashlib.sha256((instance.fingerprint + instance.secrets()).encode()).hexdigest()

    def expire(self) -> None:
        self.db.execute(
            "UPDATE interactions SET state='closed', generation=generation+1 "
            "WHERE state IN ('waiting','resume','checking','expired') AND (NOT EXISTS "
            "(SELECT 1 FROM deliveries d WHERE d.release_id=interactions.release_id "
            "AND d.profile=interactions.profile AND d.state IN "
            "('pending','waiting_rdt','waiting_user') AND d.send_state='none'))",
        )
        self.db.execute(
            "UPDATE interactions SET state='expired', generation=generation+1 "
            "WHERE state IN ('waiting','resume','checking') AND expires_at <= ?",
            (time.time(),),
        )

    def waiting(self, release: str, profile: str, member: str, fingerprint: str) -> bool:
        self.expire()
        row = self.db.fetchone(
            "SELECT id, state, generation, fingerprint FROM interactions "
            "WHERE release_id=? AND profile=? AND member_id=? "
            "AND state IN ('waiting','resume','checking','expired') "
            "ORDER BY created_at DESC LIMIT 1",
            (release, profile, member),
        )
        if row is None:
            return False
        if row["fingerprint"] != fingerprint:
            self.db.execute(
                "UPDATE interactions SET state='closed', generation=generation+1 "
                "WHERE id=? AND generation=?",
                (row["id"], row["generation"]),
            )
            return False
        if row["state"] == "resume":
            # Une seule opération peut consommer la reprise. Un autre worker attend.
            consumed = self.db.execute(
                "UPDATE interactions SET state='checking', generation=generation+1 "
                "WHERE id=? AND generation=? AND state='resume'",
                (row["id"], row["generation"]),
            )
            return consumed != 1
        return True

    def record(
        self,
        release: str,
        profile: str,
        member: str,
        provider: str,
        fingerprint: str,
        signal: InteractionSignal,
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
                "WHERE release_id=? AND profile=? AND member_id=? AND state='checking'",
                (release, profile, member),
            )
            if self.db.fetchone(
                "SELECT 1 FROM interactions WHERE release_id=? AND profile=? AND member_id=? "
                "AND state IN ('waiting','resume','expired')",
                (release, profile, member),
            ):
                return
            self.db.execute(
                "INSERT INTO interactions (id,release_id,profile,member_id,provider,fingerprint,"
                "stage,reason,http_status,created_at,expires_at,state) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,'waiting')",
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
                ),
            )

    def close(self, release: str, profile: str) -> None:
        self.db.execute(
            "UPDATE interactions SET state='closed', generation=generation+1 "
            "WHERE release_id=? AND profile=? "
            "AND state IN ('waiting','resume','checking','expired')",
            (release, profile),
        )

    def list(self) -> list[dict]:
        self.expire()
        return [
            dict(row)
            for row in self.db.fetchall(
                "SELECT i.id,i.release_id,i.member_id,i.profile,i.provider,i.stage,i.reason,"
                "i.http_status,i.created_at,i.expires_at,i.state,i.generation,d.title "
                "FROM interactions i JOIN deliveries d ON d.release_id=i.release_id "
                "AND d.profile=i.profile "
                "WHERE i.state IN ('waiting','resume','checking','expired') "
                "ORDER BY i.created_at LIMIT 100"
            )
        ]

    def resume(self, ident: str, generation: int, fingerprint: str) -> bool:
        with self.db.transaction():
            self.expire()
            row = self.db.fetchone(
                "SELECT release_id,profile FROM interactions WHERE id=? AND generation=? "
                "AND state='waiting' AND fingerprint=?",
                (ident, generation, fingerprint),
            )
            if not row:
                return False
            changed = self.db.execute(
                "UPDATE interactions SET state='resume',generation=generation+1 "
                "WHERE id=? AND generation=? AND state='waiting'",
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
                "SELECT release_id,profile FROM interactions WHERE id=? AND generation=? "
                "AND state IN ('waiting','resume','checking','expired') AND fingerprint=?",
                (ident, generation, fingerprint),
            )
            if not row:
                return False
            changed = self.db.execute(
                "UPDATE deliveries SET state='failed',detail='annulation_admin',"
                "generation=generation+1,updated_at=? WHERE release_id=? AND profile=? "
                "AND send_state='none' AND state IN ('pending','waiting_rdt','waiting_user')",
                (time.time(), row["release_id"], row["profile"]),
            )
            if changed:
                self.close(row["release_id"], row["profile"])
            return bool(changed)
