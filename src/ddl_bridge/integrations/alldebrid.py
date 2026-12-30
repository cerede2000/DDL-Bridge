"""Adaptateur unique de l'API officielle d'AllDebrid : préqualification et remise
d'une adresse de lecture. La clé est donnée par l'appelant.

Documentation officielle (https://docs.alldebrid.com, relevée le 2026-12-29) :
``Authorization: Bearer``, enveloppe ``{"status": "success"|"error"}``,
``POST /v4/link/unlock``, ``POST /v4/link/delayed`` (au plus toutes les 5 s),
``GET /v4/user``, ``GET /v4.1/user/hosts``. La clé n'est envoyée qu'à l'API
configurée, jamais à une redirection, et n'apparaît dans aucun message.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ddl_bridge.net.http import (
    DomainLimiter,
    FetchError,
    RateLimited,
    SafeHttp,
    parse_retry_after,
)
from ddl_bridge.net.safety import BlockedDestination, HostPolicy

# Codes d'AllDebrid → diagnostic du bridge.
ERROR_CODES = {
    "AUTH_MISSING_APIKEY": "cle_absente",
    "AUTH_BAD_APIKEY": "cle_invalide",
    "AUTH_BLOCKED": "cle_bloquee",
    "NO_SERVER": "serveur_refuse",  # adresse de serveur ou de VPN
    "AUTH_USER_BANNED": "compte_suspendu",
    "MUST_BE_PREMIUM": "compte_non_premium",
    "LINK_HOST_NOT_SUPPORTED": "hebergeur_non_pris_en_charge",
    "LINK_NOT_SUPPORTED": "hebergeur_non_pris_en_charge",
    "LINK_HOST_UNAVAILABLE": "hebergeur_indisponible",
    "LINK_TEMPORARY_UNAVAILABLE": "hebergeur_indisponible",
    "LINK_HOST_FULL": "hebergeur_indisponible",
    "LINK_HOST_LIMIT_REACHED": "quota_atteint",
    "LINK_TOO_MANY_DOWNLOADS": "quota_atteint",
    "FREE_TRIAL_LIMIT_REACHED": "quota_atteint",
    "LINK_DOWN": "fichier_introuvable",
    "LINK_ERROR": "fichier_introuvable",
    "LINK_PASS_PROTECTED": "lien_protege",
    "LINK_IS_MISSING": "reponse_invalide",
    "REDIRECTOR_NOT_SUPPORTED": "redirecteur_non_pris_en_charge",
    "REDIRECTOR_ERROR": "redirecteur_en_echec",
    "DELAYED_INVALID_ID": "lien_expire",
    "STREAM_INVALID_GEN_ID": "lien_expire",
}
# La clé ou le compte ne permettront rien tant que rien ne change.
ACCOUNT_ERRORS = frozenset(
    {
        "cle_absente",
        "cle_invalide",
        "cle_bloquee",
        "serveur_refuse",
        "compte_suspendu",
        "compte_non_premium",
    }
)


class AllDebridError(Exception):
    """``code`` : diagnostic du bridge. Ni URL, ni clé, ni texte du service."""

    def __init__(self, code: str, retry_after: float | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


class AllDebridClient:
    def __init__(self, base_url: str, api_key: str, *, timeout: float = 15.0) -> None:
        self.base = base_url.rstrip("/")
        self._key = api_key
        host = urlsplit(base_url).hostname or ""
        official = host == "api.alldebrid.com"
        policy = HostPolicy((host,), frozenset() if official else frozenset({host}))
        # La limite officielle est de 12 requêtes par seconde : 4 de front au plus.
        self.http = SafeHttp(policy, DomainLimiter(4), timeout=timeout, max_attempts=1)

    async def close(self) -> None:
        await self.http.close()

    async def _call(
        self, method: str, path: str, data: dict[str, str | list[str]] | None = None
    ) -> dict[str, Any]:
        if not self._key:
            raise AllDebridError("cle_absente")
        try:
            response = await self.http.request(
                method,
                f"{self.base}{path}",
                headers={"Authorization": f"Bearer {self._key}"},
                data=data,
                follow_redirects=False,
            )
        except RateLimited as exc:
            raise AllDebridError("limite_api", exc.retry_after) from None
        except FetchError:
            raise AllDebridError("erreur_reseau") from None
        except BlockedDestination:
            raise AllDebridError("destination_refusee") from None
        if response.status in (429, 503):
            retry = parse_retry_after(response.headers.get("retry-after"))
            raise AllDebridError("limite_api", retry)
        if response.status >= 500:  # panne : ce que dit le corps ne vaut rien
            raise AllDebridError("erreur_reseau")
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise AllDebridError("reponse_invalide")
        if body.get("status") == "error":
            error = body.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            raise AllDebridError(
                ERROR_CODES.get(code, "erreur_alldebrid")
                if isinstance(code, str)
                else "erreur_alldebrid"
            )
        # Un refus HTTP n'est jamais un succès, quoi qu'en dise le corps.
        if response.status != 200 or body.get("status") != "success":
            raise AllDebridError("reponse_invalide")
        found = body.get("data")
        if not isinstance(found, dict):
            raise AllDebridError("reponse_invalide")
        return found

    async def unlock(self, link: str) -> dict[str, Any]:
        return await self._call("POST", "/v4/link/unlock", {"link": link})

    async def delayed(self, ident: str) -> dict[str, Any]:
        return await self._call("POST", "/v4/link/delayed", {"id": ident})

    async def redirector(self, link: str) -> dict[str, Any]:
        """Liens « virtuels » d'une page de redirection ; rien n'est débloqué."""
        return await self._call("POST", "/v4/link/redirector", {"link": link})

    async def infos(self, links: list[str]) -> dict[str, Any]:
        """Nom, taille et hébergeur de chaque lien ; rien n'est débloqué."""
        return await self._call("POST", "/v4/link/infos", {"link[]": links})

    async def user(self) -> dict[str, Any]:
        return await self._call("GET", "/v4/user")

    async def user_hosts(self) -> dict[str, Any]:
        return await self._call("GET", "/v4.1/user/hosts")
