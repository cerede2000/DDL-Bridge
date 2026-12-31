# Références amont

Dépôts clonés hors du projet, lus sans exécuter leurs scripts ni leurs images
(sauf les images officielles utilisées sur le banc). Date de l'analyse :
2026-12-27.

| Dépôt | SHA | Licence | Chemins lus | Décision |
|---|---|---|---|---|
| dydy13014/wacustom | a08b03a | MIT | `wastream/utils/{release_parser,languages,quality,filters,helpers}.py`, `services/tmdb.py`, `scrapers/wawacity/base.py`, `tests/` | **Adapté** : normalisation, marqueurs de langue, extraction de résolution/source, garde-fou des codes à 2 lettres, épisodes. Services et scrapers **écartés** (dépendances débrideur, réglages globaux). |
| z-m-g/ddlarr-suite | 76e9982 | MIT | `indexer/src/scrapers/base.ts`, `utils/imdb.ts`, `routes/torznab.ts`, `utils/xml.ts`, tests | **Contrat/référence** : catégories par qualité, `4K→2160p`, `VF→FRENCH`, résolution de titres. Pseudo-torrent et dossier surveillé **écartés**. |
| rogerfar/rdt-client | 53f9677 (v2.0.149) | MIT | README « Direct downloads », `SabnzbdController`, `Sabnzbd`, `Torrents`, `TorrentsController`, `AuthController`, `DirectDownloadHelper`, `TorrentDtoMapper`, `SabnzbdHandler`, tests DDL | **Contrat** (autorité sur le grab). Aucun code copié ; exemples et tests traduits en tests de contrat. |
| cerede2000/rdt-client | 0e4e362 (Release 2.0.147) | MIT | branches `main`, `integration`, `feat/debrid-link-ddl-1087` | `main` a le même code DDL que l'amont. `integration` (2026-07-21) **n'a pas le DDL**. La branche Debrid-Link ajoute ce débrideur (fichiers uniques). Voir « RDT déployé » ci-dessous. |
| Prowlarr/Prowlarr | 0317c7b (≈ v3.2.1) | GPL-3.0 | `Indexers/Definitions/Newznab/*`, `Download/*`, `Prowlarr.Api.V1/Indexers/NewznabController.cs` | **Contrat seulement**. |
| Sonarr/Sonarr | f8e9c8e | GPL-3.0 | `Download/UsenetClientBase.cs`, `Clients/Sabnzbd/*`, `NzbValidationService.cs`, `AcceptableSizeSpecification.cs` | **Contrat seulement** : envoi en `mode=addfile`, champ multipart `name`, `<titre>.nzb`. |
| Radarr/Radarr | e4072a1 | GPL-3.0 | idem Sonarr | **Contrat seulement**. |
| Stremio/stremio-addon-sdk | 7df8b5c | MIT | `docs/protocol.md`, `api/responses/{stream,manifest}.md` | **Contrat seulement** (pas de SDK JavaScript). |
| Viren070/AIOStreams | 8b3ca2a (v2.39.3) | AGPL-3.0 | `presets/custom.ts`, `parser/streams.ts`, `routes/jellyfin/resolve.ts` | **Contrat seulement** : `manifestUrl` terminant par `/manifest.json`, `behaviorHints.filename`/`videoSize`, `externalUrl` = notice. |
| Loo-stick/loostream | 5a771de | MIT | structure, séparation direct/MediaFlow | **Référence** d'architecture (historique ; MediaFlow n'est plus appelé). |
| Mathr81/movix-nuvio-addon | 4261f4e | **aucune** | identifiants de contenu | **Écarté** (aucune licence). |
| newman2x/WebStreamrMBG | 89dae08 | MIT | modèles de résultat | **Référence**. |
| Thenewchicken55/nodebrid | a0c975f | MIT | modèles de résultat | **Référence**. |
| vatax3/ranger | 9885d8a (encore la dernière le 2026-12-29) | MIT | `core/{netsafety,search,cache,source_health,ranking,parsing,metadata,formatting}.py`, `main.py`, `templates/{admin,configure}.html`, `tests/test_providers.py` | **Adapté dans le principe, réécrit** : voir « Ranger » ci-dessous. Aucune couche réseau, cache, authentification ni interface reprise. |
| genevieveringot/darkiarr | 6188abd | MIT | README | **Référence** (séparation indexeur/client). Émulation **écartée**. |
| cerede2000/mediaflow-proxy, mhdzumair/mediaflow-proxy | 99f4af1 (identiques sur `main`) | MIT | `routes/proxy.py`, génération d'URL | **Contrat seulement** (aucun code copié). Essayé jusqu'à la 0.7.0, retiré en 0.8.0. |
| FlareSolverr/FlareSolverr | cc2224b (v3.5.2) | MIT | README (API `/v1`) | **Contrat seulement**. Remplacé par turnsolver en 0.10.0. |
| cerede2000/turnsolver | 499bd8f (v0.2.1) | dépôt du mainteneur | `core/{api,challenge,solver,dto}.py`, `addons/`, `docs/USAGE.md` | **Contrat seulement** (service séparé, aucun code copié). |

## Pagination Newznab (lu le 2026-12-29, pour la 0.2.3)

Code lu aux versions du banc, sans exécution. Chemins sous
`src/NzbDrone.Core/Indexers/`.

| Projet | Version et commit | Fichiers |
|---|---|---|
| Prowlarr | 3.2.1.5871, `51c6aab6474b4c24578b015a620e46743ea5d78b` (identique sur `develop` `0317c7b` pour la pagination) | `HttpIndexerBase.cs`, `IndexerBase.cs`, `Definitions/Newznab/{Newznab,NewznabRequestGenerator,NewznabRssParser,NewznabCapabilitiesProvider}.cs`, `IndexerSearch/ReleaseSearchService.cs`, `IndexerCapabilities.cs` |
| Sonarr | 4.0.20.3014, `cab419ade8ac7fcab5bf80394ee492abd35d5f5a` | `HttpIndexerBase.cs`, `IndexerBase.cs`, `Newznab/*` |
| Radarr | 7.1.2.11103, `20851c9cdf742c91a2d2d44a025ff0bf5d86273b` | idem |

Constats :

- Prowlarr ne pagine jamais de lui-même : une demande reçue donne une demande à
  l'indexeur, avec l'`offset` et le `limit` reçus. Son interface demande 100 puis
  avance de 100.
- La taille de page de Sonarr et Radarr vient de `<limits>` : min(100, max) et
  défaut bornés. Prowlarr la leur retransmet. Les capacités sont gardées 7 jours.
- Sonarr et Radarr demandent la page suivante seulement si la page est pleine,
  jusqu'à 1000 résultats et 30 pages. `newznab:response` (offset, total) n'est lu
  nulle part, aucun en-tête `X-*` non plus.
- Hors recherche interactive, Prowlarr écarte les éléments sans titre, taille ou
  catégorie **avant** que Sonarr ou Radarr ne comptent la page.
- Une erreur sur la page N fait perdre les pages précédentes et désactive
  l'indexeur quelque temps. Délai HTTP par défaut : 100 s.
- Les doublons sont retirés par GUID ; aucune troncature à `limit`.

## FlareSolverr (vérifié le 2026-12-29 sur 3.5.2)

`GET /` annonce la version ; `POST /v1` reçoit `{"cmd": "request.get", "url",
"maxTimeout"}`. `solution.status` vaut toujours 200 et `headers` est vide : un
refus visible seulement du navigateur ne se lit que dans la page. Les erreurs
arrivent en HTTP 500 avec `status: "error"` et un message (`Timeout after …`,
`Cloudflare has blocked this request`). Un défi Cloudflare passé par le service
est annoncé par `message: "Challenge solved!"`. Une URL `data:` exécute son
JavaScript, ce qui sert à l'auto-essai sans site. Empreinte essayée :
`flaresolverr/flaresolverr:v3.5.2@sha256:c80ae007ce2ccdcd217a12426e4f039ef763ff90738c808d38810c3e59323767`.

## turnsolver (vérifié le 2026-12-31 sur 0.2)

`POST /v1` est compatible FlareSolverr, mais sert d'abord la page par un client
HTTP : le navigateur n'est lancé que sur un défi détecté (`message: "Challenge
solved!"`, sinon `"Challenge not detected!"` sans exécution). Les champs
`waitInSeconds`, `disableMedia` et `forceBrowser` sont ignorés. `/resolve`
répond 200 même en échec (champ `error`). Le seul endpoint de jeton Turnstile
est `/loadix/turnstile`. Aucune authentification ni filtre réseau.

## Cinemeta (vérifié le 2026-12-29)

`/meta/{type}/{imdb}.json` ne rend qu'un `name` en anglais ; `?language=`,
`?lang=` et `Accept-Language` sont sans effet. Les séries peuvent être redirigées
vers un second hôte.

## Ranger

| Ranger | Ici | Pourquoi pas une copie |
|---|---|---|
| `source_health.py` (suspension après échecs) | `search/health.py` : trois états, sonde unique, nature des échecs, `Retry-After`, billets contre les verdicts tardifs | Besoin plus strict (accès refusés, vérification humaine, flux séparé). |
| `cache.py` | `search/provider_cache.py` | Cache par fournisseur, lié à la version, à la configuration et aux secrets. |
| `ranking.py` (critères ordonnés) | `search/ranking.py` | Critères du bridge, ordre historique conservé par défaut. |
| `parsing.py` (HDR, audio, basse qualité) | `parsing/release.py`, `parsing/traits.py` | Notre parseur reste la référence : `1080p.UHD` reste 1080p, langue inconnue reste inconnue. |
| `admin.html`, `configure.html` | `admin/` | Aucun code repris ; même idée d'un bilan par source. |

## RDT déployé

La version réellement déployée chez l'utilisateur n'a pas été vérifiée (aucun
accès à la production, volontairement). La remise DDL exige **rdt-client ≥
2.0.147**. `GET /api/v2/app/version` émule qBittorrent et ne prouve rien : vérifier
la version dans Réglages ou le tag de l'image. Une image construite depuis la
branche `integration` du fork ne convient pas.

## Paramètre `year` (lu le 2026-12-30, branches `develop`)

| Code | Ce qu'il envoie |
|---|---|
| Radarr, `Indexers/Newznab/NewznabRequestGenerator.cs` | `t=movie` avec `tmdbid` ou `imdbid`, sans `year` ; en recherche texte, l'année est ajoutée **dans `q`** (sauf option « Remove year ») |
| Sonarr, même fichier | `season=<année>` pour les séries quotidiennes ; jamais `year` |
| Prowlarr, `Indexers/Definitions/Newznab/NewznabRequestGenerator.cs` | `tmdbid`, `imdbid`, `traktid`, `q` pour un film ; `year` n'est pas transmis à l'indexeur, même reçu d'un client (`{year:…}`) |

Conséquences : `year` est lu s'il vient d'un client direct, mais **n'est pas
annoncé** dans `t=caps` ; l'année portée par `q` reste le chemin réel.

## Images utilisées sur le banc

Voir `lab/compose.yaml` (empreintes) et `docs/LAB.md` (versions).

## Tests de contrat

Les tests officiels `SabnzbdDdlTest` et `DirectDownloadHelperTest` sont traduits
dans `tests/test_rdt.py`.
