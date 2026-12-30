"""Les demandes identiques et simultanées partagent un seul travail."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Hashable
from contextvars import Context
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

# Temps laissé à un travail interrompu pour rendre la main.
CANCEL_GRACE = 1.0


@dataclass
class _Flight:
    task: asyncio.Task
    waiters: int = 0


class Flights[T]:
    """Un travail par clé tant qu'il dure. La clé doit dire tout ce qui change la
    réponse (compte, configuration, usage). Un demandeur qui renonce ne pénalise
    pas les autres ; le travail n'est interrompu que lorsque plus personne ne
    l'attend. Rien n'est mémorisé après la fin.
    """

    def __init__(self) -> None:
        self._flights: dict[Hashable, _Flight] = {}
        self._lingering: set[asyncio.Task] = set()

    def __len__(self) -> int:
        return len(self._flights)

    async def run(
        self,
        key: Hashable,
        call: Callable[[], Coroutine[Any, Any, T]],
        *,
        context: Context | None = None,
    ) -> tuple[T, bool]:
        """(résultat, obtenu par le travail d'un autre). Sans ``context``, le
        travail hérite de celui du premier demandeur."""
        flight = self._flights.get(key)
        joined = flight is not None and not flight.task.done()
        if flight is None or flight.task.done():
            flight = self._flights[key] = _Flight(asyncio.create_task(call(), context=context))
        flight.waiters += 1
        try:
            return await asyncio.shield(flight.task), joined
        finally:
            flight.waiters -= 1
            if not flight.waiters or flight.task.done():
                if self._flights.get(key) is flight:
                    del self._flights[key]
                if not flight.waiters and not flight.task.done():
                    await self.drop(flight.task)

    async def drop(self, task: asyncio.Task, grace: float | None = None) -> None:
        """Interrompre un travail sans attendre indéfiniment qu'il rende la main."""
        task.cancel()
        self._lingering.add(task)
        task.add_done_callback(self._forget)
        await asyncio.wait([task], timeout=CANCEL_GRACE if grace is None else grace)

    def _forget(self, task: asyncio.Task) -> None:
        self._lingering.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            log.warning("travail interrompu : %s", type(error).__name__)

    def clear(self) -> None:
        """Les attentes en cours finissent sur l'ancien travail."""
        self._flights.clear()

    async def close(self) -> None:
        tasks = [flight.task for flight in self._flights.values()]
        self._flights.clear()
        for task in (*tasks, *self._lingering):
            task.cancel()
        if tasks or self._lingering:
            await asyncio.wait([*tasks, *self._lingering], timeout=CANCEL_GRACE)
