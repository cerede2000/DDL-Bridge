"""Le compte d'un débrideur, tel que le noyau l'utilise.

Une clé a ses limites : concurrence, cadence, ``Retry-After`` et refus du compte.
La préqualification (Download et Stream) et la remise d'une adresse de lecture
(Stream) passent toutes par ``DebridAccount.call`` ; avec la même clé, elles
partagent le même objet, donc les mêmes limites. L'état du compte est relu après
les attentes, juste avant l'émission : une demande en file ne part pas si le
compte a été suspendu entre-temps.

``generation`` change avec la clé : un constat ou une référence obtenus avec une
clé ne valent pas avec une autre.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from contextvars import Context
from typing import Any

from ddl_bridge.integrations.alldebrid import ACCOUNT_ERRORS, AllDebridClient, AllDebridError

log = logging.getLogger("ddl_bridge.debrid")

# 4 appels de front et environ 8 par seconde (limite officielle : 12 par seconde
# et 600 par minute).
CONCURRENCY = 4
INTERVAL = 0.12
ACCOUNT_SECONDS = 600.0  # compte refusé : plus rien avant ce délai
DEFAULT_RETRY = 30.0
IDENTITY_SECONDS = 900.0  # au-delà, le nom de compte lu n'est plus une preuve
IDENTITY_RETRY = 60.0
IDENTITY_MARGIN = 300.0  # relue avant l'échéance, pour tenir le temps d'une remise
# Refus qui valent pour la clé entière. Les autres (compte non premium, serveur
# refusé) ne visent que l'usage qui les a reçus.
KEY_ERRORS = frozenset({"cle_absente", "cle_invalide", "cle_bloquee", "compte_suspendu"})


class Suspended(AllDebridError):
    """Refus local : rien n'a été envoyé, rien de nouveau n'est à retenir."""


def account_identity(username: object) -> str:
    """Empreinte d'un nom de compte, pour comparer sans le conserver."""
    if not isinstance(username, str) or not username.strip():
        return ""
    return hashlib.sha256(username.strip().lower().encode()).hexdigest()[:16]


class Pacer:
    """Une cadence d'émission, commune aux comptes d'un même service."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._next_start = 0.0

    async def wait(self) -> None:
        now = self.clock()
        start = max(now, self._next_start)
        self._next_start = start + INTERVAL
        if start > now:
            await asyncio.sleep(start - now)


class DebridAccount:
    def __init__(
        self,
        client: AllDebridClient,
        *,
        key: str,
        clock: Callable[[], float] = time.monotonic,
        pacer: Pacer | None = None,
    ) -> None:
        self.client = client
        self.configured = bool(key)
        self.generation = hashlib.sha256(key.encode()).hexdigest()[:12] if key else "sans-cle"
        self.clock = clock
        self.pacer = pacer or Pacer()
        self._limit = asyncio.Semaphore(CONCURRENCY)
        self._retry_until = 0.0
        # "" : toute la clé → (code, fin, numéro d'ordre du refus)
        self._blocked: dict[str, tuple[str, float, int]] = {}
        self._sequence = 0  # refus enregistrés
        self._identity = ""
        self._identity_until = 0.0
        self._identity_after = 0.0
        self._identity_flight: asyncio.Task[str] | None = None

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

    def refusal(self, usage: str) -> Suspended | None:
        if code := self.blocked(usage):
            return Suspended(code)
        if delay := self.retry_in():
            return Suspended("limite_api", delay)
        return None

    def accepted(self, usage: str, since: int) -> None:
        """Une réponse favorable n'efface que les refus antérieurs à son envoi."""
        for scope in ("", usage):
            found = self._blocked.get(scope)
            if found and found[2] <= since:
                del self._blocked[scope]

    def failed(self, error: AllDebridError, usage: str) -> None:
        """Retient ce qui vise le compte, pas le fichier."""
        if isinstance(error, Suspended):
            return
        if error.code in ACCOUNT_ERRORS:
            scope = "" if error.code in KEY_ERRORS else usage
            if self._blocked.get(scope, ("",))[0] != error.code:
                log.warning("compte AllDebrid refusé : %s", error.code)
            self._sequence += 1
            until = self.clock() + ACCOUNT_SECONDS
            self._blocked[scope] = (error.code, until, self._sequence)
            if error.code in KEY_ERRORS:
                self._identity, self._identity_until = "", 0.0
        elif error.code == "limite_api":
            # Jamais raccourci : reprendre plus tôt que demandé aggrave le refus.
            delay = error.retry_after or DEFAULT_RETRY
            self._retry_until = max(self._retry_until, self.clock() + delay)

    async def call(self, usage: str, operation: Callable[..., Awaitable[Any]], *args: Any) -> Any:
        """Le seul chemin vers l'API : place, cadence, puis état du compte relu
        juste avant l'émission."""
        if refusal := self.refusal(usage):
            raise refusal
        async with self._limit:
            await self.pacer.wait()
            if refusal := self.refusal(usage):
                raise refusal
            since = self._sequence
            try:
                result = await operation(*args)
            except AllDebridError as exc:
                self.failed(exc, usage)
                raise
            self.accepted(usage, since)
            return result

    def known_identity(self) -> str:
        """Sans appel : l'empreinte du compte si elle a été lue récemment."""
        return self._identity if self.clock() < self._identity_until else ""

    def identity_expired(self) -> bool:
        """Elle a été lue, mais trop tôt pour prouver encore quelque chose."""
        return bool(self._identity) and not self.known_identity()

    async def identity(self, wait: float = 5.0) -> str:
        """Empreinte du compte de cette clé, sinon "" s'il ne peut pas être lu.
        Des demandes simultanées partagent la même lecture, attendue ``wait``
        secondes au plus ; elle continue et servira la suivante. Une empreinte
        proche de son échéance est relue : elle doit tenir le temps d'une remise."""
        found = self.known_identity()
        if found and self.clock() < self._identity_until - IDENTITY_MARGIN:
            return found
        if not self.configured or self.refusal("inspection"):
            return found
        task = self._identity_flight
        if task is None or task.done():
            if self.clock() < self._identity_after:
                return found
            self._identity_after = self.clock() + IDENTITY_RETRY
            task = self._identity_flight = asyncio.create_task(
                self._read_identity(), context=Context()
            )
        done, _ = await asyncio.wait({task}, timeout=wait)
        return task.result() if done else self.known_identity()

    async def _read_identity(self) -> str:
        try:
            data = await self.call("inspection", self.client.user)
        except AllDebridError:
            return ""
        user = data.get("user")
        found = account_identity(user.get("username")) if isinstance(user, dict) else ""
        if found:
            self._identity, self._identity_until = found, self.clock() + IDENTITY_SECONDS
        return self.known_identity()

    async def close(self) -> None:
        if self._identity_flight is not None:
            self._identity_flight.cancel()
            await asyncio.gather(self._identity_flight, return_exceptions=True)
        await self.client.close()
