# Feuille de route

## Lot 1 — tranche verticale
Contrats SDK, analyse de releases, client HTTP sûr, cache SQLite, moteur de
recherche, fournisseur JSON, sorties Stremio et Newznab, serveur de média
synthétique. Critère : le même titre trouvé par le manifeste et par Newznab.

## Lot 2 — chaîne Arr
NZB de liaison, identité `x-ddl-post`, remise à RDT (login, attente, DdlLinks),
états persistants et reprises. Critère : remise unique après `addfile`.

## Lot 3 — extensions et exploitation
Fournisseurs HTTP/WebDAV, Internet Archive, HTTP isolé, exemple externe,
BrowserRenderer/FlareSolverr, diagnostics, Docker, CI, documentation.

## Banc réel
Prowlarr, Sonarr, Radarr, RDT Client et AIOStreams jetables en conteneurs.

## Audits externes
ca8ce07 puis 00f212e : corrections et rapports `AUDIT-*.md`.

## Hors V1
Grabs manuels depuis Prowlarr, torrents, adaptateurs de sites DDL dont le droit
d'accès n'est pas établi (voir `upstream.md`).
