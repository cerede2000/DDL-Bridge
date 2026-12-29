"""Rendu JavaScript par une instance FlareSolverr, propre au bridge ou partagée.

Règles, pour le noyau comme pour les fournisseurs :

- le navigateur ne sert qu'à exécuter JavaScript. Une page qui demande une
  vérification humaine, un 401, un 403 ou un 429 n'y est pas envoyée, et un
  défi que FlareSolverr aurait résolu de lui-même est écarté ;
- aucun cookie, en-tête ou secret n'est transmis, aucune session n'est créée ;
- chaque instance de fournisseur ne peut demander que ses propres domaines,
  éventuellement restreints par ``FLARESOLVERR_ALLOWED_HOSTS``.

Le navigateur a sa propre résolution DNS et suit seul ses redirections et ses
sous-ressources : ces contrôles ne remplacent pas un filtrage réseau.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

from ddl_bridge.net.http import DomainLimiter, Fetched, FetchError, RateLimited, SafeHttp
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, host_matches, resolve_host
from ddl_bridge.resolve.pages import challenge_page
from ddl_bridge.sdk.render import RenderResult, RenderStatus
from ddl_bridge.search.health import CircuitBreaker, Ticket

log = logging.getLogger("ddl_bridge.renderer")

PAGE_BYTES = 512 * 1024
RENDERED_BYTES = 4 * 1024 * 1024
MIN_RENDER_SECONDS = 1.0  # en dessous, ne pas lancer un navigateur pour rien
MARGIN_SECONDS = 0.3  # le temps de recevoir la réponse avant l'échéance
CIRCUIT = "flaresolverr"
SOLVED = "challenge solved"  # message de FlareSolverr quand il a passé un défi

# Ces échecs tiennent au service de rendu, pas à la page demandée.
_SERVICE_FAILURES = frozenset(
    {RenderStatus.UNAVAILABLE, RenderStatus.TIMEOUT, RenderStatus.INVALID_RESPONSE}
)


class RenderTrace:
    """Les rendus demandés pendant un appel à une source, pour que son bilan ne
    prenne pas un rendu impossible pour une absence de résultat."""

    def __init__(self, deadline: float | None) -> None:
        self.deadline = deadline
        self.outcomes: dict[str, RenderStatus] = {}  # adresse → dernier verdict
        self.active = 0
        self.interrupted = False  # coupé par le délai pendant un rendu

    def statuses(self) -> set[RenderStatus]:
        return set(self.outcomes.values()) - {RenderStatus.OK}


_TRACE: ContextVar[RenderTrace | None] = ContextVar("ddl_render_trace", default=None)


@contextmanager
def rendering(deadline: float | None) -> Iterator[RenderTrace]:
    """Borne et relève les rendus d'un appel. ``deadline`` : ``time.monotonic``."""
    trace = RenderTrace(deadline)
    token = _TRACE.set(trace)
    try:
        yield trace
    finally:
        _TRACE.reset(token)


@dataclass(frozen=True)
class Reply:
    status: RenderStatus
    url: str = ""
    html: str = ""
    detail: str = ""
    solved: bool = False


class FlareSolverr:
    """Le seul code qui connaît l'API (vérifiée sur FlareSolverr 3.5.2)."""

    def __init__(self, endpoint: str, *, timeout_ms: int = 20000, concurrency: int = 1) -> None:
        self.endpoint = endpoint
        self.timeout_ms = timeout_ms
        self.concurrency = max(1, concurrency)
        parts = urlsplit(endpoint)
        self.host = parts.hostname or ""
        self.port = parts.port or (443 if parts.scheme == "https" else 80)
        self.root = f"{parts.scheme}://{parts.netloc}/"
        self.http = SafeHttp(
            HostPolicy((self.host,), frozenset({self.host})),
            DomainLimiter(self.concurrency + 1),  # un contrôle passe pendant un rendu
            timeout=timeout_ms / 1000 + 5,
            max_attempts=1,
        )

    async def version(self) -> str:
        """La page d'accueil annonce le service ; elle ne prouve pas l'API."""
        response = await self.http.get(self.root, max_bytes=64 * 1024, follow_redirects=False)
        return str(response.json().get("version") or "")

    async def command(self, payload: dict, max_bytes: int = 64 * 1024) -> tuple[int, dict]:
        response = await self.http.post(
            self.endpoint, json_body=payload, max_bytes=max_bytes, follow_redirects=False
        )
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("réponse inattendue")
        return response.status, data

    async def request(self, url: str, max_timeout_ms: int) -> Reply:
        try:
            status, data = await asyncio.wait_for(
                self.command(
                    {
                        "cmd": "request.get",
                        "url": url,
                        "maxTimeout": max_timeout_ms,
                        "disableMedia": True,
                    },
                    RENDERED_BYTES,
                ),
                max_timeout_ms / 1000 + 5,
            )
        except TimeoutError:
            return Reply(RenderStatus.TIMEOUT, detail="service_sans_reponse")
        except FetchError as exc:
            late = "Timeout" in str(exc)
            return Reply(
                RenderStatus.TIMEOUT if late else RenderStatus.UNAVAILABLE,
                detail="service_sans_reponse" if late else "service_injoignable",
            )
        except (BlockedDestination, OSError):
            return Reply(RenderStatus.UNAVAILABLE, detail="service_injoignable")
        except ValueError:
            return Reply(RenderStatus.INVALID_RESPONSE, detail="reponse_illisible")
        message = str(data.get("message") or "")
        if data.get("status") == "error":
            if "Timeout after" in message:
                return Reply(RenderStatus.TIMEOUT, detail="delai_du_navigateur")
            if "has blocked this request" in message:
                return Reply(RenderStatus.FORBIDDEN, detail="bloque_par_le_site")
            return Reply(RenderStatus.ERROR, detail="page_non_chargee")
        solution = data.get("solution")
        if status != 200 or data.get("status") != "ok" or not isinstance(solution, dict):
            return Reply(RenderStatus.INVALID_RESPONSE, detail="contrat_non_respecte")
        final, html = solution.get("url"), solution.get("response")
        if not isinstance(final, str) or not isinstance(html, str):
            return Reply(RenderStatus.INVALID_RESPONSE, detail="contrat_non_respecte")
        return Reply(RenderStatus.OK, final, html, solved=SOLVED in message.lower())

    async def close(self) -> None:
        await self.http.close()


@dataclass
class _Usage:
    """Compteurs d'un fournisseur, en mémoire."""

    requests: int = 0
    rendered: int = 0
    errors: int = 0
    timeouts: int = 0
    total_ms: int = 0
    outcomes: Counter = field(default_factory=Counter)
    refusals: Counter = field(default_factory=Counter)
    last: dict[str, Any] | None = None


class RenderService:
    """Le rendu partagé : un service, une file, un coupe-circuit, et pour chaque
    instance de fournisseur un accès limité à ses domaines."""

    def __init__(
        self,
        backend: FlareSolverr | None = None,
        *,
        allowed_hosts: tuple[str, ...] = (),
        limiter: DomainLimiter | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self.backend = backend
        self.allowed_hosts = allowed_hosts  # restriction globale facultative
        self.limiter = limiter or DomainLimiter()
        self.breaker = breaker or CircuitBreaker(threshold=3, cooldown=60, max_cooldown=600)
        self._semaphore = asyncio.Semaphore(backend.concurrency if backend else 1)
        self.in_flight = 0
        self.waiting = 0
        self.usage: dict[str, _Usage] = {}
        self.last_check: dict[str, Any] | None = None

    @property
    def enabled(self) -> bool:
        return self.backend is not None

    def scoped(
        self, provider: str, policy: HostPolicy, allow_render: bool, http: SafeHttp
    ) -> ScopedRenderer:
        return ScopedRenderer(self, provider, policy, allow_render, http)

    def restriction_allows(self, host: str) -> bool:
        return not self.allowed_hosts or any(host_matches(host, d) for d in self.allowed_hosts)

    def domains(self, policy: HostPolicy) -> list[str]:
        """Ce qu'une instance peut réellement demander : ses domaines, réduits à
        la restriction globale quand il y en a une."""
        own = [d for d in policy.allowed_domains or ()] + sorted(policy.private_hosts)
        if not self.allowed_hosts:
            return list(dict.fromkeys(own))
        both = [d for d in own if self.restriction_allows(d)]
        both += [h for h in self.allowed_hosts if any(host_matches(h, d) for d in own)]
        return list(dict.fromkeys(both))

    def forget(self, provider: str) -> None:
        self.usage.pop(provider, None)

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
            "global_restriction": list(self.allowed_hosts),
            "requests": calls,
            "rendered": rendered,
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
                "requests": 0,
                "rendered": 0,
                "outcomes": {},
                "refusals": {},
                "last": None,
            }
        usage = self.usage.get(scoped.provider) or _Usage()
        return {
            "allow_render": scoped.allow_render,
            "active": scoped.available(),
            "domains": self.domains(scoped.policy) if scoped.allow_render else [],
            "requests": usage.requests,
            "rendered": usage.rendered,
            "outcomes": dict(usage.outcomes),
            "refusals": dict(usage.refusals),
            "last": usage.last,
        }

    async def close(self) -> None:
        if self.backend is not None:
            await self.backend.close()

    # -- diagnostic -------------------------------------------------------

    async def self_test(self) -> dict[str, Any]:
        """Résolution, connexion, API, exécution réelle de JavaScript et retour
        du résultat, chacun à part. La page est fabriquée par le bridge et ne
        demande aucun accès à l'extérieur."""
        steps: list[dict[str, Any]] = []
        result: dict[str, Any] = {"ok": False, "steps": steps, "at": int(time.time())}

        def step(name: str, ok: bool, detail: str = "") -> bool:
            steps.append({"step": name, "ok": ok, "detail": detail})
            return ok

        backend = self.backend
        if backend is None:
            step("configuration", False, "FLARESOLVERR_ENABLED=false")
        else:
            await self._self_test(backend, step)
        result["ok"] = bool(steps) and all(s["ok"] for s in steps)
        self.last_check = {"ok": result["ok"], "at": result["at"]}
        return result

    async def _self_test(self, backend: FlareSolverr, step) -> None:
        try:
            await asyncio.wait_for(resolve_host(backend.host, backend.port), 5)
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
            status, data = await asyncio.wait_for(backend.command({"cmd": "sessions.list"}), 10)
            compatible = (
                status == 200
                and data.get("status") == "ok"
                and isinstance(data.get("sessions"), list)
            )
            version = str(data.get("version") or "")
        except (FetchError, BlockedDestination, OSError, ValueError, TimeoutError):
            compatible, version = False, ""
        if not step(
            "api", compatible, f"version {version}" if compatible else "contrat /v1 absent"
        ):
            return
        # Le jeton n'existe qu'après exécution du script : l'adresse contient
        # ses deux moitiés séparées.
        left, right = secrets.token_hex(4), secrets.token_hex(4)
        page = (
            "<title>ddl</title><div id=r></div><script>document.getElementById('r')"
            f".textContent='{left}'+'-'+'{right}'</script>"
        )
        url = "data:text/html," + quote(page)
        async with self._semaphore:
            reply = await backend.request(url, backend.timeout_ms)
        if not step("rendu", reply.status is RenderStatus.OK, reply.detail):
            return
        step(
            "javascript",
            f">{left}-{right}<" in reply.html,
            "script exécuté" if f">{left}-{right}<" in reply.html else "script non exécuté",
        )


class ScopedRenderer:
    """L'accès au rendu d'une instance de fournisseur."""

    def __init__(
        self,
        service: RenderService,
        provider: str,
        policy: HostPolicy,
        allow_render: bool,
        http: SafeHttp,
    ) -> None:
        self.service = service
        self.provider = provider
        self.policy = policy
        self.allow_render = allow_render
        self.http = http
        self.revoked = False  # instance retirée ou remplacée

    def revoke(self) -> None:
        self.revoked = True

    def available(self) -> bool:
        return self.service.enabled and self.allow_render and not self.revoked

    def allows(self, url: str) -> bool:
        if not self.available():
            return False
        try:
            host = self.policy.check_url(url)
        except BlockedDestination:
            return False
        return self.service.restriction_allows(host)

    async def render(self, url: str, *, probe: Fetched | None = None) -> RenderResult:
        usage = self.service.usage.setdefault(self.provider, _Usage())
        usage.requests += 1
        trace = _TRACE.get()
        key = url
        started = time.monotonic()
        if trace is not None:
            trace.active += 1
        try:
            result = await self._render(url, probe, trace.deadline if trace else None)
        except asyncio.CancelledError:
            if trace is not None:
                trace.interrupted = True
                trace.outcomes[key] = RenderStatus.TIMEOUT
            usage.timeouts += 1
            usage.outcomes[RenderStatus.TIMEOUT.value] += 1
            raise
        finally:
            if trace is not None:
                trace.active -= 1
        elapsed = int((time.monotonic() - started) * 1000)
        if trace is not None:
            trace.outcomes[key] = result.status
        usage.outcomes[result.status.value] += 1
        if result.status is RenderStatus.OK:
            usage.rendered += 1
            usage.total_ms += elapsed
        elif result.status in (RenderStatus.DISABLED, RenderStatus.NOT_ALLOWED):
            usage.refusals[result.detail] += 1
        elif result.status is RenderStatus.TIMEOUT:
            usage.timeouts += 1
        else:
            usage.errors += 1
        usage.last = {
            "status": result.status.value,
            "detail": result.detail,
            "host": _host(url),
            "duration_ms": elapsed,
            "at": int(time.time()),
        }
        if not result.ok:
            log.info("rendu pour %s : %s (%s)", self.provider, result.status, result.detail)
        return result

    async def _render(
        self, url: str, probe: Fetched | None, deadline: float | None
    ) -> RenderResult:
        if refused := self._refusal(url):
            return refused
        host = _host(url)
        try:
            # Au moins les destinations internes non déclarées par l'instance.
            HostPolicy(None, self.policy.private_hosts).check_ips(
                host, await resolve_host(host, urlsplit(url).port or 443)
            )
        except BlockedDestination:
            return RenderResult(RenderStatus.NOT_ALLOWED, detail="adresse_interdite")
        except OSError:
            return RenderResult(RenderStatus.ERROR, detail="nom_introuvable")
        try:
            self.service.limiter.check(host)
            if probe is None:
                probe = await self.http.get(url, max_bytes=PAGE_BYTES, truncate=True)
                url = probe.url
        except RateLimited:
            return RenderResult(RenderStatus.RATE_LIMITED, detail="limite_de_debit")
        except BlockedDestination:
            return RenderResult(RenderStatus.NOT_ALLOWED, detail="redirection_interdite")
        except FetchError:
            return RenderResult(RenderStatus.ERROR, detail="page_injoignable")
        if refused := _direct_refusal(probe) or self._refusal(url):
            return refused
        return await self._browse(url, deadline)

    def _refusal(self, url: str) -> RenderResult | None:
        if self.revoked:
            return RenderResult(RenderStatus.DISABLED, detail="configuration_rechargee")
        if not self.service.enabled:
            return RenderResult(RenderStatus.DISABLED, detail="rendu_desactive")
        if not self.allow_render:
            return RenderResult(RenderStatus.DISABLED, detail="allow_render_absent")
        try:
            host = self.policy.check_url(url)
        except BlockedDestination:
            return RenderResult(RenderStatus.NOT_ALLOWED, detail="domaine_du_fournisseur")
        backend = self.service.backend
        if backend is not None and _address(url) == (backend.host, backend.port):
            return RenderResult(RenderStatus.NOT_ALLOWED, detail="adresse_du_service")
        if not self.service.restriction_allows(host):
            return RenderResult(RenderStatus.NOT_ALLOWED, detail="restriction_globale")
        return None

    async def _browse(self, url: str, deadline: float | None) -> RenderResult:
        service = self.service
        backend = service.backend
        if backend is None:  # pragma: no cover - déjà refusé
            return RenderResult(RenderStatus.DISABLED, detail="rendu_desactive")
        ticket = service.breaker.acquire(CIRCUIT)
        if ticket is None:
            return RenderResult(RenderStatus.UNAVAILABLE, detail="service_suspendu")
        judged = False
        try:
            left = _remaining(deadline)
            service.waiting += 1
            try:
                await asyncio.wait_for(service._semaphore.acquire(), left)
            except TimeoutError:
                return RenderResult(RenderStatus.TIMEOUT, detail="file_d_attente")
            finally:
                service.waiting -= 1
            service.in_flight += 1
            try:
                left = _remaining(deadline)
                budget = backend.timeout_ms
                if left is not None:
                    budget = min(budget, int((left - MARGIN_SECONDS) * 1000))
                if budget < MIN_RENDER_SECONDS * 1000:
                    return RenderResult(RenderStatus.TIMEOUT, detail="delai_restant_insuffisant")
                reply = await backend.request(url, budget)
            finally:
                service.in_flight -= 1
                service._semaphore.release()
            judged = True
            _judge(service.breaker, ticket, reply, shortened=budget < backend.timeout_ms)
        finally:
            if not judged:
                service.breaker.release(CIRCUIT, ticket)
        return self._accept(reply)

    def _accept(self, reply: Reply) -> RenderResult:
        """Ce qui revient du navigateur repasse les contrôles."""
        if reply.status is not RenderStatus.OK:
            return RenderResult(reply.status, detail=reply.detail)
        if reply.solved:
            return RenderResult(RenderStatus.INTERACTION_REQUIRED, detail="defi_automatique_ecarte")
        if refused := self._refusal(reply.url):
            return RenderResult(refused.status, detail=f"apres_redirection_{refused.detail}")
        if challenge_page(200, {}, reply.html):
            return RenderResult(RenderStatus.INTERACTION_REQUIRED, detail="verification_humaine")
        return RenderResult(RenderStatus.OK, reply.url, reply.html)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _address(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    return _host(url).rstrip("."), parts.port or (443 if parts.scheme == "https" else 80)


def _remaining(deadline: float | None) -> float | None:
    return None if deadline is None else max(0.0, deadline - time.monotonic())


def _direct_refusal(probe: Fetched) -> RenderResult | None:
    """Ce que la réponse HTTP directe interdit de confier au navigateur."""
    html = probe.body[:PAGE_BYTES].decode("utf-8", errors="replace")
    if challenge_page(probe.status, probe.headers, html):
        return RenderResult(RenderStatus.INTERACTION_REQUIRED, detail="verification_humaine")
    status = probe.status
    if status == 401:
        return RenderResult(RenderStatus.AUTH_REQUIRED, detail="http_401")
    if status == 403:
        return RenderResult(RenderStatus.FORBIDDEN, detail="http_403")
    if status == 429:
        return RenderResult(RenderStatus.RATE_LIMITED, detail="http_429")
    if status >= 400:
        return RenderResult(RenderStatus.ERROR, detail=f"http_{status}")
    return None


def _judge(breaker: CircuitBreaker, ticket: Ticket, reply: Reply, *, shortened: bool) -> None:
    if reply.status not in _SERVICE_FAILURES:
        breaker.success(CIRCUIT, ticket)
    elif reply.status is RenderStatus.TIMEOUT and shortened:
        breaker.release(CIRCUIT, ticket)  # notre échéance, pas une panne du service
    else:
        breaker.failure(CIRCUIT, reply.status.value, ticket=ticket)


def renderer_from(settings, limiter: DomainLimiter) -> RenderService:
    """``settings`` : ``ddl_bridge.config.Settings``."""
    backend = None
    if settings.flaresolverr_enabled and settings.flaresolverr_url:
        backend = FlareSolverr(
            settings.flaresolverr_url,
            timeout_ms=settings.flaresolverr_timeout_ms,
            concurrency=settings.flaresolverr_max_concurrency,
        )
    return RenderService(
        backend, allowed_hosts=settings.flaresolverr_allowed_hosts, limiter=limiter
    )
