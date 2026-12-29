"""Classement d'une page HTML intermédiaire. Une page n'est jamais une vidéo.

Une vérification humaine n'est jamais contournée : sa seule présence donne
``interaction_required``, même si le widget affiche un succès.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from ddl_bridge.net.safety import host_matches
from ddl_bridge.parsing.text import clean_url, strip_accents
from ddl_bridge.sdk import ResolutionState

_CAPTCHA_MARKERS = re.compile(
    r"cf-turnstile|challenges\.cloudflare\.com|g-recaptcha|google\.com/recaptcha|h-captcha|"
    r"hcaptcha\.com|cf-challenge|challenge-platform|data-sitekey",
    re.IGNORECASE,
)
_CAPTCHA_TEXT = re.compile(
    r"protege par captcha|captcha|verifiez que vous etes humain|verify you are human|"
    r"je ne suis pas un robot"
)
_EXPIRED_TEXT = re.compile(r"lien (a )?expire|link (has )?expired|fichier (introuvable|supprime)")
_PREMIUM_TEXT = re.compile(r"reserve aux (membres )?premium|premium (account )?required")
VIDEO_PATH = re.compile(r"\.(mkv|mp4|m4v|webm|avi|mov|m3u8|ts)$", re.IGNORECASE)


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.refresh: str | None = None
        self.password = False
        self.text: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        data = {k: v or "" for k, v in attrs}
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "a" and data.get("href"):
            self.links.append(data["href"])
        elif tag == "input" and data.get("type", "").lower() == "password":
            self.password = True
        elif tag == "meta" and data.get("http-equiv", "").lower() == "refresh":
            match = re.match(
                r"\s*\d+\s*;\s*url\s*=\s*['\"]?([^'\"]+)", data.get("content", ""), re.IGNORECASE
            )
            if match:
                self.refresh = match.group(1).strip()

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.text.append(data)


@dataclass
class PageVerdict:
    state: ResolutionState | None = None  # None : suivre ``follow``
    follow: str | None = None
    detail: str = ""
    needs_javascript: bool = False


# Défis précis : « challenge-platform » seul est aussi posé par Cloudflare sur
# des pages ordinaires, et ne suffit pas pour une page servie normalement.
_CHALLENGE_MARKERS = re.compile(
    r"cf-turnstile|g-recaptcha|h-captcha|cf-challenge-running|challenge-running|"
    r"challenge-form|cf_chl_opt|<title>\s*(just a moment|un instant|ddos-guard)",
    re.IGNORECASE,
)


_CHALLENGE_TEXT = re.compile(
    r"protege par captcha|verifiez que vous etes humain|verify you are human|"
    r"je ne suis pas un robot|resolvez le captcha|complete the captcha"
)
INTERSTITIAL_TEXT = 1500


def has_password_field(html: str) -> bool:
    page = _Page()
    page.feed(html)
    return page.password


def challenge_page(status: int, headers, html: str) -> bool:
    """La réponse demande-t-elle une vérification humaine ?"""
    if str(headers.get("cf-mitigated", "")).lower() == "challenge":
        return True
    if status in (403, 503) and _CAPTCHA_MARKERS.search(html):
        return True
    if _CHALLENGE_MARKERS.search(html):
        return True
    page = _Page()
    page.feed(html)
    text = " ".join(" ".join(page.text).split())
    # Seulement sur une page courte : un titre d'œuvre peut contenir ces mots.
    return len(text) < INTERSTITIAL_TEXT and bool(
        _CHALLENGE_TEXT.search(strip_accents(text.lower()))
    )


# Clés publiques de Cloudflare « toujours réussies » pour les essais. Elles ne
# produisent que le jeton factice, qu'un secret de production refuse : une page
# qui les emploie ne protège rien.
TURNSTILE_TEST_SITEKEYS = frozenset({"1x00000000000000000000AA", "1x00000000000000000000BB"})
TURNSTILE_TEST_TOKEN = "XXXX.DUMMY.TOKEN.XXXX"  # noqa: S105 - jeton factice public
_SITEKEY = re.compile(r"""sitekey["']?\s*[:=]\s*(["'])([^"'<>]*)\1""", re.IGNORECASE)
_OTHER_CAPTCHA = re.compile(
    r"g-recaptcha|grecaptcha|google\.com/recaptcha|recaptcha\.net|h-captcha|hcaptcha",
    re.IGNORECASE,
)


class _Widgets(HTMLParser):
    """La clé de chaque widget Turnstile et les jetons déjà posés dans la page."""

    def __init__(self) -> None:
        super().__init__()
        self.keys: list[str | None] = []
        self.tokens: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = {name: value or "" for name, value in attrs}
        if "cf-turnstile" in values.get("class", "").lower().split():
            self.keys.append(values.get("data-sitekey"))
        if values.get("name", "").lower() == "cf-turnstile-response":
            self.tokens.append(values.get("value", ""))


def only_test_turnstile(status: int, headers, html: str) -> bool:
    """La page ne porte que des widgets Turnstile à clé d'essai, et rien d'autre
    ne demande une vérification humaine.

    Refusés : une clé calculée, inconnue ou absente d'un widget, même à côté
    d'un widget d'essai ; un jeton qui n'est pas le jeton factice ; un autre
    captcha.
    """
    keys = [match.group(2) for match in _SITEKEY.finditer(html)]
    if not keys or len(keys) != len(re.findall("sitekey", html, re.IGNORECASE)):
        return False
    widgets = _Widgets()
    widgets.feed(html)
    if any(key not in TURNSTILE_TEST_SITEKEYS for key in (*keys, *widgets.keys)):
        return False
    if any(token not in ("", TURNSTILE_TEST_TOKEN) for token in widgets.tokens):
        return False
    if _OTHER_CAPTCHA.search(html):
        return False
    others = re.sub(r"cf-turnstile(-response)?", "", html, flags=re.IGNORECASE)
    return not challenge_page(status, headers, others)


def is_hoster(url: str, hosters: tuple[str, ...]) -> bool:
    if not clean_url(url):
        return False
    host = (urlsplit(url).hostname or "").lower()
    return bool(host) and any(host_matches(host, h) for h in hosters)


def analyze_page(html: str, url: str, hosters: tuple[str, ...]) -> PageVerdict:
    page = _Page()
    page.feed(html)
    text = strip_accents(" ".join(page.text).lower())
    if _CAPTCHA_MARKERS.search(html) or _CAPTCHA_TEXT.search(text):
        return PageVerdict(ResolutionState.INTERACTION_REQUIRED, detail="verification_humaine")
    if page.password:
        return PageVerdict(ResolutionState.AUTH_REQUIRED, detail="formulaire_de_connexion")
    if _PREMIUM_TEXT.search(text):
        return PageVerdict(ResolutionState.PREMIUM_REQUIRED, detail="premium")
    if _EXPIRED_TEXT.search(text):
        return PageVerdict(ResolutionState.EXPIRED, detail="lien_expire")
    if page.refresh:
        return PageVerdict(follow=urljoin(url, page.refresh), detail="meta_refresh")
    # Destination indiquée sans protection : un seul lien exploitable.
    targets = {
        target
        for target in (urljoin(url, href) for href in page.links)
        if target.startswith(("http://", "https://"))
        and (is_hoster(target, hosters) or VIDEO_PATH.search(urlsplit(target).path))
        and target != url
    }
    if len(targets) == 1:
        return PageVerdict(follow=targets.pop(), detail="lien_unique")
    lowered = html.lower()
    needs_js = "<noscript" in lowered and "javascript" in text + lowered
    return PageVerdict(ResolutionState.EXTERNAL, detail="page_web", needs_javascript=needs_js)
