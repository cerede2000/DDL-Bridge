"""Rendu JavaScript par une instance FlareSolverr, propre au bridge ou partagée.

Règles, pour le noyau comme pour les fournisseurs :

- le navigateur ne sert qu'à exécuter JavaScript sur une page HTML publique,
  obtenue en 200 par un GET anonyme. Une vérification humaine, un 401, un 403 ou
  un 429 ne lui sont pas confiés, et un défi que FlareSolverr aurait résolu de
  lui-même est écarté ;
- aucun cookie, en-tête ou secret n'est transmis, aucune session n'est créée ;
- tout son trafic passe par le filtre du bridge (``render_proxy``), qui
  n'accepte que les domaines de l'instance demandeuse, éventuellement
  restreints par ``FLARESOLVERR_ALLOWED_HOSTS``. Un rendu dont la page n'est
  pas passée par le filtre est jeté.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import socket
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from ddl_bridge.net import safety
from ddl_bridge.net.http import (
    DomainLimiter,
    Fetched,
    FetchError,
    RateLimited,
    ResponseTooLarge,
    SafeHttp,
    parse_retry_after,
    queued_time,
)
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, host_matches
from ddl_bridge.resolve.pages import challenge_page, has_password_field, only_test_turnstile
from ddl_bridge.resolve.render_proxy import CHECK_HOST, Lease, RenderProxy
from ddl_bridge.sdk.rendering import RenderCapability, RenderFailure, RenderResult
from ddl_bridge.search.health import CircuitBreaker, Ticket

log = logging.getLogger("ddl_bridge.renderer")

MAX_HTML = 512 * 1024  # DOM rendu remis au plugin
MAX_ENVELOPE = 2 * 1024 * 1024  # réponse de FlareSolverr
MIN_RENDER_SECONDS = 1.0  # en dessous, ne pas lancer un navigateur pour rien
# Entre le délai donné au navigateur et l'échéance de l'appelant : FlareSolverr
# doit pouvoir dire qu'il a dépassé, et le bridge conclure avant d'être annulé.
MARGIN_SECONDS = 1.0
GRACE_SECONDS = 0.7  # attente de la réponse au-delà du délai du navigateur
CIRCUIT = "flaresolverr"
SOLVED = "challenge solved"  # message de FlareSolverr quand il a passé un défi
PAUSE_AFTER_429 = 30
HTML_TYPES = ("text/html", "application/xhtml+xml")
_NOT_THE_SOURCE = frozenset({"session_non_transmise", "page_trop_volumineuse", "pas_du_html"})
# Ce que Chromium demande de lui-même : refusé comme le reste, mais sans
# intérêt dans le diagnostic d'un fournisseur.
_BROWSER_OWN_HOSTS = frozenset(
    {
        "accounts.google.com",
        "clients2.google.com",
        "clientservices.googleapis.com",
        "content-autofill.googleapis.com",
        "optimizationguide-pa.googleapis.com",
        "safebrowsing.googleapis.com",
        "translate.googleapis.com",
        "update.googleapis.com",
        "www.google.com",
    }
)
# Un paramètre qui ressemble à un secret ne part pas vers le navigateur.
_SECRET_PARAMETER = re.compile(
    r"(^|[_-])(token|session|sessionid|sid|auth|authorization|apikey|api_key|passkey|"
    r"password|passwd|pwd|secret|jwt|signature|sig|ticket|jsessionid|phpsessid|"
    r"aspsessionid[a-z]*)($|[_-])|^key$",
    re.IGNORECASE,
)
# Services de vérification humaine : le navigateur ne les charge que pour une
# instance de recette à clés d'essai. Sans eux, aucun défi réel n'est résolu.
CHALLENGE_HOSTS = (
    "challenges.cloudflare.com",
    "hcaptcha.com",
    "recaptcha.net",
    "arkoselabs.com",
    "funcaptcha.com",
    "geetest.com",
    "captcha-delivery.com",
)
# Après une vérification humaine demandée au navigateur, l'hôte n'est plus
# présenté au service de rendu pendant ce délai.
VERIFICATION_PAUSE = 600.0
# Le même dans un paramètre de chemin (``/page;jsessionid=…``).
_SECRET_PATH = re.compile(r";(jsessionid|phpsessid|sid)=", re.IGNORECASE)


@dataclass(frozen=True)
class RenderRules:
    """La politique de rendu d'une instance (``providers.yaml``). Vide : tout ce
    que les domaines de l'instance permettent, comme avant."""

    pages: tuple[str, ...] = ()  # « https://hôte/chemin » ou préfixe finissant par « / »
    wait_seconds: int = 0  # attente du navigateur après le chargement
    turnstile_test: bool = False  # tolérer les widgets à clé d'essai Cloudflare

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
    "filtre_non_traverse": RenderFailure.UNSAFE_EGRESS,
    "filtre_indisponible": RenderFailure.UNSAFE_EGRESS,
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
    solved: bool = False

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
        try:
            data = response.json()
        except ValueError:
            if response.status == 200:
                raise
            data = {}  # une erreur sans corps lisible : le statut suffit
        if not isinstance(data, dict):
            raise ValueError("réponse inattendue")
        return response.status, data

    async def request(
        self, url: str, max_timeout_ms: int, grace: float = 5.0, proxy: str = "", wait: int = 0
    ) -> Outcome:
        payload: dict[str, Any] = {
            "cmd": "request.get",
            "url": url,
            "maxTimeout": max_timeout_ms,
            "disableMedia": True,
        }
        if proxy:
            payload["proxy"] = {"url": proxy}
        if wait:
            payload["waitInSeconds"] = wait  # compris dans maxTimeout
        try:
            status, data = await asyncio.wait_for(
                self.command(payload, MAX_ENVELOPE), max_timeout_ms / 1000 + grace
            )
        except TimeoutError:
            return Outcome(Verdict.TIMEOUT, "service_sans_reponse")
        except ResponseTooLarge:  # la page, pas le service
            return Outcome(Verdict.ERROR, "page_trop_volumineuse", truncated=True)
        except FetchError as exc:
            if "Timeout" in str(exc):
                return Outcome(Verdict.TIMEOUT, "service_sans_reponse")
            return Outcome(Verdict.UNAVAILABLE, "service_injoignable")
        except (BlockedDestination, OSError):
            return Outcome(Verdict.UNAVAILABLE, "service_injoignable")
        except ValueError:
            return Outcome(Verdict.INVALID_RESPONSE, "reponse_illisible")
        message = str(data.get("message") or "")
        if data.get("status") == "error":
            if "Timeout after" in message:
                return Outcome(Verdict.TIMEOUT, "delai_du_navigateur")
            if "has blocked this request" in message:
                return Outcome(Verdict.FORBIDDEN, "bloque_par_le_site", status=403)
            return Outcome(Verdict.ERROR, "page_non_chargee")
        if status >= 400:
            return Outcome(Verdict.UNAVAILABLE, "service_en_erreur")
        solution = data.get("solution")
        if status != 200 or data.get("status") != "ok" or not isinstance(solution, dict):
            return Outcome(Verdict.INVALID_RESPONSE, "contrat_non_respecte")
        final, html = solution.get("url"), solution.get("response")
        if not isinstance(final, str) or not isinstance(html, str):
            return Outcome(Verdict.INVALID_RESPONSE, "contrat_non_respecte")
        seen = solution.get("status")
        seen = seen if type(seen) is int and 100 <= seen <= 599 else None
        return Outcome(
            Verdict.OK, url=final, html=html, status=seen, solved=SOLVED in message.lower()
        )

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
    """Le rendu partagé : un service, une file, un coupe-circuit, un filtre, et
    pour chaque instance de fournisseur un accès limité à ses domaines."""

    def __init__(
        self,
        backend: FlareSolverr | None = None,
        *,
        allowed_hosts: tuple[str, ...] = (),
        limiter: DomainLimiter | None = None,
        breaker: CircuitBreaker | None = None,
        proxy_host: str = "",
    ) -> None:
        self.backend = backend
        self.allowed_hosts = allowed_hosts  # restriction globale facultative
        self.limiter = limiter or DomainLimiter()
        self.breaker = breaker or CircuitBreaker(threshold=3, cooldown=60, max_cooldown=600)
        lanes = backend.concurrency if backend else 1
        self._lanes: asyncio.Queue[int] = asyncio.Queue()
        for lane in range(lanes):
            self._lanes.put_nowait(lane)
        self.proxy = RenderProxy(proxy_host)
        self._pending: set[asyncio.Task] = set()
        self.in_flight = 0
        self.waiting = 0
        self.usage: dict[str, _Usage] = {}
        self.verifications: dict[tuple[str, str], float] = {}  # (instance, hôte) → fin
        self.last_check: dict[str, Any] | None = None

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
            "global_restriction": list(self.allowed_hosts),
            "filter": self.proxy.address,
            "filter_refused_peer": self.proxy.refused_peer,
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
                "pages": 0,
                "turnstile_test": False,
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
            "pages": len(scoped.rules.pages),  # jamais les adresses elles-mêmes
            "turnstile_test": scoped.rules.turnstile_test,
            "requests": usage.requests,
            "rendered": usage.rendered,
            "outcomes": dict(usage.outcomes),
            "refusals": dict(usage.refusals),
            "last": usage.last,
        }

    async def close(self) -> None:
        # D'abord couper le réseau des navigateurs, puis abandonner les demandes :
        # l'arrêt du conteneur n'attend pas un rendu.
        await self.proxy.close()
        pending = list(self._pending)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if self.backend is not None:
            await self.backend.close()

    # -- une voie de rendu ----------------------------------------------

    async def take_lane(self, timeout: float | None) -> int:
        self.waiting += 1
        try:
            return await asyncio.wait_for(self._lanes.get(), timeout)
        finally:
            self.waiting -= 1

    def free_lane(self, lane: int) -> None:
        self._lanes.put_nowait(lane)

    async def through_filter(
        self, lane: int, lease: Lease, url: str, budget: int, grace: float, wait: int = 0
    ) -> Outcome:
        """Une demande à FlareSolverr, filtrée. La voie n'est rendue qu'à la fin
        de la demande : un appelant annulé n'arrête pas le navigateur distant,
        mais lui ferme aussitôt le réseau."""
        backend = self.backend
        if backend is None:  # pragma: no cover - déjà refusé
            self.free_lane(lane)
            return Outcome(Verdict.DISABLED, "rendu_desactive")
        try:
            proxy = await self.open_filter(lease)
        except (OSError, TimeoutError):
            self.free_lane(lane)
            return Outcome(Verdict.UNAVAILABLE, "filtre_indisponible")
        except BaseException:
            self.free_lane(lane)
            raise
        extra = {"wait": wait} if wait else {}
        task = asyncio.create_task(backend.request(url, budget, grace, proxy, **extra))
        self.in_flight += 1
        self._pending.add(task)

        def finished(done: asyncio.Task) -> None:
            self._pending.discard(done)
            self.in_flight -= 1
            self.proxy.release(lease)
            self.free_lane(lane)
            if not done.cancelled():
                done.exception()  # collecte une demande abandonnée

        task.add_done_callback(finished)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if task.cancelled() and current is not None and not current.cancelling():
                return Outcome(Verdict.UNAVAILABLE, "arret_du_bridge")
            self.proxy.release(lease)
            raise

    async def open_filter(self, lease: Lease) -> str:
        """L'adresse du filtre à donner à FlareSolverr pour ce rendu."""
        backend = self.backend
        assert backend is not None
        addresses = await asyncio.wait_for(safety.resolve_host(backend.host, backend.port), 5)
        lease.peers = frozenset(addresses)
        lease.refused_port = (backend.host.lower(), backend.port)
        # Le filtre écoute en IPv4 : annoncer l'adresse de cette famille.
        peer = min(addresses, key=lambda address: ":" in address)
        host = self.proxy.host or await asyncio.to_thread(_local_address, peer, backend.port)
        return self.proxy.url(host, await self.proxy.open(lease))

    # -- diagnostic -------------------------------------------------------

    async def self_test(self) -> dict[str, Any]:
        """Résolution, connexion, API, passage par le filtre, exécution réelle
        de JavaScript et retour du résultat, chacun à part. La page est fabriquée
        par le bridge et ne demande aucun accès à l'extérieur."""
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
        # Le jeton n'existe qu'après exécution du script : la page contient ses
        # deux moitiés séparées.
        left, right = secrets.token_hex(4), secrets.token_hex(4)
        page = (
            "<title>ddl</title><div id=r></div><script>document.getElementById('r')"
            f".textContent='{left}'+'-'+'{right}'</script>"
        )
        lease = Lease(allows=lambda host: False, check_page=page.encode())
        try:
            lane = await self.take_lane(backend.timeout_ms / 1000)
        except TimeoutError:
            step("rendu", False, "file_d_attente")
            return
        outcome = await self.through_filter(
            lane, lease, f"http://{CHECK_HOST}/", backend.timeout_ms, 5.0
        )
        if outcome.detail == "filtre_indisponible":
            step("filtre", False, "le filtre n'a pas pu ouvrir de port")
            return
        if CHECK_HOST not in lease.seen:
            refused = self.proxy.refused_peer
            detail = (
                f"connexion refusée depuis {refused}, qui n'est pas FlareSolverr"
                if refused
                else f"FlareSolverr n'a pas joint le filtre du bridge ({self.proxy.address})"
            )
            step("filtre", False, detail)
            return
        step("filtre", True, self.proxy.address)
        if not step("rendu", outcome.verdict is Verdict.OK, outcome.detail):
            return
        ran = f">{left}-{right}<" in outcome.html
        step("javascript", ran, "script exécuté" if ran else "script non exécuté")


@dataclass
class _Call:
    """Où en est un rendu, et à qui revient son échec."""

    browsing: bool = False
    service_fault: bool = False
    blocked: tuple[str, ...] = ()  # hôtes que le filtre a refusés


class ScopedRenderer:
    """L'accès au rendu d'une instance de fournisseur (``context.renderer``)."""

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
        """Configuration et DNS ; FlareSolverr n'est pas contacté."""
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
            "blocked_hosts": list(call.blocked),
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
        if refused := self._direct(source):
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
        return await self._browse(source, trace, call)

    def _challenge(self, status: int, headers, html: str) -> bool:
        """Une vérification humaine, hors widget d'essai quand l'instance le permet."""
        if self.rules.turnstile_test and only_test_turnstile(status, headers, html):
            return False
        return challenge_page(status, headers, html)

    def _direct(self, source: Fetched) -> Outcome | None:
        html = source.body[:MAX_HTML].decode("utf-8", errors="replace")
        if self._challenge(source.status, source.headers, html):
            return Outcome(Verdict.INTERACTION_REQUIRED, "verification_humaine")
        if refused := _direct_refusal(source):
            return refused
        # Des pages désignées une à une ne sont pas des pages de connexion.
        if self.rules.pages and has_password_field(html):
            return Outcome(Verdict.AUTH_REQUIRED, "formulaire_de_connexion")
        return None

    def _refusal(self, url: str) -> Outcome | None:
        if self.revoked:
            return Outcome(Verdict.DISABLED, "configuration_rechargee")
        if not self.allow_render:
            return Outcome(Verdict.DISABLED, "allow_render_absent")
        if not self.service.enabled:
            return Outcome(Verdict.DISABLED, "rendu_desactive")
        try:
            host = self.policy.check_url(url)
            parts = urlsplit(url)
            port = parts.port
        except (BlockedDestination, ValueError):
            return Outcome(Verdict.NOT_ALLOWED, "domaine_du_fournisseur")
        backend = self.service.backend
        if backend is not None and _address(url) == (backend.host, backend.port):
            return Outcome(Verdict.NOT_ALLOWED, "adresse_du_service")
        if not self.service.restriction_allows(host):
            return Outcome(Verdict.NOT_ALLOWED, "restriction_globale")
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
        if not self.rules.eligible(url):
            return Outcome(Verdict.NOT_ALLOWED, "page_non_eligible")
        return None

    def _filter_allows(self, host: str) -> bool:
        """Toute demande du navigateur, page comme sous-ressource."""
        literal = f"[{host}]" if ":" in host else host
        try:
            checked = self.policy.check_url(f"http://{literal}/")
        except (BlockedDestination, ValueError):
            return False
        if not self.rules.turnstile_test and any(host_matches(checked, d) for d in CHALLENGE_HOSTS):
            return False
        return not self.revoked and self.service.restriction_allows(checked)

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

    async def _browse(self, source: Fetched, trace: RenderTrace | None, call: _Call) -> Outcome:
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
        # Le temps passé chez le service de rendu n'est pas imputé à la source.
        clock = queued_time.get()
        token = queued_time.set(None)
        if clock is not None:
            clock.enter()
        try:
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
            target = urlsplit(url).port
            lease = Lease(
                allows=self._filter_allows,
                private_hosts=self.policy.private_hosts,
                ports=frozenset({80, 443, target or 80}),
                page_ok=self.rules.eligible if self.rules.pages else None,
            )
            outcome = await service.through_filter(lane, lease, url, budget, grace, wait)
            # La page a voulu charger un service de vérification : elle en
            # demande une, même si ce qui revient a l'air complet.
            asked = any(
                host_matches(denied, service_host)
                for denied in lease.denied
                for service_host in CHALLENGE_HOSTS
            )
            if asked and not self.rules.turnstile_test:
                outcome = Outcome(Verdict.INTERACTION_REQUIRED, "verification_humaine")
            call.blocked = tuple(sorted(set(lease.denied) - _BROWSER_OWN_HOSTS))[:8]
            outcome = _through_the_filter(_host(url), lease, outcome)
            if lease.offpage:  # la page a mené le navigateur ailleurs
                outcome = Outcome(Verdict.NOT_ALLOWED, "navigation_hors_pages")
            judged = True
            _judge(service.breaker, ticket, outcome, loaded=_host(url) in lease.seen)
        finally:
            if clock is not None:
                clock.leave()
            queued_time.reset(token)
            if not judged:
                service.breaker.release(CIRCUIT, ticket)
        accepted = await self._accept(source, outcome, lease, call)
        if accepted.verdict is Verdict.INTERACTION_REQUIRED:
            self.service.verifications[(self.provider, _host(url))] = (
                time.monotonic() + VERIFICATION_PAUSE
            )
        return accepted

    async def _accept(
        self, source: Fetched, outcome: Outcome, lease: Lease, call: _Call
    ) -> Outcome:
        """Ce qui revient du navigateur repasse les contrôles."""
        url = source.url
        if outcome.verdict is not Verdict.OK:
            call.service_fault = outcome.verdict not in (
                Verdict.FORBIDDEN,
                Verdict.INTERACTION_REQUIRED,
            )
            return outcome
        if outcome.solved:
            return Outcome(Verdict.INTERACTION_REQUIRED, "defi_automatique_ecarte")
        refused = self._refusal(outcome.url) or await self._address_refusal(outcome.url)
        if refused is None and _host(outcome.url) in lease.denied:
            refused = Outcome(Verdict.NOT_ALLOWED, "adresse_interdite")
        if refused:
            call.service_fault = True
            return Outcome(
                refused.verdict, f"apres_redirection_{refused.detail}", status=outcome.status
            )
        if _host(outcome.url) not in lease.seen:
            # Chromium ne passe par aucun proxy vers la boucle locale : ce qui
            # n'est pas passé par le filtre n'est pas rendu au plugin.
            call.service_fault = True
            return Outcome(Verdict.UNAVAILABLE, "filtre_non_traverse", status=outcome.status)
        status = outcome.status
        if status == 429:
            self.service.limiter.pause(_host(url), PAUSE_AFTER_429)
            return Outcome(Verdict.RATE_LIMITED, "http_429", status=status)
        if status is not None and status != 200:
            return Outcome(Verdict.ERROR, f"http_{status}", status=status)
        html = outcome.html
        if len(html.encode("utf-8", errors="replace")) > MAX_HTML:
            call.service_fault = True
            return Outcome(Verdict.ERROR, "page_trop_volumineuse", status=status, truncated=True)
        if self._challenge(200, {}, html):
            return Outcome(Verdict.INTERACTION_REQUIRED, "verification_humaine", status=status)
        moved = urlsplit(outcome.url).path != urlsplit(url).path
        if moved and has_password_field(html) and not has_password_field(source.text()):
            # Le navigateur n'a pas de session : la page de connexion n'est pas
            # une réponse, et ce n'est pas un refus opposé au fournisseur.
            call.service_fault = True
            return Outcome(Verdict.AUTH_REQUIRED, "session_non_transmise", status=status)
        if not html:
            call.service_fault = True
            return Outcome(Verdict.INVALID_RESPONSE, "page_vide", status=status)
        return outcome


def _through_the_filter(host: str, lease: Lease, outcome: Outcome) -> Outcome:
    """Le navigateur a-t-il bien demandé la page au filtre, et qu'en a-t-il été ?"""
    loaded = outcome.verdict in (Verdict.OK, Verdict.FORBIDDEN) or (
        outcome.detail == "page_non_chargee"
    )
    if loaded and host not in lease.seen:
        return Outcome(Verdict.UNAVAILABLE, "filtre_non_traverse")
    if host in lease.denied and outcome.verdict is not Verdict.OK:
        return Outcome(Verdict.NOT_ALLOWED, "adresse_interdite")
    return outcome


def _local_address(peer: str, port: int) -> str:
    """L'adresse du bridge sur la route qui mène à FlareSolverr (rien n'est émis)."""
    family = socket.AF_INET6 if ":" in peer else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        probe.connect((peer, port))
        return str(probe.getsockname()[0])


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


def _judge(breaker: CircuitBreaker, ticket: Ticket, outcome: Outcome, *, loaded: bool) -> None:
    """Le service répond-il ? Une page qu'il n'a pas su charger ne dit ni oui ni
    non. Son silence est une panne, sauf si son navigateur avait demandé la page
    (``loaded``) : c'est alors elle qui ne finit pas.
    """
    if outcome.verdict in (Verdict.ERROR, Verdict.NOT_ALLOWED) or (
        outcome.detail == "delai_du_navigateur"
        or (outcome.detail == "service_sans_reponse" and loaded)
    ):
        breaker.release(CIRCUIT, ticket)
    elif outcome.verdict in _SERVICE_FAILURES:
        breaker.failure(CIRCUIT, outcome.verdict.value, ticket=ticket)
    else:
        breaker.success(CIRCUIT, ticket)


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
        backend,
        allowed_hosts=settings.flaresolverr_allowed_hosts,
        limiter=limiter,
        proxy_host=settings.flaresolverr_proxy_host,
    )
