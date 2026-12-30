"""Le compte d'un débrideur, tel que le noyau l'utilise.

Une clé a ses limites : concurrence, cadence, ``Retry-After`` et refus du compte.
La préqualification (Download et Stream) et la remise d'une adresse de lecture
(Stream) passent toutes par ici ; avec la même clé, elles partagent le même
objet, donc les mêmes limites.

``generation`` change avec la clé : un constat ou une référence obtenus avec une
clé ne valent pas avec une autre.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from ddl_bridge.integrations.alldebrid import ACCOUNT_ERRORS, AllDebridClient, AllDebridError

log = logging.getLogger("ddl_bridge.debrid")

# 4 appels de front et environ 8 par seconde (limite officielle : 12 par seconde
# et 600 par minute).
CONCURRENCY = 4
INTERVAL = 0.12
ACCOUNT_SECONDS = 600.0  # compte refusé : plus rien avant ce délai
DEFAULT_RETRY = 30.0
MAX_RETRY = 86400.0
IDENTITY_RETRY = 60.0
# Refus qui valent pour la clé entière. Les autres (compte non premium, serveur
# refusé) ne visent que l'usage qui les a reçus.
KEY_ERRORS = frozenset({"cle_absente", "cle_invalide", "cle_bloquee", "compte_suspendu"})


def account_identity(username: object) -> str:
    """Empreinte d'un nom de compte, pour comparer sans le conserver."""
    if not isinstance(username, str) or not username.strip():
        return ""
    return hashlib.sha256(username.strip().lower().encode()).hexdigest()[:16]


class DebridAccount:
    def __init__(
        self, client: AllDebridClient, *, key: str, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.client = client
        self.configured = bool(key)
        self.generation = hashlib.sha256(key.encode()).hexdigest()[:12] if key else "sans-cle"
        self.clock = clock
        self._limit = asyncio.Semaphore(CONCURRENCY)
        self._next_start = 0.0
        self._retry_until = 0.0
        self._blocked: dict[str, tuple[str, float]] = {}  # "" : toute la clé
        self._identity = ""
        self._identity_after = 0.0

    def blocked(self, usage: str) -> str:
        """Le refus du compte en cours pour cet usage, sinon ""."""
        for scope in ("", usage):
            found = self._blocked.get(scope)
            if found and found[1] > self.clock():
                return found[0]
        return ""

    def retry_in(self) -> float:
        """Secondes à attendre après une limite d'appels, sinon 0."""
        return max(0.0, self._retry_until - self.clock())

    def accepted(self, usage: str) -> None:
        self._blocked.pop("", None)
        self._blocked.pop(usage, None)

    def failed(self, error: AllDebridError, usage: str) -> None:
        """Retient ce qui vise le compte, pas le fichier."""
        if error.code in ACCOUNT_ERRORS:
            scope = "" if error.code in KEY_ERRORS else usage
            if self._blocked.get(scope, ("",))[0] != error.code:
                log.warning("compte AllDebrid refusé : %s", error.code)
            self._blocked[scope] = (error.code, self.clock() + ACCOUNT_SECONDS)
        elif error.code == "limite_api":
            delay = min(error.retry_after or DEFAULT_RETRY, MAX_RETRY)
            self._retry_until = max(self._retry_until, self.clock() + delay)

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Une place parmi les appels simultanés du compte."""
        async with self._limit:
            yield

    async def paced(self) -> None:
        now = self.clock()
        start = max(now, self._next_start)
        self._next_start = start + INTERVAL
        if start > now:
            await asyncio.sleep(start - now)

    def known_identity(self) -> str:
        """Sans appel : l'empreinte du compte si elle a déjà été lue."""
        return self._identity

    async def identity(self) -> str:
        """Empreinte du compte de cette clé, sinon "" s'il ne peut pas être lu."""
        if self._identity or not self.configured or self.clock() < self._identity_after:
            return self._identity
        if self.blocked("inspection") or self.retry_in():
            return ""
        self._identity_after = self.clock() + IDENTITY_RETRY
        try:
            async with self.slot():
                await self.paced()
                user = (await self.client.user()).get("user")
        except AllDebridError as exc:
            self.failed(exc, "inspection")
        else:
            if isinstance(user, dict):
                self._identity = account_identity(user.get("username"))
        return self._identity

    async def close(self) -> None:
        await self.client.close()
