"""Vérifier les versions d'une demande : une file par source, en parallèle.

Chaque source a sa file, dans l'ordre du classement, une place qui n'est qu'à
elle et, s'il en reste, une seconde. Une source bloquée n'occupe que ses
propres places : le délai de la demande est le même pour tous, personne ne le
consomme à la place d'un autre. Au-delà de ``SLOTS`` sources, les places
tournent. Voir D48 (``docs/DECISIONS.md``) pour les garanties.
"""

from __future__ import annotations

import asyncio
import time
from bisect import bisect_left, insort
from collections import Counter, deque
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from math import ceil

from ddl_bridge.net.http import QueueClock, queued_time
from ddl_bridge.resolve.pipeline import (
    Accept,
    Package,
    Qualification,
    Resolver,
    restrict,
    searching,
)
from ddl_bridge.sdk import ResolutionState as State
from ddl_bridge.search.engine import Group, Stored

WORKERS = 2  # vérifications simultanées d'une même source, au plus
SLOTS = 16  # vérifications simultanées d'une demande, toutes sources
MARGIN = 0.25  # secondes gardées pour répondre avec ce qui est acquis

# Peut-il rester une place à ``group``, vu les versions utilisables classées devant ?
Gate = Callable[[list[tuple[Group, Qualification]], Group], bool]

# Pourquoi une version n'a pas de verdict.
TIMEOUT = "delai"  # délai de la demande atteint
PAUSE = "pause"  # source en pause
FAILURE = "echec"  # la source n'a pas répondu correctement
CAP = "limite"  # nombre maximal de versions vérifiées
UNNEEDED = "inutile"  # plus de place pour elle


@dataclass(eq=False)
class Member:
    group: int
    stored: Stored
    result: Qualification | None = None
    settled: bool = False  # un verdict est acquis
    reason: str = ""


@dataclass
class Load:
    """Ce qu'une source a fait pendant la demande (diagnostic, sans lien)."""

    groups: int = 0
    cached: int = 0  # verdicts déjà connus
    verified: int = 0  # vérifications lancées
    usable: int = 0
    open: int = 0  # versions restées sans verdict
    seconds: float = 0.0
    queued: float = 0.0  # attente du quota réseau par domaine
    cut: int = 0  # interrompues à la fin du délai
    cancelled: int = 0  # interrompues car devenues inutiles
    short: int = 0  # non lancées, ou coupées avant d'avoir eu un vrai délai
    answered: bool = False
    slow_since: float | None = None  # début d'une vérification restée sans réponse


class Walk:
    """Le résultat d'une vérification : un verdict, ou son absence, par groupe."""

    def __init__(
        self,
        resolver: Resolver,
        groups: Sequence[Group],
        states: frozenset[State],
        *,
        budget: float,
        gate: Gate | None = None,
        cap: int | None = None,
        first_success: bool = False,
        accept: Accept | None = None,
        select: Callable[[Package], str] | None = None,
    ) -> None:
        self.resolver = resolver
        self.accept = accept
        self.select = select
        self.groups = list(groups)
        self.states = states
        self.budget = budget
        self.gate = gate
        self.cap = cap
        self.first_success = first_success
        self.members = [[Member(i, m) for m in g.members] for i, g in enumerate(self.groups)]
        self.loads: dict[str, Load] = {}
        self.charged: dict[str, set[int]] = {}  # par source : groupes qui lui ont coûté
        self.capped = False
        self.duration = 0.0
        self._usable: list[int] = []  # groupes utilisables, dans l'ordre du classement
        self._seen: dict[int, Qualification] = {}  # fusion par groupe, tant que rien ne change
        self._running: dict[Member, asyncio.Timeout] = {}
        self._superfluous: set[Member] = set()
        self._merged: list[Qualification] = []
        self._end = 0.0
        self._slice: float | None = None

    # -- déroulement ------------------------------------------------------

    async def run(self) -> Walk:
        started = time.monotonic()
        loop = asyncio.get_running_loop()
        self._end = loop.time() + self.budget - min(MARGIN, 0.05 * self.budget)
        for members in self.members:
            for name in {m.stored.release.provider for m in members}:
                self._load(name).groups += 1
        with searching(), self.resolver.inspection_budget():
            try:  # un titre à demander peut appeler le réseau : même délai
                async with asyncio.timeout_at(self._end):
                    await self._known()
            except TimeoutError:
                pass
            lanes: dict[str, deque[Member]] = {}
            for members in self.members:
                for member in members:
                    if not member.settled:
                        lanes.setdefault(member.stored.release.provider, deque()).append(member)
            crowded = len(lanes) > SLOTS
            if crowded:  # plus de sources que de places : des tours à tour de rôle
                self._slice = max(self._end - loop.time(), 0.0) / ceil(len(lanes) / SLOTS)
            # Sinon chaque source a sa place, et le reste sert aux secondes.
            slots = asyncio.Semaphore(SLOTS if crowded else SLOTS - len(lanes))
            workers = 1 if crowded else max(1, min(WORKERS, self.resolver.limiter.concurrency))
            async with asyncio.TaskGroup() as group:
                for name, lane in lanes.items():
                    for extra in range(min(workers, len(lane))):
                        group.create_task(self._qualify_lane(name, lane, slots, owner=not extra))
        self._blame()
        self._merged = [self._merge(members) for members in self.members]
        self.duration = time.monotonic() - started
        return self

    def _restrict(self, result: Qualification) -> None:
        if self.accept is not None or self.select is not None:
            restrict(result, self.accept, self.select)

    async def _known(self) -> None:
        """D'abord ce qui est déjà connu : ni appel ni attente."""
        for members in self.members:
            for member in members:
                if not self.resolver.known(member.stored):
                    continue
                if not self._useful(member.group):
                    continue
                result = Qualification()
                await self.resolver.verify(member.stored, self.states, result, offline=True)
                self._restrict(result)
                if result.unknown or result.work:
                    continue
                self._load(member.stored.release.provider).cached += 1
                self._settle(member, result)
            await asyncio.sleep(0)  # beaucoup de verdicts connus : rendre la main

    async def _qualify_lane(
        self, name: str, lane: deque[Member], slots: asyncio.Semaphore, *, owner: bool
    ) -> None:
        """``owner`` : la place propre de la source, qu'elle ne partage pas."""
        loop = asyncio.get_running_loop()
        turn = self._slice  # durée d'un tour ; ``None`` : les places suffisent
        shared = turn is not None or not owner
        try:
            while lane and not self._drained(name, lane):
                async with slots if shared else nullcontext():
                    began = loop.time()
                    while lane and not self._drained(name, lane):
                        await self._next(name, lane)
                        if not shared:
                            continue
                        # Rendre la place : à chaque version, ou en fin de tour.
                        if turn is None or (loop.time() - began >= turn and slots.locked()):
                            break
        finally:
            if owner and turn is None:
                slots.release()  # source terminée : sa place sert aux autres

    def _drained(self, name: str, lane: deque[Member]) -> bool:
        if not self.resolver.paused(name):
            return False
        while lane:
            lane.popleft().reason = PAUSE
        return True

    async def _next(self, name: str, lane: deque[Member]) -> None:
        load = self._load(name)
        member = lane.popleft()
        if asyncio.get_running_loop().time() >= self._end:
            member.reason = TIMEOUT
            load.short += 1
        elif not self._useful(member.group):
            member.reason = UNNEEDED
        elif not self._charge(name, member.group):
            member.reason = CAP
            self.capped = True
        else:
            await self._attempt(name, load, member)

    def _charge(self, name: str, index: int) -> bool:
        """Le plafond vaut par source : aucune ne consomme celui d'une autre, et
        la rapidité de l'une ne décide pas des versions examinées chez l'autre."""
        charged = self.charged.setdefault(name, set())
        if self.cap is not None and index not in charged and len(charged) >= self.cap:
            return False
        charged.add(index)
        return True

    async def _attempt(self, name: str, load: Load, member: Member) -> None:
        loop = asyncio.get_running_loop()
        result = Qualification()
        began = time.monotonic()
        deadline = self._end
        if self._slice is not None:
            deadline = min(deadline, loop.time() + self._slice)
        clock = QueueClock()
        token = queued_time.set(clock)
        load.verified += 1
        cut = False
        try:
            async with asyncio.timeout_at(deadline) as scope:
                self._running[member] = scope
                try:
                    await self.resolver.verify(member.stored, self.states, result)
                finally:
                    del self._running[member]
        except TimeoutError:
            # ``verify`` ne laisse échapper aucune erreur d'une source : c'est le
            # délai, qui ne doit jamais emporter les autres files.
            cut = True
        finally:
            queued_time.reset(token)
            elapsed = time.monotonic() - began
            queued = clock.seconds()
            load.seconds += elapsed
            load.queued += queued
        self._restrict(result)
        if not result.work and not any(
            m.result and m.result.work
            for m in self.members[member.group]
            if m.stored.release.provider == name
        ):
            self.charged[name].discard(member.group)
        if cut:
            self._record(member, result)  # les conditionnements déjà complets restent
            if member in self._superfluous:
                member.reason = UNNEEDED
                load.cancelled += 1
                return
            member.reason = TIMEOUT
            load.cut += 1
            if elapsed - queued >= self.budget / 2:
                load.slow_since = began
            else:
                load.short += 1
            return
        if result.work and not result.failed:
            load.answered = True
        self._settle(member, result)

    def _record(self, member: Member, result: Qualification) -> None:
        member.result = result
        self._seen.pop(member.group, None)
        if result.packages and not self._is_usable(member.group):
            insort(self._usable, member.group)

    def _is_usable(self, index: int) -> bool:
        place = bisect_left(self._usable, index)
        return place < len(self._usable) and self._usable[place] == index

    def _settle(self, member: Member, result: Qualification) -> None:
        self._record(member, result)
        # Un échec n'est pas une liste vide : la version reste sans verdict.
        member.settled = not result.failed
        if result.failed:
            member.reason = FAILURE
        if not result.packages:
            return
        now = asyncio.get_running_loop().time()
        for other, scope in self._running.items():
            if other is not member and other not in self._superfluous:
                # Déjà au bout de son délai, elle ne se reprogramme plus.
                if not scope.expired() and not self._useful(other.group):
                    self._superfluous.add(other)
                    scope.reschedule(now)

    def _useful(self, index: int) -> bool:
        if self.first_success and self._is_usable(index):
            return False
        if self.gate is None:
            return True
        above = []
        for i in self._usable[: bisect_left(self._usable, index)]:
            if (merged := self._seen.get(i)) is None:
                merged = self._seen[i] = self._merge(self.members[i])
            above.append((self.groups[i], merged))
        return self.gate(above, self.groups[index])

    def _blame(self) -> None:
        """Une source qui a répondu repart de zéro ; une source restée muette
        pendant au moins la moitié du délai compte un dépassement par demande."""
        for name, load in self.loads.items():
            if load.answered:
                self.resolver.answered(name)
            elif load.slow_since is not None:
                self.resolver.stalled(name, since=load.slow_since)

    # -- lecture ----------------------------------------------------------

    def _load(self, name: str) -> Load:
        return self.loads.setdefault(name, Load())

    @staticmethod
    def _merge(members: list[Member]) -> Qualification:
        """Les versions d'un groupe, dans leur ordre et non celui des réponses."""
        merged = Qualification()
        for member in members:
            if member.result is None:
                continue
            merged.packages += member.result.packages
            merged.excluded.update(member.result.excluded)
            merged.work |= member.result.work
            merged.transient |= member.result.transient
            merged.interactions.update(member.result.interactions)
            for provider, counts in member.result.verdicts.items():
                merged.verdicts.setdefault(provider, Counter()).update(counts)
        return merged

    def result(self, index: int) -> Qualification:
        result = self._merged[index]
        for member in self.members[index]:
            if not member.settled and member.reason in (TIMEOUT, PAUSE):
                result.excluded["source_lente"] += 1
        # Retirée pendant la vérification : plus rien d'elle n'est utilisable.
        result.packages = [p for p in result.packages if not self.resolver.retired(p.member)]
        return result

    def outcome(self, index: int, result: Qualification) -> str:
        if result.packages:
            return "usable"
        return "dead" if all(m.settled for m in self.members[index]) else "open"

    def unverified(self) -> bool:
        """Des versions restent sans verdict alors qu'elles pouvaient compter."""
        return any(
            not m.settled and m.reason != UNNEEDED for members in self.members for m in members
        )

    @property
    def timed_out(self) -> bool:
        """Le délai a manqué : des versions n'ont pas eu leur chance, ou il est
        tombé avant le moindre verdict. Une source seule restée muette pendant que
        d'autres répondaient est signalée par ``left_behind``."""
        if any(load.short for load in self.loads.values()):
            return True
        return any(load.cut for load in self.loads.values()) and not any(
            m.settled for members in self.members for m in members
        )

    def left_behind(self) -> list[str]:
        """Sources hors délai ou en pause pour cette demande."""
        return sorted(
            {
                m.stored.release.provider
                for members in self.members
                for m in members
                if not m.settled and m.reason in (TIMEOUT, PAUSE)
            }
        )

    def report(self) -> dict:
        """Par source, sans nom de fichier, adresse ni secret."""
        for name, load in self.loads.items():
            load.open = sum(
                not m.settled
                for members in self.members
                for m in members
                if m.stored.release.provider == name
            )
            load.usable = sum(
                bool(m.result and m.result.packages)
                for members in self.members
                for m in members
                if m.stored.release.provider == name
            )
        causes: dict[str, Counter[str]] = {}
        for members in self.members:
            for member in members:
                if member.reason and not member.settled:
                    name = member.stored.release.provider
                    causes.setdefault(name, Counter())[member.reason] += 1
        return {
            "budget_seconds": self.budget,
            "elapsed_seconds": round(self.duration, 3),
            "budget_exhausted": self.timed_out,
            "limit_reached": self.capped,
            "providers": {
                name: {
                    "groups": load.groups,
                    "cached": load.cached,
                    "verified": load.verified,
                    "usable": load.usable,
                    "open": load.open,
                    "seconds": round(load.seconds, 3),
                    "queued_seconds": round(load.queued, 3),
                    "cut": load.cut,
                    "cancelled": load.cancelled,
                    "circuit": self.resolver.circuit(name),
                    "open_reasons": dict(causes.get(name, {})),
                }
                for name, load in self.loads.items()
            },
        }


async def walk(
    resolver: Resolver,
    groups: Sequence[Group],
    states: frozenset[State],
    *,
    budget: float,
    gate: Gate | None = None,
    cap: int | None = None,
    first_success: bool = False,
    accept: Accept | None = None,
    select: Callable[[Package], str] | None = None,
) -> Walk:
    return await Walk(
        resolver,
        groups,
        states,
        budget=budget,
        gate=gate,
        cap=cap,
        first_success=first_success,
        accept=accept,
        select=select,
    ).run()
