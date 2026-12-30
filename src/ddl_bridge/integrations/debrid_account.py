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
        self._blocked: tuple[str, float] | None = None

    def blocked(self) -> str:
        """Le refus du compte en cours, sinon ""."""
        if self._blocked and self._blocked[1] > self.clock():
            return self._blocked[0]
        return ""

    def retry_in(self) -> float:
        """Secondes à attendre après une limite d'appels, sinon 0."""
        return max(0.0, self._retry_until - self.clock())

    def check(self) -> None:
        """Ne rien demander tant que le compte ou la limite l'interdisent."""
        if code := self.blocked():
            raise AllDebridError(code)
        if delay := self.retry_in():
            raise AllDebridError("limite_api", delay)

    def accepted(self) -> None:
        self._blocked = None

    def failed(self, error: AllDebridError) -> None:
        """Retient ce qui vise le compte, pas le fichier."""
        if error.code in ACCOUNT_ERRORS:
            if not self._blocked or self._blocked[0] != error.code:
                log.warning("compte AllDebrid refusé : %s", error.code)
            self._blocked = (error.code, self.clock() + ACCOUNT_SECONDS)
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

    async def close(self) -> None:
        await self.client.close()
