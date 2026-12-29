"""Vérifier les versions d'une demande : une file par source, en parallèle.

Chaque source a sa file, dans l'ordre du classement, et au plus deux
vérifications à la fois. Une source bloquée n'occupe que ses propres places :
le délai de la demande est le même pour tous, personne ne le consomme à la
place d'un autre. Voir D48 (``docs/DECISIONS.md``) pour les garanties.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from math import ceil

from ddl_bridge.net.http import queued_time
from ddl_bridge.resolve.pipeline import Qualification, Resolver, searching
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
    ) -> None:
        self.resolver = resolver
        self.groups = list(groups)
        self.states = states
        self.budget = budget
        self.gate = gate
        self.cap = cap
        self.first_success = first_success
        self.members = [[Member(i, m) for m in g.members] for i, g in enumerate(self.groups)]
        self.loads: dict[str, Load] = {}
        self.charged: set[int] = set()  # groupes qui ont coûté une vérification
        self.capped = False
        self.duration = 0.0
        self._usable: set[int] = set()
        self._running: dict[Member, asyncio.Timeout] = {}
        self._superfluous: set[Member] = set()
        self._unstarted: set[str] = set()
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
        with searching():
            await self._known()
            lanes: dict[str, deque[Member]] = {}
            for members in self.members:
                for member in members:
                    if not member.settled:
                        lanes.setdefault(member.stored.release.provider, deque()).append(member)
            self._unstarted = set(lanes)
            if len(lanes) > SLOTS:  # plus de sources que de places : chacune son tour
                self._slice = max(self._end - loop.time(), 0.0) / ceil(len(lanes) / SLOTS)
            slots = asyncio.Semaphore(SLOTS)
            workers = max(1, min(WORKERS, self.resolver.limiter.concurrency))
            async with asyncio.TaskGroup() as group:
                # Une première place par source avant toute seconde.
                for _ in range(workers):
                    for name, lane in lanes.items():
                        group.create_task(self._qualify_lane(name, lane, slots))
        self._blame()
        self._merged = [self._merge(members) for members in self.members]
        self.duration = time.monotonic() - started
        return self

    async def _known(self) -> None:
        """D'abord ce qui est déjà connu : ni appel ni attente."""
        for members in self.members:
            for member in members:
                if not self.resolver.known(member.stored.id):
                    continue
                if not self._useful(member.group):
                    continue
                result = Qualification()
                await self.resolver.verify(member.stored, self.states, result, offline=True)
                if result.unknown or result.work:
                    continue
                self._load(member.stored.release.provider).cached += 1
                self._settle(member, result)

    async def _qualify_lane(self, name: str, lane: deque[Member], slots: asyncio.Semaphore) -> None:
        load = self._load(name)
        loop = asyncio.get_running_loop()
        while lane:
            if self.resolver.paused(name):
                while lane:
                    lane.popleft().reason = PAUSE
                return
            member = lane.popleft()
            if not self._useful(member.group):
                member.reason = UNNEEDED
                continue
            async with slots:
                self._unstarted.discard(name)
                if loop.time() >= self._end:
                    member.reason = TIMEOUT
                    load.short += 1
                    continue
                if not self._useful(member.group):
                    member.reason = UNNEEDED
                    continue
                if self.resolver.paused(name):
                    member.reason = PAUSE
                    continue
                if not self._charge(name, member.group):
                    member.reason = CAP
                    self.capped = True
                    continue
                await self._attempt(load, member)

    def _charge(self, name: str, index: int) -> bool:
        if self.cap is None or index in self.charged:
            self.charged.add(index)
            return True
        # Une vérification reste réservée à chaque source qui n'a pas commencé.
        if len(self.charged) + len(self._unstarted - {name}) >= self.cap:
            return False
        self.charged.add(index)
        return True

    async def _attempt(self, load: Load, member: Member) -> None:
        loop = asyncio.get_running_loop()
        result = Qualification()
        began = time.monotonic()
        deadline = self._end
        if self._slice is not None:
            deadline = min(deadline, loop.time() + self._slice)
        queued = [0.0]
        token = queued_time.set(queued)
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
            load.seconds += elapsed
            load.queued += queued[0]
        if not result.work and not any(
            m.result and m.result.work for m in self.members[member.group]
        ):
            self.charged.discard(member.group)
        if cut:
            member.result = result  # les conditionnements déjà complets restent acquis
            if result.packages:
                self._usable.add(member.group)
            if member in self._superfluous:
                member.reason = UNNEEDED
                load.cancelled += 1
                return
            member.reason = TIMEOUT
            load.cut += 1
            if elapsed - queued[0] >= self.budget / 2:
                load.slow_since = began
            else:
                load.short += 1
            return
        if result.work and not result.failed:
            load.answered = True
        self._settle(member, result)

    def _settle(self, member: Member, result: Qualification) -> None:
        member.result = result
        # Un échec n'est pas une liste vide : la version reste sans verdict.
        member.settled = not result.failed
        if result.failed:
            member.reason = FAILURE
        if not result.packages:
            return
        self._usable.add(member.group)
        now = asyncio.get_running_loop().time()
        for other, scope in self._running.items():
            if other is not member and other not in self._superfluous:
                if not self._useful(other.group):
                    self._superfluous.add(other)
                    scope.reschedule(now)

    def _useful(self, index: int) -> bool:
        if self.first_success and index in self._usable:
            return False
        if self.gate is None:
            return True
        above = [(self.groups[i], self._merge(self.members[i])) for i in self._above(index)]
        return self.gate(above, self.groups[index])

    def _above(self, index: int) -> list[int]:
        return sorted(i for i in self._usable if i < index)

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
            not m.settled and m.reason in (TIMEOUT, PAUSE, FAILURE, CAP)
            for members in self.members
            for m in members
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
) -> Walk:
    return await Walk(
        resolver,
        groups,
        states,
        budget=budget,
        gate=gate,
        cap=cap,
        first_success=first_success,
    ).run()
