"""Rendu et services du solver (turnsolver) : politique, files et comptes.

L'API du service est dans ``solver_client`` ; ce module décide ce qui peut lui
être demandé, pour le noyau comme pour les fournisseurs :

- une instance n'y accède qu'avec ``allow_render``, et ne fait rendre que ses
  domaines (et ses pages désignées) ; aucune destination interne non déclarée ;
- aucun cookie, en-tête ou secret de fournisseur n'est transmis ; une adresse
  qui en porte un est refusée ;
- la page d'arrivée repasse les contrôles. Le trafic du navigateur, lui, n'est
  pas filtré par le bridge : voir docs/TURNSOLVER.md ;
- une page de vérification est confiée au solver ; si elle revient, elle reste
  ``interaction_required`` et la source est laissée un moment ;
- un rendu que le solver n'a pas exécuté n'est pas présenté comme un rendu.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from ddl_bridge.net import safety
from ddl_bridge.net.http import (
    DomainLimiter,
    Fetched,
    RateLimited,
    parse_retry_after,
    queued_time,
)
from ddl_bridge.net.safety import BlockedDestination, HostPolicy
from ddl_bridge.resolve.pages import challenge_page, has_password_field, interstitial_page
from ddl_bridge.resolve.solver_client import TurnsolverClient, check_addon_endpoint
from ddl_bridge.sdk.rendering import RenderCapability, RenderFailure, RenderResult
from ddl_bridge.sdk.solver import ResolvedLink, SolverError
from ddl_bridge.search.health import CircuitBreaker, Ticket

log = logging.getLogger("ddl_bridge.renderer")

MAX_HTML = 512 * 1024  # DOM rendu remis au plugin
MIN_RENDER_SECONDS = 1.0  # en dessous, ne pas lancer un navigateur pour rien
# Entre le délai donné au navigateur et l'échéance de l'appelant : le solver
# doit pouvoir dire qu'il a dépassé, et le bridge conclure avant d'être annulé.
MARGIN_SECONDS = 1.0
GRACE_SECONDS = 0.7  # attente de la réponse au-delà du délai du navigateur
CIRCUIT = "solver"
PAUSE_AFTER_429 = 30
HTML_TYPES = ("text/html", "application/xhtml+xml")
_NOT_THE_SOURCE = frozenset({"session_non_transmise", "page_trop_volumineuse", "pas_du_html"})
# Un paramètre qui ressemble à un secret ne part pas vers le navigateur.
_SECRET_PARAMETER = re.compile(
    r"(^|[_-])(token|session|sessionid|sid|auth|authorization|apikey|api_key|passkey|"
    r"password|passwd|pwd|secret|jwt|signature|sig|ticket|jsessionid|phpsessid|"
    r"aspsessionid[a-z]*)($|[_-])|^key$",
    re.IGNORECASE,
)
# Après une vérification que le solver n'a pas passée, l'hôte ne lui est plus
# présenté pendant ce délai.
VERIFICATION_PAUSE = 600.0
# Le même dans un paramètre de chemin (``/page;jsessionid=…``).
_SECRET_PATH = re.compile(r";(jsessionid|phpsessid|sid)=", re.IGNORECASE)
_ADDON = re.compile(r"[a-z][a-z0-9_-]{0,40}")
MAX_ARGUMENT = 200  # clé de site et action Turnstile


@dataclass(frozen=True)
class RenderRules:
    """La politique de rendu d'une instance (``providers.yaml``). Vide : tout ce
    que les domaines de l'instance permettent, comme avant."""

    pages: tuple[str, ...] = ()  # « https://hôte/chemin » ou préfixe finissant par « / »
    wait_seconds: int = 0  # attente du navigateur après le chargement

    def eligible(self, url: str) -> bool:
        if not self.pages:
            return True
        target = page_key(url)
        if target is None:
            return False
        scheme, host, port, path = target
        for page in self.pages:
            rule = page_key(page)
            if rule is None or rule[:3] != (scheme, host, port):
                continue
            if path == rule[3] or (rule[3].endswith("/") and path.startswith(rule[3])):
                return True
        return False


def page_key(url: str) -> tuple[str, str, int, str] | None:
    """(schéma, hôte, port, chemin), ou None pour un chemin ambigu : un « .. »,
    même encodé, ferait sortir d'un préfixe autorisé."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    path = parts.path or "/"
    lowered = path.lower()
    # « %25 » : un double encodage ; « ..;x » : certains serveurs y lisent « .. ».
    if "\\" in path or "%2f" in lowered or "%5c" in lowered or "%25" in lowered:
        return None
    if any(part.split(";", 1)[0] in (".", "..") for part in unquote(path).split("/")):
        return None
    return parts.scheme, _host(url), port or (443 if parts.scheme == "https" else 80), path


class Verdict(StrEnum):
    """Ce qu'un rendu a donné, pour les bilans du bridge. Le plugin, lui, reçoit
    un ``RenderResult`` avec sa ``RenderFailure``."""

    OK = "ok"
    DISABLED = "disabled"
    NOT_ALLOWED = "not_allowed"
    INTERACTION_REQUIRED = "interaction_required"
    AUTH_REQUIRED = "auth_required"
    FORBIDDEN = "forbidden"
    RATE_LIMITED = "rate_limited"
    ERROR = "error"  # la page, pas le service
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    INVALID_RESPONSE = "invalid_response"


# Ces échecs tiennent au service de rendu, pas à la page demandée.
_SERVICE_FAILURES = frozenset({Verdict.UNAVAILABLE, Verdict.TIMEOUT, Verdict.INVALID_RESPONSE})
_REFUSED = frozenset({Verdict.DISABLED, Verdict.NOT_ALLOWED})
_FAILURE_OF = {
    Verdict.DISABLED: RenderFailure.DISABLED,
    Verdict.NOT_ALLOWED: RenderFailure.DESTINATION_DENIED,
    Verdict.INTERACTION_REQUIRED: RenderFailure.HUMAN_VERIFICATION,
    Verdict.AUTH_REQUIRED: RenderFailure.AUTHENTICATION_REQUIRED,
    Verdict.FORBIDDEN: RenderFailure.HTTP_ERROR,
    Verdict.RATE_LIMITED: RenderFailure.RATE_LIMITED,
    Verdict.ERROR: RenderFailure.HTTP_ERROR,
    Verdict.TIMEOUT: RenderFailure.TIMEOUT,
    Verdict.UNAVAILABLE: RenderFailure.UNAVAILABLE,
    Verdict.INVALID_RESPONSE: RenderFailure.INVALID_RESPONSE,
}
_FAILURE_BY_DETAIL = {
    "allow_render_absent": RenderFailure.INSTANCE_DENIED,
    "configuration_rechargee": RenderFailure.INSTANCE_DENIED,
    "javascript_non_execute": RenderFailure.UNAVAILABLE,
    "page_non_chargee": RenderFailure.UNAVAILABLE,
    "page_trop_volumineuse": RenderFailure.TOO_LARGE,
    "pas_du_html": RenderFailure.NOT_HTML,
}


@dataclass(frozen=True)
class Outcome:
    verdict: Verdict
    detail: str = ""
    url: str = ""
    html: str = field(default="", repr=False)
    status: int | None = None  # annoncé par le navigateur
    retry_after: float | None = None
    truncated: bool = False
    executed: bool = False  # un navigateur a servi : la page a été exécutée

    @property
    def failure(self) -> RenderFailure | None:
        if self.verdict is Verdict.OK:
            return None
        return _FAILURE_BY_DETAIL.get(self.detail, _FAILURE_OF[self.verdict])


class RenderTrace:
    """Les rendus demandés pendant un appel à une source, pour que son bilan ne
    prenne pas un rendu impossible pour une absence de résultat."""

    def __init__(self, deadline: float | None = None, label: str = "-") -> None:
        self.deadline = deadline
        self.label = label  # édition traitée, pour relier les lignes du journal
        self.outcomes: dict[str, Verdict] = {}  # adresse → dernier verdict
        self.service: set[str] = set()  # échecs du service ou de la configuration
        self.retry_after: float | None = None
        self.interrupted = False  # coupé par le délai pendant que le navigateur travaillait

    def record(self, url: str, verdict: Verdict, *, service: bool) -> None:
        self.outcomes[url] = verdict
        if service and verdict is not Verdict.OK:
            self.service.add(url)
        else:
            self.service.discard(url)

    def statuses(self) -> set[Verdict]:
        return set(self.outcomes.values()) - {Verdict.OK}

    def source_statuses(self) -> set[Verdict]:
        """Ce que la source elle-même a opposé, directement ou au navigateur."""
        return {v for k, v in self.outcomes.items() if k not in self.service} - {Verdict.OK}

    def service_statuses(self) -> set[Verdict]:
        return {self.outcomes[k] for k in self.service}


_TRACE: ContextVar[RenderTrace | None] = ContextVar("ddl_render_trace", default=None)


@contextmanager
def rendering(deadline: float | None, trace: RenderTrace | None = None) -> Iterator[RenderTrace]:
    """Borne et relève les rendus d'un appel. ``deadline`` : ``time.monotonic``."""
    trace = trace or RenderTrace()
    trace.deadline = deadline
    token = _TRACE.set(trace)
    try:
        yield trace
    finally:
        _TRACE.reset(token)


# Code d'un ``SolverError`` → verdict du bridge.
_VERDICT_OF = {
    "service_sans_reponse": Verdict.TIMEOUT,
    "delai_du_navigateur": Verdict.TIMEOUT,
    "delai_restant_insuffisant": Verdict.TIMEOUT,
    "file_d_attente": Verdict.TIMEOUT,
    "service_injoignable": Verdict.UNAVAILABLE,
    "service_suspendu": Verdict.UNAVAILABLE,
    "service_en_erreur": Verdict.UNAVAILABLE,
    "endpoint_inconnu": Verdict.UNAVAILABLE,
    "arret_du_bridge": Verdict.UNAVAILABLE,
    "reponse_illisible": Verdict.INVALID_RESPONSE,
    "contrat_non_respecte": Verdict.INVALID_RESPONSE,
    "rendu_desactive": Verdict.DISABLED,
    "allow_render_absent": Verdict.DISABLED,
    "configuration_rechargee": Verdict.DISABLED,
    "destination_refusee": Verdict.NOT_ALLOWED,
    "endpoint_refuse": Verdict.NOT_ALLOWED,
    "endpoint_reserve": Verdict.NOT_ALLOWED,
    "methode_refusee": Verdict.NOT_ALLOWED,
    "parametres_refuses": Verdict.NOT_ALLOWED,
}
# Ces codes disent que le service lui-même ne répond pas comme attendu.
_BROKEN = frozenset(
    {"service_injoignable", "service_sans_reponse", "reponse_illisible", "contrat_non_respecte"}
)


@dataclass
class _Usage:
    """Compteurs d'un fournisseur, en mémoire."""

    requests: int = 0
    rendered: int = 0
    errors: int = 0
    timeouts: int = 0
    total_ms: int = 0
    outcomes: Counter = field(default_factory=Counter)
    calls: Counter = field(default_factory=Counter)  # autres services
    refusals: Counter = field(default_factory=Counter)
    last: dict[str, Any] | None = None


class RenderService:
    """Le solver partagé : un client, une file, un coupe-circuit, et pour chaque
    instance de fournisseur un accès limité."""

    def __init__(
        self,
        backend: TurnsolverClient | None = None,
        *,
        limiter: DomainLimiter | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self.backend = backend
        self.limiter = limiter or DomainLimiter()
        self.breaker = breaker or CircuitBreaker(threshold=3, cooldown=60, max_cooldown=600)
        lanes = backend.concurrency if backend else 1
        self._lanes: asyncio.Queue[int] = asyncio.Queue()
        for lane in range(lanes):
            self._lanes.put_nowait(lane)
        # Les appels qui ne sont pas des rendus peuvent durer des minutes : ils
        # laissent toujours une voie aux rendus, dès qu'il y en a deux.
        self._side = asyncio.Semaphore(max(1, lanes - 1))
        self._pending: set[asyncio.Task] = set()
        self.in_flight = 0
        self.waiting = 0
        self.usage: dict[str, _Usage] = {}
        self.verifications: dict[tuple[str, str], float] = {}  # (instance, hôte) → fin
        self.last_check: dict[str, Any] | None = None

    async def negotiate(self) -> None:
        if self.backend is None:
            return
        new = await self.backend.negotiate_concurrency()
        if new is None:
            log.warning("turnsolver : max_browsers indisponible, concurrence par défaut")
            return
        self._lanes = asyncio.Queue()
        for lane in range(new):
            self._lanes.put_nowait(lane)
        self._side = asyncio.Semaphore(max(1, new - 1))
        log.info("turnsolver : concurrence ajustée à %d (max_browsers)", new)

    @property
    def enabled(self) -> bool:
        return self.backend is not None

    def scoped(
        self,
        provider: str,
        policy: HostPolicy,
        allow_render: bool,
        rules: RenderRules | None = None,
    ) -> ScopedRenderer:
        return ScopedRenderer(self, provider, policy, allow_render, rules)

    def domains(self, policy: HostPolicy) -> list[str]:
        """Ce qu'une instance peut demander : ses domaines."""
        own = [d for d in policy.allowed_domains or ()] + sorted(policy.private_hosts)
        return list(dict.fromkeys(own))

    def forget(self, provider: str) -> None:
        self.usage.pop(provider, None)
        self.confirmed(provider)

    def confirmed(self, provider: str) -> None:
        """Lève la mise à l'écart qui suit une vérification humaine."""
        for key in [k for k in self.verifications if k[0] == provider]:
            del self.verifications[key]

    def status(self) -> dict[str, Any]:
        calls = sum(u.requests for u in self.usage.values())
        rendered = sum(u.rendered for u in self.usage.values())
        total_ms = sum(u.total_ms for u in self.usage.values())
        backend = self.backend
        return {
            "enabled": backend is not None,
            "host": f"{backend.host}:{backend.port}" if backend else "",
            "timeout_ms": backend.timeout_ms if backend else 0,
            "max_concurrency": backend.concurrency if backend else 0,
            "requests": calls,
            "rendered": rendered,
            "solver_calls": sum(sum(u.calls.values()) for u in self.usage.values()),
            "errors": sum(u.errors for u in self.usage.values()),
            "timeouts": sum(u.timeouts for u in self.usage.values()),
            "average_ms": total_ms // rendered if rendered else 0,
            "in_flight": self.in_flight,
            "waiting": self.waiting,
            "circuit": self.breaker.state(CIRCUIT),
            "last_check": self.last_check,
        }

    def provider_status(self, scoped: ScopedRenderer | None) -> dict[str, Any]:
        if scoped is None:  # instance construite sans accès au rendu
            return {
                "allow_render": False,
                "active": False,
                "domains": [],
                "pages": 0,
                "requests": 0,
                "rendered": 0,
                "solver_calls": {},
                "outcomes": {},
                "refusals": {},
                "last": None,
            }
        usage = self.usage.get(scoped.provider) or _Usage()
        return {
            "allow_render": scoped.allow_render,
            "active": scoped.available(),
            "domains": self.domains(scoped.policy) if scoped.allow_render else [],
            "pages": len(scoped.rules.pages),  # jamais les adresses elles-mêmes
            "requests": usage.requests,
            "rendered": usage.rendered,
            "solver_calls": dict(usage.calls),
            "outcomes": dict(usage.outcomes),
            "refusals": dict(usage.refusals),
            "last": usage.last,
        }

    async def close(self) -> None:
        # Abandonner les demandes : l'arrêt du conteneur n'attend pas un rendu.
        pending = list(self._pending)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if self.backend is not None:
            await self.backend.close()

    # -- une voie vers le solver ------------------------------------------

    async def take_lane(self, timeout: float | None) -> int:
        self.waiting += 1
        try:
            return await asyncio.wait_for(self._lanes.get(), timeout)
        finally:
            self.waiting -= 1

    async def take_side_lane(self, deadline: float | None) -> int:
        """Une voie pour un appel qui n'est pas un rendu. ``free_side_lane``
        la rend."""
        self.waiting += 1
        try:
            await asyncio.wait_for(self._side.acquire(), _remaining(deadline))
        finally:
            self.waiting -= 1
        try:
            return await self.take_lane(_remaining(deadline))
        except BaseException:
            self._side.release()
            raise

    def free_lane(self, lane: int) -> None:
        self._lanes.put_nowait(lane)

    def free_side_lane(self, lane: int) -> None:
        self.free_lane(lane)
        self._side.release()

    async def dispatch[T](
        self,
        lane: int,
        work: Coroutine[Any, Any, T],
        done: Callable[[asyncio.Task], None] | None = None,
    ) -> T:
        """Une demande au solver. La voie n'est rendue qu'à la fin de la
        demande : un appelant annulé n'arrête pas le navigateur distant."""
        task = asyncio.create_task(work)
        self.in_flight += 1
        self._pending.add(task)

        def finished(ended: asyncio.Task) -> None:
            self._pending.discard(ended)
            self.in_flight -= 1
            if not ended.cancelled():
                ended.exception()  # collecte une demande abandonnée
            if done is None:
                self.free_lane(lane)
            else:
                done(ended)  # l'appelant rend la voie et juge le service

        task.add_done_callback(finished)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if task.cancelled() and current is not None and not current.cancelling():
                raise SolverError("arret_du_bridge") from None
            raise

    # -- diagnostic -------------------------------------------------------

    async def self_test(self) -> dict[str, Any]:
        """Résolution, connexion et santé du service. L'exécution d'une page
        n'est pas vérifiée ici : turnsolver ne la force pas."""
        steps: list[dict[str, Any]] = []
        result: dict[str, Any] = {"ok": False, "steps": steps, "at": int(time.time())}

        def step(name: str, ok: bool, detail: str = "") -> bool:
            steps.append({"step": name, "ok": ok, "detail": detail})
            return ok

        backend = self.backend
        if backend is None:
            step("configuration", False, "SOLVER_ENABLED=false")
        else:
            await self._self_test(backend, step)
        result["ok"] = bool(steps) and all(s["ok"] for s in steps)
        self.last_check = {"ok": result["ok"], "at": result["at"]}
        return result

    async def _self_test(self, backend: TurnsolverClient, step: Callable[..., bool]) -> None:
        try:
            await asyncio.wait_for(safety.resolve_host(backend.host, backend.port), 5)
        except (OSError, TimeoutError):
            step("dns", False, f"nom « {backend.host} » introuvable")
            return
        step("dns", True, backend.host)
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(backend.host, backend.port), 5
            )
            writer.close()
        except (OSError, TimeoutError):
            step("connexion", False, f"port {backend.port} fermé ou injoignable")
            return
        step("connexion", True, f"port {backend.port}")
        try:
            health = await backend.health()
        except SolverError:
            step("api", False, "pas de /health turnsolver")
            return
        addons = health.get("addons")
        names = [str(a)[:40] for a in addons][:20] if isinstance(addons, list) else []
        version = str(health.get("version") or "")[:20]
        step("api", True, f"version {version}")
        step("addons", True, ", ".join(sorted(names)) or "aucun")


@dataclass
class _Call:
    """Où en est un rendu, et à qui revient son échec."""

    browsing: bool = False
    service_fault: bool = False


class ScopedRenderer:
    """L'accès au solver d'une instance de fournisseur (``context.solver``)."""

    def __init__(
        self,
        service: RenderService,
        provider: str,
        policy: HostPolicy,
        allow_render: bool,
        rules: RenderRules | None = None,
    ) -> None:
        self.rules = rules or RenderRules()
        self.service = service
        self.provider = provider
        # Jamais « tout domaine public » : sans liste, rien n'est permis.
        self.policy = HostPolicy(policy.allowed_domains or (), policy.private_hosts)
        self.allow_render = allow_render
        self.revoked = False  # instance retirée ou remplacée

    def revoke(self) -> None:
        self.revoked = True

    def available(self) -> bool:
        return self.service.enabled and self.allow_render and not self.revoked

    def allows(self, url: str) -> bool:
        """Contrôle immédiat, sans DNS : cette adresse peut-elle être demandée ?"""
        return self._refusal(url) is None

    def note_refusal(self, url: str) -> None:
        """Un rendu qui aurait été utile et n'est pas permis : la console le montre."""
        if self.available() and (refused := self._refusal(url)):
            usage = self.service.usage.setdefault(self.provider, _Usage())
            usage.refusals[refused.detail] += 1
            log.info("rendu pour %s : refusé (%s)", self.provider, refused.detail)

    async def capability(self, url: str) -> RenderCapability:
        """Configuration et DNS ; le solver n'est pas contacté."""
        refused = self._refusal(url) or await self._address_refusal(url)
        if refused:
            return RenderCapability(False, refused.failure)
        return RenderCapability(True)

    async def render(self, source: Fetched) -> RenderResult:
        usage = self.service.usage.setdefault(self.provider, _Usage())
        usage.requests += 1
        trace = _TRACE.get()
        started = time.monotonic()
        call = _Call()
        try:
            outcome = await self._render(source, trace, call)
        except asyncio.CancelledError:
            if call.browsing:
                usage.timeouts += 1
                usage.outcomes[RenderFailure.TIMEOUT.value] += 1
                if trace is not None:
                    trace.interrupted = True
                    trace.record(source.url, Verdict.TIMEOUT, service=True)
            raise
        elapsed = int((time.monotonic() - started) * 1000)
        if trace is not None:
            trace.record(source.url, outcome.verdict, service=call.service_fault)
            trace.retry_after = outcome.retry_after or trace.retry_after
        failure = outcome.failure
        name = failure.value if failure else "ok"
        usage.outcomes[name] += 1
        if outcome.verdict is Verdict.OK:
            usage.rendered += 1
            usage.total_ms += elapsed
        elif outcome.verdict in _REFUSED:
            usage.refusals[outcome.detail] += 1
        elif outcome.verdict is Verdict.TIMEOUT:
            usage.timeouts += 1
        else:
            usage.errors += 1
        usage.last = {
            "status": name,
            "detail": outcome.detail,
            "host": _host(source.url),
            "duration_ms": elapsed,
            "at": int(time.time()),
        }
        result = RenderResult(
            source.status,
            outcome.status,
            duration_ms=elapsed,
            failure=failure,
            retry_after=outcome.retry_after,
            truncated=outcome.truncated,
        )
        label = trace.label if trace is not None else "-"
        log.info(
            "rendu pour %s édition=%s : %s (%s, %d ms)",
            self.provider,
            label,
            name,
            outcome.detail or "-",
            elapsed,
        )
        if failure is not None:
            return result
        return replace(
            result, final_url=outcome.url, content=outcome.html.encode(), content_type="text/html"
        )

    async def _render(self, source: Fetched, trace: RenderTrace | None, call: _Call) -> Outcome:
        url = source.url
        if refused := self._refusal(url):
            call.service_fault = True
            return refused
        challenged = self._challenged(source)
        if challenged and source.method != "GET":
            # Rejouer en GET une recherche envoyée autrement rendrait un
            # formulaire vide, que le plugin lirait « aucun résultat ».
            return Outcome(Verdict.INTERACTION_REQUIRED, "verification_humaine")
        if not challenged and (refused := self._direct(source)):
            # La demande du plugin n'était pas présentable au navigateur : rien
            # n'est reproché à la source.
            call.service_fault = refused.detail in _NOT_THE_SOURCE
            return refused
        if refused := await self._address_refusal(url):
            call.service_fault = refused.verdict is Verdict.NOT_ALLOWED
            return refused
        if self.service.verifications.get((self.provider, _host(url)), 0) > time.monotonic():
            return Outcome(Verdict.INTERACTION_REQUIRED, "verification_humaine_recente")
        try:
            self.service.limiter.check(_host(url))
        except RateLimited as exc:
            return Outcome(Verdict.RATE_LIMITED, "limite_de_debit", retry_after=exc.retry_after)
        return await self._browse(source, trace, call, challenged)

    def _challenged(self, source: Fetched) -> bool:
        """La source oppose-t-elle un écran de vérification, le seul que le
        solver sache passer ? Un widget posé dans une page de contenu n'en est
        pas un : le plugin demande un jeton (``turnstile_token``). Un 401 ou un
        429 restent ce qu'ils sont."""
        if source.status in (401, 429):
            return False
        blocked = source.status in (403, 503)
        demands = challenge_page if blocked else interstitial_page
        return demands(source.status, source.headers, _html(source))

    def _direct(self, source: Fetched) -> Outcome | None:
        if refused := _direct_refusal(source):
            return refused
        html = _html(source)
        if challenge_page(source.status, source.headers, html):
            return Outcome(Verdict.INTERACTION_REQUIRED, "verification_humaine")
        # Des pages désignées une à une ne sont pas des pages de connexion.
        if self.rules.pages and has_password_field(html):
            return Outcome(Verdict.AUTH_REQUIRED, "formulaire_de_connexion")
        return None

    def _refusal(self, url: str) -> Outcome | None:
        if refused := self._unavailable():
            return refused
        if refused := self._destination_refusal(url):
            return refused
        if not self.rules.eligible(url):
            return Outcome(Verdict.NOT_ALLOWED, "page_non_eligible")
        return None

    def _unavailable(self) -> Outcome | None:
        if self.revoked:
            return Outcome(Verdict.DISABLED, "configuration_rechargee")
        if not self.allow_render:
            return Outcome(Verdict.DISABLED, "allow_render_absent")
        if not self.service.enabled:
            return Outcome(Verdict.DISABLED, "rendu_desactive")
        return None

    def _destination_refusal(self, url: str) -> Outcome | None:
        try:
            host = self.policy.check_url(url)
            parts = urlsplit(url)
            port = parts.port
        except (BlockedDestination, ValueError):
            return Outcome(Verdict.NOT_ALLOWED, "domaine_du_fournisseur")
        backend = self.service.backend
        if backend is not None and _address(url) == (backend.host, backend.port):
            return Outcome(Verdict.NOT_ALLOWED, "adresse_du_service")
        if host not in self.policy.private_hosts and port not in (None, 80, 443):
            return Outcome(Verdict.NOT_ALLOWED, "port_non_autorise")
        if (
            parts.fragment
            or _SECRET_PATH.search(parts.path)
            or any(
                _SECRET_PARAMETER.search(name)
                for name, _ in parse_qsl(parts.query, keep_blank_values=True)
            )
        ):
            return Outcome(Verdict.NOT_ALLOWED, "parametre_sensible")
        return None

    async def _address_refusal(self, url: str) -> Outcome | None:
        """Aucune destination interne non déclarée par l'instance."""
        host, port = _address(url)
        try:
            HostPolicy(None, self.policy.private_hosts).check_ips(
                host, await asyncio.wait_for(safety.resolve_host(host, port), 5)
            )
        except BlockedDestination:
            return Outcome(Verdict.NOT_ALLOWED, "adresse_interdite")
        except (OSError, TimeoutError, UnicodeError):  # nom impossible à encoder
            return Outcome(Verdict.ERROR, "nom_introuvable")
        return None

    async def _browse(
        self, source: Fetched, trace: RenderTrace | None, call: _Call, challenged: bool
    ) -> Outcome:
        service = self.service
        backend = service.backend
        if backend is None:  # pragma: no cover - déjà refusé
            call.service_fault = True
            return Outcome(Verdict.DISABLED, "rendu_desactive")
        url = source.url
        deadline = trace.deadline if trace else None
        ticket = service.breaker.acquire(CIRCUIT)
        if ticket is None:
            call.service_fault = True
            return Outcome(Verdict.UNAVAILABLE, "service_suspendu")
        judged = False
        call.browsing = True
        try:
            with _solver_time():
                try:
                    lane = await service.take_lane(_remaining(deadline))
                except TimeoutError:
                    call.service_fault = True
                    return Outcome(Verdict.TIMEOUT, "file_d_attente")
                if refused := self._refusal(url):  # rechargé pendant l'attente
                    service.free_lane(lane)
                    call.service_fault = True
                    return refused
                left = _remaining(deadline)
                budget = backend.timeout_ms
                grace = min(5.0, max(1.0, budget / 1000))
                if left is not None:
                    budget = min(budget, int((left - MARGIN_SECONDS) * 1000))
                    grace = GRACE_SECONDS
                wait = self.rules.wait_seconds
                floor = min(MIN_RENDER_SECONDS * 1000, backend.timeout_ms) + wait * 1000
                if (wait or left is not None) and budget < floor:
                    service.free_lane(lane)
                    call.service_fault = True
                    return Outcome(Verdict.TIMEOUT, "delai_restant_insuffisant")
                try:
                    outcome = await service.dispatch(lane, _ask(backend, url, budget, grace, wait))
                except SolverError as exc:  # arrêt du bridge
                    outcome = Outcome(Verdict.UNAVAILABLE, exc.reason)
            judged = True
            _judge(service.breaker, ticket, outcome)
        finally:
            if not judged:
                service.breaker.release(CIRCUIT, ticket)
        accepted = await self._accept(source, outcome, call, challenged)
        if accepted.verdict is Verdict.INTERACTION_REQUIRED:
            self.service.verifications[(self.provider, _host(url))] = (
                time.monotonic() + VERIFICATION_PAUSE
            )
        return accepted

    async def _accept(
        self, source: Fetched, outcome: Outcome, call: _Call, challenged: bool
    ) -> Outcome:
        """Ce qui revient du solver repasse les contrôles."""
        url = source.url
        if outcome.verdict is not Verdict.OK:
            call.service_fault = True
            return outcome
        refused = self._refusal(outcome.url) or await self._address_refusal(outcome.url)
        if refused:
            call.service_fault = True
            return Outcome(
                refused.verdict, f"apres_redirection_{refused.detail}", status=outcome.status
            )
        status = outcome.status
        if status == 429:
            self.service.limiter.pause(_host(url), PAUSE_AFTER_429)
            return Outcome(Verdict.RATE_LIMITED, "http_429", status=status)
        html = outcome.html
        if len(html.encode("utf-8", errors="replace")) > MAX_HTML:
            call.service_fault = True
            return Outcome(Verdict.ERROR, "page_trop_volumineuse", status=status, truncated=True)
        # Une page exécutée peut garder son widget résolu ; seul un écran de
        # vérification y reste un refus. Une page non exécutée qui le porte
        # demande toujours la vérification.
        demands = interstitial_page if outcome.executed else challenge_page
        if demands(status or 200, {}, html):
            return Outcome(Verdict.INTERACTION_REQUIRED, "verification_humaine", status=status)
        if status is not None and status != 200:
            return Outcome(Verdict.ERROR, f"http_{status}", status=status)
        if not outcome.executed and not challenged:
            # Le service a répondu par son chemin rapide : le JavaScript n'a pas
            # tourné. Ce n'est pas la page demandée.
            call.service_fault = True
            return Outcome(Verdict.ERROR, "javascript_non_execute", status=status)
        moved = urlsplit(outcome.url).path != urlsplit(url).path
        if moved and has_password_field(html) and not has_password_field(source.text()):
            # Le solver n'a pas la session du fournisseur : la page de connexion
            # n'est pas une réponse, ni un refus opposé au fournisseur.
            call.service_fault = True
            return Outcome(Verdict.AUTH_REQUIRED, "session_non_transmise", status=status)
        if not html:
            call.service_fault = True
            return Outcome(Verdict.INVALID_RESPONSE, "page_vide", status=status)
        return outcome

    # -- autres services du solver ------------------------------------------

    async def resolve_link(self, url: str, *, disable_cache: bool = False) -> ResolvedLink:
        """``/resolve``. Un échec prévisible est dans ``ResolvedLink.error``."""

        async def check() -> None:
            # turnsolver n'accepte que les liens dl-protect, hébergés ailleurs que
            # chez la source : les domaines de l'instance ne s'appliquent pas.
            try:
                HostPolicy(None).check_url(url)
            except BlockedDestination:
                raise SolverError("destination_refusee") from None

        try:
            result = await self._call(
                "resolve_link",
                url,
                check,
                lambda backend: backend.resolve_link(url, disable_cache=disable_cache),
            )
        except SolverError as exc:
            return ResolvedLink(url, error=exc.reason)
        if not result.ok:
            trace = _TRACE.get()
            if trace is not None:
                trace.record(url, Verdict.ERROR, service=True)
        return result

    async def turnstile_token(
        self, site_url: str, *, site_key: str | None = None, action: str | None = None
    ) -> str:
        """Jeton pour un site de l'instance. Lève ``SolverError``."""

        async def check() -> None:
            if any(len(value or "") > MAX_ARGUMENT for value in (site_key, action)):
                raise SolverError("parametres_refuses")
            if self._destination_refusal(site_url) or await self._address_refusal(site_url):
                raise SolverError("destination_refusee")

        return await self._call(
            "turnstile_token",
            site_url,
            check,
            lambda backend: backend.turnstile_token(site_url, site_key=site_key, action=action),
        )

    async def addon_call(
        self,
        addon: str,
        endpoint: str,
        payload: dict | None = None,
        *,
        method: str = "POST",
        timeout: float = 60.0,
    ) -> dict:
        """Point de passage générique. Le corps appartient au plugin, code de
        confiance ; seuls les endpoints du cœur sont refusés. Lève
        ``SolverError``."""

        async def check() -> None:
            if not _ADDON.fullmatch(addon):
                raise SolverError("parametres_refuses")
            check_addon_endpoint(endpoint)

        return await self._call(
            f"addon:{addon}" if _ADDON.fullmatch(addon) else "addon",
            endpoint,
            check,
            lambda backend: backend.addon_call(endpoint, payload, method=method, timeout=timeout),
        )

    async def _call[T](
        self,
        name: str,
        key: str,
        check: Callable[[], Awaitable[None]],
        work: Callable[[TurnsolverClient], Coroutine[Any, Any, T]],
    ) -> T:
        """Autorisation, coupe-circuit, voie, comptes et bilan d'un appel qui
        n'est pas un rendu. Lève ``SolverError``."""
        usage = self.service.usage.setdefault(self.provider, _Usage())
        usage.calls[name] += 1
        trace = _TRACE.get()
        started = time.monotonic()
        try:
            if refused := self._unavailable():
                raise SolverError(refused.detail)
            await check()
            result = await self._guarded(trace, work)
        except asyncio.CancelledError:
            usage.timeouts += 1
            if trace is not None:
                trace.interrupted = True
                trace.record(key, Verdict.TIMEOUT, service=True)
            raise
        except SolverError as exc:
            verdict = _VERDICT_OF.get(exc.reason, Verdict.ERROR)
            if verdict in _REFUSED:
                usage.refusals[exc.reason] += 1
            elif verdict is Verdict.TIMEOUT:
                usage.timeouts += 1
            else:
                usage.errors += 1
            if trace is not None:
                trace.record(key, verdict, service=True)
            log.info("solver pour %s : %s en échec (%s)", self.provider, name, exc.reason)
            raise
        if trace is not None:
            trace.record(key, Verdict.OK, service=False)
        log.info(
            "solver pour %s : %s (%d ms)",
            self.provider,
            name,
            int((time.monotonic() - started) * 1000),
        )
        return result

    async def _guarded[T](
        self,
        trace: RenderTrace | None,
        work: Callable[[TurnsolverClient], Coroutine[Any, Any, T]],
    ) -> T:
        service = self.service
        backend = service.backend
        if backend is None:  # pragma: no cover - déjà refusé
            raise SolverError("rendu_desactive")
        deadline = trace.deadline if trace else None
        ticket = service.breaker.acquire(CIRCUIT)
        if ticket is None:
            raise SolverError("service_suspendu")
        handed = False  # la demande partie, c'est sa fin qui juge le service

        def ended(lane: int, task: asyncio.Task) -> None:
            service.free_side_lane(lane)
            error = None if task.cancelled() else task.exception()
            if not task.cancelled() and error is None:
                service.breaker.success(CIRCUIT, ticket)
            elif isinstance(error, SolverError) and error.reason in _BROKEN:
                service.breaker.failure(CIRCUIT, error.reason, ticket=ticket)
            else:
                service.breaker.release(CIRCUIT, ticket)

        try:
            with _solver_time():
                try:
                    lane = await service.take_side_lane(deadline)
                except TimeoutError:
                    raise SolverError("file_d_attente") from None
                if refused := self._unavailable():  # rechargé pendant l'attente
                    service.free_side_lane(lane)
                    raise SolverError(refused.detail)
                left = _remaining(deadline)
                if left is not None and left <= 0:
                    # ``wait_for`` annulerait la demande avant son départ, et la
                    # voie ne serait jamais rendue.
                    service.free_side_lane(lane)
                    raise SolverError("delai_restant_insuffisant")
                handed = True
                try:
                    return await asyncio.wait_for(
                        service.dispatch(lane, work(backend), partial(ended, lane)), left
                    )
                except TimeoutError:
                    raise SolverError("delai_restant_insuffisant") from None
        finally:
            if not handed:
                service.breaker.release(CIRCUIT, ticket)


class SolverFacade:
    """``context.solver`` : le contrat ``SolverService``, et rien d'autre."""

    def __init__(self, scoped: ScopedRenderer) -> None:
        self._scoped = scoped

    async def render(self, source: Fetched) -> RenderResult:
        return await self._scoped.render(source)

    async def render_capability(self, url: str) -> RenderCapability:
        return await self._scoped.capability(url)

    async def resolve_link(self, url: str, *, disable_cache: bool = False) -> ResolvedLink:
        return await self._scoped.resolve_link(url, disable_cache=disable_cache)

    async def turnstile_token(
        self, site_url: str, *, site_key: str | None = None, action: str | None = None
    ) -> str:
        return await self._scoped.turnstile_token(site_url, site_key=site_key, action=action)

    async def addon_call(
        self,
        addon: str,
        endpoint: str,
        payload: dict | None = None,
        *,
        method: str = "POST",
        timeout: float = 60.0,
    ) -> dict:
        return await self._scoped.addon_call(
            addon, endpoint, payload, method=method, timeout=timeout
        )


class RendererFacade:
    """``context.renderer`` (SDK 1.1 à 1.3) : délègue à ``solver.render``."""

    def __init__(self, solver: SolverFacade) -> None:
        self.solver = solver

    async def capability(self, url: str) -> RenderCapability:
        return await self.solver.render_capability(url)

    async def render(self, source: Fetched) -> RenderResult:
        return await self.solver.render(source)


@contextmanager
def _solver_time() -> Iterator[None]:
    """Le temps passé chez le solver n'est pas imputé à la source."""
    clock = queued_time.get()
    token = queued_time.set(None)
    if clock is not None:
        clock.enter()
    try:
        yield
    finally:
        if clock is not None:
            clock.leave()
        queued_time.reset(token)


async def _ask(
    backend: TurnsolverClient, url: str, budget: int, grace: float, wait: int
) -> Outcome:
    """Un rendu demandé au solver, traduit en verdict."""
    try:
        answer = await backend.request_get(
            url, max_timeout_ms=budget, grace=grace, wait_seconds=wait, force_browser=True
        )
    except SolverError as exc:
        if exc.reason == "reponse_trop_volumineuse":  # la page, pas le service
            return Outcome(Verdict.ERROR, "page_trop_volumineuse", truncated=True)
        return Outcome(_VERDICT_OF.get(exc.reason, Verdict.ERROR), exc.reason)
    return Outcome(
        Verdict.OK,
        url=answer.url,
        html=answer.html,
        status=answer.status,
        executed=answer.challenge_solved,
    )


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    try:
        return host.encode("idna").decode("ascii")  # comme le navigateur l'écrit
    except UnicodeError:
        return host


def _address(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    return _host(url), parts.port or (443 if parts.scheme == "https" else 80)


def _remaining(deadline: float | None) -> float | None:
    return None if deadline is None else max(0.0, deadline - time.monotonic())


def _html(source: Fetched) -> str:
    return source.body[:MAX_HTML].decode("utf-8", errors="replace")


def _direct_refusal(source: Fetched) -> Outcome | None:
    """Ce que la réponse HTTP directe interdit de confier au navigateur."""
    status = source.status
    if status == 401:
        return Outcome(Verdict.AUTH_REQUIRED, "http_401")
    if status == 403:
        return Outcome(Verdict.FORBIDDEN, "http_403")
    if status == 429:
        retry = parse_retry_after(source.headers.get("retry-after"))
        return Outcome(Verdict.RATE_LIMITED, "http_429", retry_after=retry)
    if status != 200:
        return Outcome(Verdict.ERROR, f"http_{status}")
    if not source.anonymous_get:
        return Outcome(Verdict.AUTH_REQUIRED, "session_non_transmise")
    if source.truncated:
        return Outcome(Verdict.ERROR, "page_trop_volumineuse", truncated=True)
    if source.content_type not in HTML_TYPES:
        return Outcome(Verdict.ERROR, "pas_du_html")
    return None


def _judge(breaker: CircuitBreaker, ticket: Ticket, outcome: Outcome) -> None:
    """Le service répond-il ? Une page qu'il n'a pas su charger, ou pas à temps,
    ne dit ni oui ni non ; son silence est une panne."""
    if outcome.verdict in (Verdict.ERROR, Verdict.NOT_ALLOWED) or (
        outcome.detail == "delai_du_navigateur"
    ):
        breaker.release(CIRCUIT, ticket)
    elif outcome.verdict in _SERVICE_FAILURES:
        breaker.failure(CIRCUIT, outcome.verdict.value, ticket=ticket)
    else:
        breaker.success(CIRCUIT, ticket)


def renderer_from(settings, limiter: DomainLimiter) -> RenderService:
    """``settings`` : ``ddl_bridge.config.Settings``."""
    backend = None
    if settings.solver_enabled and settings.solver_url:
        backend = TurnsolverClient(
            settings.solver_url,
            timeout_ms=settings.solver_timeout_ms,
            concurrency=settings.solver_max_concurrency,
        )
    return RenderService(backend, limiter=limiter)
