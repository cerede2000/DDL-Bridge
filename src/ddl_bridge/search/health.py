"""Santé des fournisseurs : classement des échecs et coupe-circuit.

Principe inspiré de ``core/source_health.py`` de Ranger (MIT) : après des échecs
répétés, une source est laissée tranquille un moment. Réécrit ici avec trois
états (``closed``, ``open``, ``half_open``), une seule sonde de reprise à la fois,
``Retry-After`` et une distinction par nature d'échec.

Un résultat vide légitime n'est pas un échec.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ddl_bridge.net.http import Exchange, FetchError, RateLimited
from ddl_bridge.net.safety import BlockedDestination

CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"
# Recommencer avec les mêmes identifiants ne changerait rien et peut faire
# bloquer le compte : un seul constat suffit à suspendre.
IMMEDIATE = frozenset({"auth", "forbidden", "verification_required"})
_ERROR_STATUSES = frozenset({401, 403, 429})
MIN_RATE_LIMIT_PAUSE = 5.0


def kind_of_status(status: int) -> str:
    if status == 401:
        return "auth"
    if status == 403:
        return "forbidden"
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
    last = kind_of_status(exchanges[-1].status) if exchanges else ""
    if last:
        return last, retry_after
    if isinstance(exc, BlockedDestination):
        return "blocked", retry_after
    if isinstance(exc, FetchError | OSError):
        return "network", retry_after
    return "provider", retry_after


@dataclass
class Circuit:
    state: str = CLOSED
    failures: int = 0
    opened_at: float = 0.0
    retry_at: float = 0.0
    cooldown: float = 0.0
    probing: bool = False
    last_kind: str = ""
    trips: int = 0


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

    def _circuit(self, provider: str) -> Circuit:
        return self._circuits.setdefault(provider, Circuit())

    def acquire(self, provider: str) -> bool:
        """Peut-on interroger la source ? Après la suspension, un seul appel
        sert de sonde ; les autres attendent son verdict.

        Tout ``True`` doit être suivi de ``success``, ``failure`` ou ``release``.
        """
        circuit = self._circuit(provider)
        if circuit.state == CLOSED:
            return True
        if circuit.state == OPEN and self.clock() >= circuit.retry_at:
            circuit.state, circuit.probing = HALF_OPEN, True
            return True
        if circuit.state == HALF_OPEN and not circuit.probing:
            circuit.probing = True
            return True
        return False

    def release(self, provider: str) -> None:
        """Appel abandonné sans verdict : la sonde reste à faire."""
        circuit = self._circuits.get(provider)
        if circuit is not None:
            circuit.probing = False

    def success(self, provider: str) -> None:
        circuit = self._circuit(provider)
        circuit.state, circuit.failures, circuit.probing = CLOSED, 0, False
        circuit.cooldown = circuit.retry_at = 0.0

    def failure(self, provider: str, kind: str, retry_after: float | None = None) -> None:
        circuit = self._circuit(provider)
        probe = circuit.state == HALF_OPEN
        circuit.probing = False
        circuit.failures += 1
        circuit.last_kind = kind
        if not self.enabled:
            return
        if kind == "rate_limited":
            wanted = self.cooldown if retry_after is None else retry_after
            self._open(circuit, max(MIN_RATE_LIMIT_PAUSE, min(wanted, self.max_cooldown)))
        elif probe or kind in IMMEDIATE or circuit.failures >= self.threshold:
            # Une sonde qui échoue double la suspension, jusqu'au plafond.
            wanted = circuit.cooldown * 2 if probe and circuit.cooldown else self.cooldown
            if retry_after is not None:
                wanted = max(wanted, retry_after)
            self._open(circuit, min(wanted, self.max_cooldown))

    def _open(self, circuit: Circuit, seconds: float) -> None:
        circuit.state = OPEN
        circuit.opened_at = self.clock()
        circuit.retry_at = circuit.opened_at + seconds
        circuit.cooldown = seconds
        circuit.trips += 1

    def reset(self, provider: str) -> None:
        self._circuits.pop(provider, None)

    def state(self, provider: str) -> dict:
        circuit = self._circuits.get(provider) or Circuit()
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
