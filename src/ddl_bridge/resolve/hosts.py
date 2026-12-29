"""Identité des hébergeurs.

Deux notions distinctes :

- ``HosterDirectory.identity`` : quel hébergeur est-ce ? D'après les domaines
  annoncés par le débrideur quand ils sont connus, sinon le domaine enregistrable
  complet (jamais son seul second niveau, qui confond des sites sans rapport).
- ``rdt_key`` : comment RDT Client regroupe les liens (``HostKey``), à l'identique.
  Il prend tous les liens d'un même groupe : deux conditionnements qu'il
  confondrait ne doivent jamais lui être envoyés ensemble.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from urllib.parse import urlsplit

_RDT_ALIASES = {"rg": "rapidgator", "nitro": "nitroflare", "ddl": "ddownload"}
# Domaines secondaires d'un même hébergeur, connus sans avoir interrogé personne.
_ALIASES = {
    "rg.to": "rapidgator.net",
    "rapidgator.asia": "rapidgator.net",
    "nitro.download": "nitroflare.com",
    "ddl.to": "ddownload.com",
}
# Sous un code de pays, ces seconds niveaux ne désignent pas un site.
_PUBLIC_SECOND_LEVELS = frozenset({"ac", "co", "com", "edu", "gov", "net", "ne", "or", "org"})


def hostname(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().rstrip(".")


def rdt_key(url: str) -> str:
    host = hostname(url)
    labels = [label for label in host.split(".") if label]
    name = labels[-2] if len(labels) >= 2 else host
    return _RDT_ALIASES.get(name, name)


def registrable(host: str) -> str:
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    labels = [label for label in host.split(".") if label]
    public = len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _PUBLIC_SECOND_LEVELS
    return ".".join(labels[-3:] if public else labels[-2:])


class HosterDirectory:
    """Domaines → hébergeur. Un domaine annoncé sous deux noms n'est attribué à
    aucun ; les domaines sans hébergeur annoncé ne sont rattachés à personne.
    """

    def __init__(self, hosters: Iterable[tuple[str, Iterable[str]]] = ()) -> None:
        names: dict[str, set[str]] = {}
        for name, domains in hosters:
            for domain in domains:
                names.setdefault(domain.lower().rstrip("."), set()).add(name.lower())
        self._names = {domain: next(iter(n)) for domain, n in names.items() if len(n) == 1}

    def identity(self, url: str) -> str:
        host = hostname(url)
        labels = host.split(".")
        for start in range(len(labels) - 1):
            name = self._names.get(".".join(labels[start:]))
            if name is not None:
                return name
        base = registrable(host)
        base = _ALIASES.get(base, base)
        return self._names.get(base, base)

    def keys(self, url: str) -> set[str]:
        """Tout ce qui interdit d'envoyer un second conditionnement."""
        return {self.identity(url), "rdt:" + rdt_key(url)}
