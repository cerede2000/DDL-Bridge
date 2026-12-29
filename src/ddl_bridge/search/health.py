"""Santé des fournisseurs : classement des échecs et coupe-circuit.

Principe inspiré de ``core/source_health.py`` de Ranger (MIT) : après des échecs
répétés, une source est laissée tranquille un moment. Réécrit ici avec trois
états (``closed``, ``open``, ``half_open``), une seule sonde de reprise à la fois,
``Retry-After`` et une distinction par nature d'échec.

Un résultat vide légitime n'est pas un échec.
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from ddl_bridge.net.http import Exchange, FetchError, RateLimited
from ddl_bridge.net.safety import BlockedDestination

CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"
# Recommencer avec les mêmes identifiants ne changerait rien et peut faire
# bloquer le compte : un seul constat suffit à suspendre.
IMMEDIATE = frozenset({"auth", "forbidden", "verification_required", "session_expired"})
_ERROR_STATUSES = frozenset({401, 403, 422, 429})
MIN_RATE_LIMIT_PAUSE = 5.0


def kind_of_status(status: int) -> str:
    if status == 401:
        return "auth"
    if status == 403:
        return "forbidden"
    if status == 422:
        return "validation_failed"
    if status == 429:
        return "rate_limited"
    if status >= 500:
        return "server"
    return ""


def failed_only(exchanges: Sequence[Exchange]) -> str:
    """Nature de l'échec quand aucun échange HTTP n'a abouti : la source qui
    rend alors une liste vide n'a pas répondu « aucun résultat ».
    """
    if not exchanges:
        return ""
    if any(e.status not in _ERROR_STATUSES and e.status < 500 for e in exchanges):
        return ""
    return kind_of_status(exchanges[-1].status)


def classify(exc: BaseException | None, exchanges: Sequence[Exchange]) -> tuple[str, float | None]:
    """(nature, Retry-After) d'une recherche qui n'a pas abouti."""
    retry_after = next(
        (e.retry_after for e in reversed(exchanges) if e.retry_after is not None), None
    )
    if isinstance(exc, RateLimited):
        return "rate_limited", exc.retry_after
    if isinstance(exc, TimeoutError):
        return "timeout", retry_after
    # Une connexion qui échoue n'est pas un refus, quel qu'ait été l'échange
    # précédent (session expirée puis reconnexion impossible).
    if isinstance(exc, BlockedDestination):
        return "blocked", retry_after
    if isinstance(exc, FetchError | OSError):
        return "network", retry_after
    last = kind_of_status(exchanges[-1].status) if exchanges else ""
    return last or "provider", retry_after


# Numéros jamais réutilisés : un billet d'avant une réinitialisation ne peut pas
# redevenir valable sur le circuit qui la suit.
_GENERATIONS = itertools.count(1)


@dataclass(frozen=True)
class Ticket:
    """Autorisation d'un appel : son verdict ne compte que si l'état du circuit
    n'a pas changé depuis."""

    generation: int
    probe: bool = False


@dataclass
class Circuit:
    state: str = CLOSED
    failures: int = 0
    retry_at: float = 0.0
    backoff: float = 0.0  # suspension exponentielle, hors Retry-After
    probing: bool = False
    generation: int = field(default_factory=_GENERATIONS.__next__)
    born: int = 0  # génération à la création : repère des réinitialisations
    last_kind: str = ""
    trips: int = 0

    def __post_init__(self) -> None:
        self.born = self.generation

    def renew(self) -> None:
        self.generation = next(_GENERATIONS)


class CircuitBreaker:
    def __init__(
        self,
        *,
        threshold: int = 2,
        cooldown: float = 300.0,
        max_cooldown: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = max(1, threshold)
        self.cooldown = cooldown
        self.max_cooldown = max(cooldown, max_cooldown)
        self.clock = clock
        self._circuits: dict[str, Circuit] = {}

    @property
    def enabled(self) -> bool:
        return self.cooldown > 0

    def _circuit(self, name: str) -> Circuit:
        return self._circuits.setdefault(name, Circuit())

    def acquire(self, name: str) -> Ticket | None:
        """Peut-on interroger la source ? None : non. Après la suspension, un
        seul appel sert de sonde ; les autres attendent son verdict.

        Tout billet rendu doit être suivi de ``success``, ``failure`` ou
        ``release``.
        """
        circuit = self._circuit(name)
        if circuit.state == CLOSED:
            return Ticket(circuit.generation)
        if circuit.state == OPEN and self.clock() >= circuit.retry_at:
            circuit.state, circuit.probing = HALF_OPEN, True
            circuit.renew()
            return Ticket(circuit.generation, probe=True)
        if circuit.state == HALF_OPEN and not circuit.probing:
            circuit.probing = True
            return Ticket(circuit.generation, probe=True)
        return None

    def _current(self, name: str, ticket: Ticket | None) -> Circuit | None:
        """Le circuit, sauf si le billet date d'avant son dernier changement."""
        circuit = self._circuit(name)
        if ticket is not None and ticket.generation != circuit.generation:
            return None
        return circuit

    def release(self, name: str, ticket: Ticket | None = None) -> None:
        """Appel terminé sans verdict : la sonde reste à faire."""
        circuit = self._current(name, ticket)
        if circuit is not None and (ticket is None or ticket.probe):
            circuit.probing = False

    def success(self, name: str, ticket: Ticket | None = None) -> None:
        circuit = self._current(name, ticket)
        if circuit is None:
            return
        if circuit.state != CLOSED:
            circuit.renew()
        circuit.state, circuit.failures, circuit.probing = CLOSED, 0, False
        circuit.backoff = circuit.retry_at = 0.0

    def failure(
        self,
        name: str,
        kind: str,
        retry_after: float | None = None,
        ticket: Ticket | None = None,
    ) -> None:
        circuit = self._current(name, ticket)
        if circuit is None:
            return
        probe = circuit.state == HALF_OPEN
        circuit.probing = False
        circuit.failures += 1
        circuit.last_kind = kind
        if not self.enabled:
            return
        if kind == "rate_limited":
            # La source dit combien attendre : ce n'est pas un recul exponentiel.
            wanted = self.cooldown if retry_after is None else retry_after
            self._open(circuit, max(MIN_RATE_LIMIT_PAUSE, min(wanted, self.max_cooldown)))
        elif probe or kind in IMMEDIATE or circuit.failures >= self.threshold:
            # Une sonde qui échoue double la suspension, jusqu'au plafond.
            doubled = circuit.backoff * 2 if probe and circuit.backoff else self.cooldown
            circuit.backoff = min(doubled, self.max_cooldown)
            self._open(circuit, min(max(circuit.backoff, retry_after or 0), self.max_cooldown))

    def _open(self, circuit: Circuit, seconds: float) -> None:
        circuit.state = OPEN
        circuit.renew()
        circuit.retry_at = max(circuit.retry_at, self.clock() + seconds)
        circuit.trips += 1

    def outdated(self, name: str, ticket: Ticket) -> bool:
        """Vrai si le circuit a été réinitialisé depuis ce billet."""
        circuit = self._circuits.get(name)
        return circuit is None or ticket.generation < circuit.born

    def reset(self, name: str, *, keep_rate_limit: bool = False) -> None:
        """Repartir de zéro, pour la recherche comme pour le flux des nouveautés.
        Les verdicts des appels en cours sont ignorés.

        ``keep_rate_limit`` (réinitialisation automatique) : l'attente demandée
        par la source (``Retry-After``) reste respectée.
        """
        for circuit_name in (name, feed(name)):
            old = self._circuits.pop(circuit_name, None)
            if old is None or not keep_rate_limit or old.last_kind != "rate_limited":
                continue
            if old.state == OPEN and self.clock() < old.retry_at:
                self._circuits[circuit_name] = Circuit(
                    state=OPEN, retry_at=old.retry_at, last_kind=old.last_kind, trips=old.trips
                )

    def state(self, name: str) -> dict:
        circuit = self._circuits.get(name) or Circuit()
        remaining = max(0.0, circuit.retry_at - self.clock()) if circuit.state == OPEN else 0.0
        state = circuit.state
        if state == OPEN and not remaining:
            state = HALF_OPEN  # la prochaine recherche servira de sonde
        return {
            "state": state,
            "consecutive_failures": circuit.failures,
            "retry_in_seconds": int(remaining),
            "last_failure_kind": circuit.last_kind,
            "trips": circuit.trips,
        }


def feed(provider: str) -> str:
    """Le flux des nouveautés a son propre circuit : sa panne ne suspend pas la
    recherche, et inversement."""
    return f"{provider}:recent"
