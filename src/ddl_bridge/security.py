"""Clés générées au premier démarrage, jetons Stremio révocables, signatures."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import time
from base64 import urlsafe_b64encode
from pathlib import Path

from ddl_bridge.db.database import Database

log = logging.getLogger("ddl_bridge.security")


def ensure_secret(data_dir: Path, name: str, provided: str) -> str:
    """Valeur fournie, sinon fichier ``/data/secrets/<name>`` créé en 0600."""
    if provided:
        return provided
    path = data_dir / "secrets" / name
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(32)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(value + "\n")
    log.info("secret « %s » généré dans %s", name, path)
    return value


def same_secret(expected: str, received: str | None) -> bool:
    return bool(expected) and hmac.compare_digest(expected.encode(), (received or "").encode())


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TokenStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, token: str, profile: str, label: str = "") -> None:
        """Idempotent ; ne réactive pas un jeton révoqué."""
        self.db.execute(
            "INSERT OR IGNORE INTO tokens (token_hash, profile, label, created_at) "
            "VALUES (?, ?, ?, ?)",
            (token_hash(token), profile, label, time.time()),
        )

    def create(self, profile: str, label: str = "") -> str:
        token = secrets.token_urlsafe(32)
        self.add(token, profile, label)
        return token

    def set_initial(self, token: str, profile: str) -> None:
        """Le jeton configuré remplace le précédent, qui cesse de valoir. Un jeton
        révoqué à la main le reste."""
        digest = token_hash(token)
        self.add(token, profile, "initial")
        self.db.execute(
            "UPDATE tokens SET revoked_at = NULL, label = 'initial' "
            "WHERE token_hash = ? AND label = 'remplace'",
            (digest,),
        )
        self.db.execute(
            "UPDATE tokens SET label = 'remplace', revoked_at = COALESCE(revoked_at, ?) "
            "WHERE label = 'initial' AND revoked_at IS NULL AND token_hash != ?",
            (time.time(), digest),
        )

    def active(self, ref: str, profile: str) -> bool:
        """Le jeton désigné par ``ref`` (voir ``reference``) vaut-il encore ?"""
        if len(ref) != 12 or not ref.isalnum():
            return False
        row = self.db.fetchone(
            "SELECT 1 FROM tokens WHERE token_hash LIKE ? AND profile = ? AND revoked_at IS NULL",
            (ref + "%", profile),
        )
        return row is not None

    @staticmethod
    def reference(token: str) -> str:
        """Désigne un jeton sans le révéler."""
        return token_hash(token)[:12]

    def profile_for(self, token: str) -> str | None:
        row = self.db.fetchone(
            "SELECT profile FROM tokens WHERE token_hash = ? AND revoked_at IS NULL",
            (token_hash(token),),
        )
        return row["profile"] if row else None

    def revoke(self, id_prefix: str) -> int:
        if len(id_prefix) < 8:
            return 0
        return self.db.execute(
            "UPDATE tokens SET revoked_at = ? WHERE token_hash LIKE ? AND revoked_at IS NULL",
            (time.time(), id_prefix.replace("%", "").replace("_", "") + "%"),
        )

    def list(self) -> list[dict]:
        rows = self.db.fetchall(
            "SELECT token_hash, profile, label, created_at, revoked_at FROM tokens "
            "ORDER BY created_at"
        )
        return [
            {
                "id": row["token_hash"][:12],
                "profile": row["profile"],
                "label": row["label"],
                "revoked": row["revoked_at"] is not None,
            }
            for row in rows
        ]


class Signer:
    def __init__(self, key: str) -> None:
        self._key = key.encode()

    def sign(self, *parts: object) -> str:
        message = "\x1f".join(str(part) for part in parts).encode()
        digest = hmac.new(self._key, message, hashlib.sha256).digest()
        return urlsafe_b64encode(digest[:24]).decode().rstrip("=")

    def verify(self, signature: str, *parts: object) -> bool:
        return hmac.compare_digest(self.sign(*parts).encode(), signature.encode())
