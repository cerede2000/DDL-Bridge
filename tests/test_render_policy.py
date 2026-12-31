"""Politique de rendu d'une instance : pages désignées, attente, vérifications
passées par le solver (turnsolver)."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from ddl_bridge.net import safety
from ddl_bridge.net.http import DomainLimiter, Fetched
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.providers.registry import ProviderRegistry
from ddl_bridge.resolve.renderer import RenderRules, RenderService
from ddl_bridge.sdk import RenderFailure, SolverError, TurnsolverResponse

PAGE = "https://recette.example/inter/a"
RULES = RenderRules(("https://recette.example/inter/",))

WIDGET = '<div class="cf-turnstile" data-sitekey="0x4AAAAAAAabcdef"></div>'
INTERSTITIAL = "<title>Just a moment...</title>"


class Solver:
    """Double du client turnsolver : une réponse ``/v1`` choisie par l'essai."""

    host, port, timeout_ms, concurrency = "solver.example", 8191, 20000, 1

    def __init__(
        self,
        html: str = "<p>rendu</p>",
        *,
        final: str = "",
        status: int = 200,
        executed: bool = True,
        error: str = "",
    ) -> None:
        self.html, self.final, self.status = html, final, status
        self.executed, self.error = executed, error
        self.calls: list[tuple[str, dict]] = []

    async def request_get(self, url, **options):
        self.calls.append((url, options))
        if self.error:
            raise SolverError(self.error)
        return TurnsolverResponse(
            url=self.final or url,
            status=self.status,
            html=self.html,
            challenge_solved=self.executed,
        )

    async def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    async def resolve(*args):
        return ["93.184.216.34"]

    monkeypatch.setattr(safety, "resolve_host", resolve)


@pytest.fixture
async def renderers():
    services: list[RenderService] = []

    def build(rules: RenderRules, solver: Solver | None = None):
        solver = solver or Solver()
        service = RenderService(solver, limiter=DomainLimiter())
        services.append(service)
        policy = HostPolicy(("recette.example",))
        return service.scoped("recette", policy, True, rules), solver

    yield build
    for service in services:
        await service.close()


def fetched(
    url: str = PAGE,
    html: str = "<div id='shell'></div>",
    status: int = 200,
    anonymous: bool = True,
) -> Fetched:
    return Fetched(
        status,
        url,
        httpx.Headers({"content-type": "text/html"}),
        html.encode(),
        anonymous_get=anonymous,
    )


@pytest.mark.parametrize(
    ("url", "eligible"),
    [
        ("https://recette.example/inter/a", True),
        ("https://recette.example/inter/a?edition=12", True),
        ("https://RECETTE.example:443/inter/a", True),
        ("https://recette.example/inter", False),
        ("https://recette.example/interne", False),
        ("https://recette.example/autre/inter/a", False),
        ("http://recette.example/inter/a", False),
        ("https://recette.example:8443/inter/a", False),
        ("https://autre.example/inter/a", False),
        ("https://recette.example/inter/../compte", False),
        ("https://recette.example/inter/%2e%2e/compte", False),
        ("https://recette.example/inter/..%2fcompte", False),
        ("https://recette.example/inter/a%5cb", False),
    ],
)
def test_only_the_designated_pages(url, eligible):
    assert RULES.eligible(url) is eligible


@pytest.mark.parametrize("path", ["..;/compte", "%2e%2e;x/compte", "%252e%252e/compte", "a/.;/b"])
def test_disguised_dot_segments_do_not_leave_a_prefix(path):
    rules = RenderRules(("https://recette.example/inter/",))
    assert not rules.eligible(f"https://recette.example/inter/{path}")


def test_status_counts_the_pages_without_showing_them(renderers):
    renderer, _ = renderers(RULES)
    status = renderer.service.provider_status(renderer)
    assert status["pages"] == len(RULES.pages)
    assert not any(page in str(status) for page in RULES.pages)


def test_an_exact_page_is_not_a_prefix():
    rules = RenderRules(("https://recette.example/page",))
    assert rules.eligible("https://recette.example/page")
    assert not rules.eligible("https://recette.example/page/autre")
    assert RenderRules().eligible("https://ailleurs.example/x")


async def test_a_page_outside_the_rules_is_not_sent_to_the_solver(renderers):
    renderer, solver = renderers(RULES)
    other = "https://recette.example/compte"
    assert (await renderer.capability(PAGE)).allowed
    assert (await renderer.capability(other)).reason is RenderFailure.DESTINATION_DENIED
    result = await renderer.render(fetched(other))
    assert result.failure is RenderFailure.DESTINATION_DENIED
    assert not solver.calls


async def test_a_redirect_out_of_the_designated_pages_is_dropped(renderers):
    renderer, solver = renderers(RULES, Solver(final="https://recette.example/compte"))
    result = await renderer.render(fetched())
    assert result.failure is RenderFailure.DESTINATION_DENIED
    assert not result.content and solver.calls


async def test_a_login_form_is_not_a_designated_page(renderers):
    renderer, solver = renderers(RULES)
    result = await renderer.render(fetched(html='<form><input type="password"></form>'))
    assert result.failure is RenderFailure.AUTHENTICATION_REQUIRED
    assert not solver.calls
    # Sans pages désignées, le comportement d'avant : un encart de connexion sur
    # une page publique ne bloque rien.
    renderer, _ = renderers(RenderRules())
    assert (await renderer.render(fetched(html='<input type="password">'))).ok


async def test_the_wait_and_the_execution_are_asked_to_the_solver(renderers):
    renderer, solver = renderers(RenderRules(RULES.pages, wait_seconds=3))
    assert (await renderer.render(fetched())).ok
    assert solver.calls[0][1]["wait_seconds"] == 3
    assert solver.calls[0][1]["force_browser"] is True
    renderer, solver = renderers(RULES)
    await renderer.render(fetched())
    assert solver.calls[0][1]["wait_seconds"] == 0
    assert set(solver.calls[0][1]) == {"max_timeout_ms", "grace", "wait_seconds", "force_browser"}


@pytest.mark.parametrize(
    "source",
    [
        fetched(html=WIDGET, status=403),
        fetched(html=INTERSTITIAL),
        fetched(html=INTERSTITIAL, status=503, anonymous=False),
    ],
)
async def test_a_challenged_page_goes_to_the_solver(renderers, source):
    renderer, solver = renderers(RULES)
    result = await renderer.render(source)
    assert result.ok and solver.calls


@pytest.mark.parametrize(
    ("status", "failure"),
    [(401, RenderFailure.AUTHENTICATION_REQUIRED), (429, RenderFailure.RATE_LIMITED)],
)
async def test_a_login_or_a_quota_is_not_a_challenge(renderers, status, failure):
    renderer, solver = renderers(RULES)
    result = await renderer.render(fetched(html=INTERSTITIAL, status=status))
    assert result.failure is failure
    assert not solver.calls


async def test_a_challenged_post_is_never_replayed_as_a_get(renderers):
    renderer, solver = renderers(RULES)
    source = replace(fetched(html=INTERSTITIAL, status=503, anonymous=False), method="POST")
    result = await renderer.render(source)
    assert result.failure is RenderFailure.HUMAN_VERIFICATION and not result.content
    assert not solver.calls
    assert (await renderer.render(fetched())).ok  # aucune mise à l'écart de l'hôte


async def test_a_widget_in_a_content_page_is_not_sent_to_the_solver(renderers):
    """turnsolver ne passe que les écrans de vérification : le plugin demande un
    jeton. Aucune mise à l'écart de l'hôte pour autant."""
    renderer, solver = renderers(RULES)
    result = await renderer.render(fetched(html=WIDGET))
    assert result.failure is RenderFailure.HUMAN_VERIFICATION
    assert not solver.calls
    assert (await renderer.render(fetched())).ok


async def test_a_solved_widget_may_stay_on_the_executed_page(renderers):
    renderer, _ = renderers(RULES, Solver(WIDGET + "<p>contenu</p>"))
    assert (await renderer.render(fetched(html=INTERSTITIAL))).ok


@pytest.mark.parametrize(
    ("html", "executed"),
    [(INTERSTITIAL, True), ("<p>Verify you are human</p>", True), (WIDGET, False)],
)
async def test_a_challenge_the_solver_did_not_pass_pauses_the_host(renderers, html, executed):
    renderer, solver = renderers(RULES, Solver(html, executed=executed))
    result = await renderer.render(fetched(html=WIDGET, status=403))
    assert result.failure is RenderFailure.HUMAN_VERIFICATION
    assert not result.content
    again = await renderer.render(fetched(html=WIDGET, status=403))
    assert again.failure is RenderFailure.HUMAN_VERIFICATION
    assert len(solver.calls) == 1


async def test_a_page_that_was_not_executed_is_not_an_answer(renderers):
    """turnsolver répond par son chemin rapide : le JavaScript n'a pas tourné."""
    renderer, _ = renderers(RULES, Solver("<div id='shell'></div>", executed=False))
    result = await renderer.render(fetched())
    assert result.failure is RenderFailure.UNAVAILABLE and not result.content
    assert renderer.service.provider_status(renderer)["last"]["detail"] == "javascript_non_execute"
    assert renderer.service.breaker.state("solver")["state"] == "closed"


@pytest.mark.parametrize(
    ("status", "failure"),
    [(429, RenderFailure.RATE_LIMITED), (404, RenderFailure.HTTP_ERROR)],
)
async def test_the_status_of_the_solved_page_counts(renderers, status, failure):
    renderer, _ = renderers(RULES, Solver(status=status))
    assert (await renderer.render(fetched())).failure is failure


def instance(**extra) -> dict:
    return {
        "id": "recette",
        "type": "json_catalog",
        "enabled": True,
        "domains": ["recette.example"],
        "config": {"path": "/config/x.json"},
        **extra,
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"render_pages": ["https://recette.example/a?b=1"]},
        {"render_pages": ["https://recette.example"]},
        {"render_pages": ["https://u:p@recette.example/a"]},
        {"render_pages": ["ftp://recette.example/a"]},
        {"render_pages": ["http://recette.example/a"]},  # public : https
        {"render_pages": ["HTTP://recette.example/a"]},
        {"render_pages": ["https://autre.example/a"]},  # hors des domaines
        {"render_wait_seconds": 11},
    ],
)
def test_refused_policy(tmp_path, extra):
    registry = ProviderRegistry(DomainLimiter())
    registry.load(tmp_path, [instance(**extra)])
    assert "recette" in registry.errors and "recette" not in registry.instances


def test_the_obsolete_turnstile_setting_is_still_accepted(tmp_path):
    registry = ProviderRegistry(DomainLimiter())
    registry.load(tmp_path, [instance(allow_render=True, render_turnstile_test=True)])
    assert not registry.errors


def test_the_policy_changes_the_cache_but_not_the_releases(tmp_path):
    def loaded(**extra):
        registry = ProviderRegistry(DomainLimiter())
        registry.load(tmp_path, [instance(private_hosts=["recette.example"], **extra)])
        assert not registry.errors
        return registry.instances["recette"]

    plain = loaded()
    empty = loaded(render_pages=[], render_wait_seconds=0, render_turnstile_test=False)
    strict = loaded(
        allow_render=True,
        render_pages=["https://recette.example/a"],
        render_wait_seconds=2,
    )
    assert empty.fingerprint == plain.fingerprint
    assert strict.fingerprint != loaded(allow_render=True).fingerprint
    assert strict.source_fingerprint == loaded(allow_render=True).source_fingerprint
    assert plain.source_fingerprint in strict.source_variants
