"""Compteurs par fournisseur depuis le démarrage, à mémoire bornée."""

from __future__ import annotations

import time
from collections import Counter, deque
from dataclasses import dataclass, field

LATENCY_WINDOW = 200  # durées conservées par fournisseur pour les percentiles
MAX_REASONS = 40


@dataclass
class ProviderMetrics:
    searches: int = 0  # interrogations réelles de la source
    successes: int = 0
    errors: int = 0
    timeouts: int = 0
    empty: int = 0
    partial: int = 0
    skipped_circuit_open: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    # Recherches de la console, comptées à part.
    diagnostic_searches: int = 0
    diagnostic_errors: int = 0
    diagnostic_cache_hits: int = 0
    raw_results: int = 0  # cumul sur les consultations, cache compris
    kept_results: int = 0
    excluded_results: int = 0
    last_success_at: float | None = None
    last_error_at: float | None = None
    last_error: str = ""
    error_kinds: Counter[str] = field(default_factory=Counter)
    rejections: Counter[str] = field(default_factory=Counter)
    latencies: deque[int] = field(default_factory=lambda: deque(maxlen=LATENCY_WINDOW))

    def call(self, duration_ms: int, outcome: str, error: str = "") -> None:
        """``outcome`` : ``ok``, ``empty``, ``partial`` ou la nature de l'échec."""
        self.searches += 1
        self.latencies.append(duration_ms)
        if outcome in ("ok", "empty", "partial"):
            self.successes += outcome != "partial"
            self.empty += outcome == "empty"
            self.partial += outcome == "partial"
            if outcome != "partial":
                self.last_success_at = time.time()
                return
        elif outcome == "timeout":
            self.timeouts += 1
        else:
            self.errors += 1
        self.error_kinds[outcome] += 1
        self.last_error, self.last_error_at = error or outcome, time.time()

    def diagnostic(self, outcome: str) -> None:
        self.diagnostic_searches += 1
        self.diagnostic_errors += outcome not in ("ok", "empty", "partial")

    def results(self, found: int, kept: int, rejected: dict[str, int]) -> None:
        self.raw_results += found
        self.kept_results += kept
        self.excluded_results += max(0, found - kept)
        for reason, count in rejected.items():
            if reason in self.rejections or len(self.rejections) < MAX_REASONS:
                self.rejections[reason] += count

    def snapshot(self) -> dict:
        lookups = self.cache_hits + self.cache_misses
        return {
            "searches": self.searches,
            "successes": self.successes,
            "errors": self.errors,
            "timeouts": self.timeouts,
            "empty": self.empty,
            "partial": self.partial,
            "skipped_circuit_open": self.skipped_circuit_open,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_hit_rate": round(self.cache_hits / lookups, 3) if lookups else None,
            "diagnostic_searches": self.diagnostic_searches,
            "diagnostic_errors": self.diagnostic_errors,
            "diagnostic_cache_hits": self.diagnostic_cache_hits,
            "latency_ms": latency_summary(self.latencies),
            "raw_results": self.raw_results,
            "kept_results": self.kept_results,
            "excluded_results": self.excluded_results,
            "rejections": dict(self.rejections),
            "error_kinds": dict(self.error_kinds),
            "last_success_at": _epoch(self.last_success_at),
            "last_error_at": _epoch(self.last_error_at),
            "last_error": self.last_error,
        }


def _epoch(value: float | None) -> int | None:
    return int(value) if value else None


def latency_summary(values) -> dict:
    """Moyenne et percentiles (rang le plus proche) sur la fenêtre conservée."""
    ordered = sorted(values)
    if not ordered:
        return {"samples": 0, "avg": None, "p50": None, "p90": None, "p95": None, "p99": None}

    def rank(percent: int) -> int:
        return ordered[max(0, -(-percent * len(ordered) // 100) - 1)]

    return {
        "samples": len(ordered),
        "avg": int(sum(ordered) / len(ordered)),
        "p50": rank(50),
        "p90": rank(90),
        "p95": rank(95),
        "p99": rank(99),
    }


class Metrics:
    """Un jeu de compteurs par instance chargée ; rien n'est envoyé ailleurs."""

    def __init__(self) -> None:
        self.started_at = time.time()
        self.requests = 0  # recherches demandées au moteur
        self._providers: dict[str, ProviderMetrics] = {}

    def provider(self, name: str) -> ProviderMetrics:
        return self._providers.setdefault(name, ProviderMetrics())

    def forget(self, name: str) -> None:
        self._providers.pop(name, None)

    def totals(self) -> dict:
        all_ = list(self._providers.values())
        hits = sum(m.cache_hits for m in all_)
        lookups = hits + sum(m.cache_misses for m in all_)
        return {
            "requests": self.requests,
            "provider_searches": sum(m.searches for m in all_),
            "diagnostic_searches": sum(m.diagnostic_searches for m in all_),
            "errors": sum(m.errors for m in all_),
            "timeouts": sum(m.timeouts for m in all_),
            "cache_hits": hits,
            "cache_misses": lookups - hits,
            "cache_hit_rate": round(hits / lookups, 3) if lookups else None,
            "latency_ms": latency_summary([v for m in all_ for v in m.latencies]),
        }
