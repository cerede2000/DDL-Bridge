# Fournisseurs

Les plugins suivent la [référence d'architecture](ARCHITECTURE.md) : les
fonctions communes (HTTP, sessions, solver, renderer, débrideurs, qualification,
quotas et diagnostics) sont centralisées et accessibles seulement par les
interfaces publiques autorisées du SDK. La logique métier spécifique à la
source reste dans le plugin. Aucun client turnsolver ou débrideur propre
au plugin, aucun proxy ni navigateur embarqué.

Le SDK 1.2 de la candidate possède les capacités facultatives `stream` et
`download` ; elles bornent les usages possibles de l'instance. Les liens
sont ensuite qualifiés individuellement. Les plugins 1.0/1.1 restent
compatibles selon la règle du registre. Voir
[CONTRAT-PLUGINS-DEBRID.md](CONTRAT-PLUGINS-DEBRID.md) et
[STREAM.md](STREAM.md). Ne pas migrer les plugins réels avant le contrat
final livré par le noyau.

`config/providers.yaml` liste des **instances**. Chacune a un `id`, un `type`,
et `enabled: true` pour être active. Champs communs :

| Champ | Rôle |
|---|---|
| `private_hosts` | noms ou IP privés que cette instance a le droit de joindre |
| `domains` | domaines publics ajoutés à ceux du manifeste |
| `timeout_seconds` | délai propre (60 s au plus) |
| `allow_render` | peut demander au solver ([turnsolver](TURNSOLVER.md)) : rendu sur ses seuls domaines, liens, jetons, addons |
| `search_language` | langue des titres cherchés, voir [LANGUES.md](LANGUES.md) |
| `allow_http2` | booléen strict, `false` par défaut, négociation HTTP/2 pour le client SDK de cette instance |
| `config` | réglages propres au type |

Sans `private_hosts`, toute adresse privée, locale ou de métadonnées cloud est
refusée. `ddl-bridge check` signale les instances non chargées.

### HTTP/2 (option par instance)

Le champ est au même niveau que `allow_render`, pas dans `config`.
Il accepte uniquement les booléens YAML (pas une chaîne ou un entier).
L'absence du champ équivaut à `false`. Le modèle Pydantic expose ce champ
dans son schéma JSON. Exemple sur un catalogue autorisé :

```yaml
providers:
  - id: catalogue-h2
    type: json_catalog
    enabled: true
    allow_http2: true
    config:
      url: https://fichiers.example.org/catalogue.json
```

Le client SDK négocie HTTP/2 par ALPN sur TLS, avec HTTP/1.1 disponible.
Il ne s'agit pas d'une tentative de repli après un refus applicatif.
Les 403, 429 et demandes de validation humaine restent visibles ; aucune
nouvelle tentative n'est introduite. Les sondes génériques de liens et
les clients RDT, métadonnées, rendu et notifications conservent HTTP/1.1.
Le garde-fou DNS/IP est commun aux deux protocoles, et la limite de requêtes
par domaine s'applique à chaque stream, pas seulement à chaque connexion.

`Fetched.http_version` expose le protocole de réponse (champ optionnel
ajouté en fin de dataclass, SDK 1.0 inchangé). Dans les diagnostics JSON
privés, `allow_http2` et `last_http_response` indiquent le réglage et la dernière
réponse terminée du client de l'instance (null avant toute réponse).
Le journal DEBUG du module `ddl_bridge.net.http` contient uniquement
l'identifiant, l'hôte, le statut, le protocole négocié, le réglage et la durée.
Le rechargement à chaud remplace le client si le réglage change.



### Préqualification par un débrideur (option par instance)

`allow_debrid_inspection` (`false` par défaut) et `debrid_inspection_hosts`
(domaines des pages intermédiaires) : voir
[CONTRAT-PLUGINS-DEBRID.md](CONTRAT-PLUGINS-DEBRID.md).

## Identité d'une édition

Une édition est désignée par sa référence **et** par ses champs d'édition :
type, titre, nom, année, saison, épisodes, résolution, source, codecs, HDR,
langues et groupe (`edition_key` dans `ddl_bridge.sdk`). Règles :

- `get_links` ne renvoie que les liens de l'édition reçue, jamais ceux d'une
  autre édition de la même référence ;
- la référence suit le contenu, pas sa position dans une liste ;
- deux choses annoncées sous la même identité sont refusées toutes les deux ;
- un lien dont le nom de fichier contredit l'édition (résolution, codec,
  saison, épisode, groupe, VFQ/VFF, identifiant IMDb ou TMDB) est écarté ;
- un nom qui porte un autre titre et au moins un indice de release (année,
  définition, source, codec, langue, saison) est écarté ;
- une URL illisible ou contenant un retour à la ligne est ignorée.

Un nom de fichier opaque (`?abc123`, `AutreFilm.mkv` sans aucun indice) ne
permet aucune vérification : là, seul le fournisseur garantit la
correspondance. Ce que le nom de la release dit lui-même n'est jamais compté
comme une contradiction.

### Titres traduits

Le titre d'un fichier est comparé au titre de la release, à celui écrit dans son
nom, aux `aliases` de la release et aux titres connus par l'identifiant IMDb ou
TMDB. Sont ignorés : articles, mentions d'édition (« Extended », « Vol. »,
« Partie »…), chiffres romains et ordinaux courants, traits d'union, élisions et
publicité de site. Pour un film, un sous-titre ajouté ou omis n'est admis que si
l'année concorde ; un numéro de suite ne l'est jamais. Pour une série, le titre
doit être le même, à une année ou un pays final près (`NCIS` n'est pas
`NCIS: Los Angeles`). Donnez `imdb_id` ou `aliases` quand le fichier porte un
autre titre que la page : sans cela il est refusé.

### Un fichier remplacé sous la même référence

La taille vue la première fois fait foi. Une release est retirée quand :

- la source annonce une taille qui s'écarte de plus de 5 % ;
- un lien change de taille de plus de 5 % au même endroit (même hébergeur, même
  `package`, même épisode, même partie) ;
- pour un film ou un épisode seul, la somme d'un conditionnement complet
  s'écarte de plus de 12 % de la taille annoncée (la marge couvre Go contre Gio).
  S'il reste un autre conditionnement conforme, seul l'intrus est écarté ;
- pour un média direct, la sonde d'un fichier de même `filename` change de taille.

La release retirée ne mène plus nulle part (`fichier_substitue`) et une nouvelle
recherche en propose une autre. Une URL renouvelée ou un miroir de même taille ne
changent rien. Ce qui ne peut pas être apparié sans doute (deux miroirs d'un même
hébergeur sans `package` ni nom) n'est pas comparé. **Sans aucune taille, un
remplacement ne se voit que par le nom du fichier** : déclarez `size`.

### Liens temporaires

`expires_at` borne le verdict mis en cache : l'avancer le fait recalculer. Un
lien `/play` signe le fichier (`filename` ou nom porté par l'URL, `part`,
épisode) : après renouvellement, seul ce fichier est servi. Donnez `filename` et
gardez-le d'une URL à l'autre.

La méthode `details(release)` d'un plugin doit renvoyer la release telle que la
source la décrit maintenant : le bridge l'appelle avant de demander les liens.

Entre deux sources, des versions ne servent de miroirs que si leurs tailles,
quand elles sont connues, diffèrent de moins de 5 %.

## Catalogue JSON (`json_catalog`)

`config: {path: /config/catalogue.json}` ou `{url: https://…}`.

```json
{
  "version": 1,
  "releases": [
    {
      "id": "page-42-1080p",
      "name": "Titre.2024.MULTi.VFF.1080p.WEB-DL.x264-GRP",
      "title": "Titre",
      "year": 2024,
      "imdb_id": "tt0000000",
      "size": "4.2 GB",
      "published": "2026-12-01T12:00:00+00:00",
      "links": [
        {"url": "https://1fichier.com/?abc", "package": "1fichier"},
        {"url": "https://fichiers.exemple.org/titre.mkv", "package": "direct"}
      ]
    }
  ]
}
```

Seuls `id`, `name` et `links` sont obligatoires ; le reste est lu dans le nom.
Ajoutez `season` et `episodes` pour les séries si le nom ne les porte pas, et
au besoin `languages`, `resolution`, `source`, `video_codec`, `audio_codec`,
`hdr`, `group`, `aliases` (liste d'autres titres).

Les liens d'un même `package` forment un conditionnement. Pour une archive en
plusieurs parties, donnez `part` et `parts_total` : une partie manquante écarte
tout le conditionnement. Autres champs d'un lien : `filename`, `size`,
`headers`, `expires_at`, `needs_render`.

Les hébergeurs de `RDT_SUPPORTED_HOSTERS` alimentent Newznab (Arr). Les liens
HTTP ou HLS directs ne servent qu'à la lecture Stremio : le lecteur les ouvre
lui-même, avec au plus des en-têtes sans secret ([STREAM.md](STREAM.md)). Une
source `http_index` avec `username`/`password_file`, ou `remote_http` qui rend
des en-têtes secrets, n'est donc pas lisible en Stream.

## Serveur de fichiers (`http_index`)

```yaml
config:
  base_url: https://fichiers.exemple.org/films/
  mode: autoindex        # ou webdav
  username: bridge       # facultatif
  password_file: /config/secrets/serveur
```

Le parcours reste sous `base_url` (profondeur 3, 100 dossiers, 5 000 fichiers).
Les fichiers vidéo sont identifiés par leur nom.

## Internet Archive (`internet_archive`)

Ne retient que les éléments sous licence libre (`require_open_license: true`),
d'une collection listée (`collections`) ou nommés (`identifiers`). Films
seulement.

## Fournisseur HTTP isolé (`remote_http`)

Pour du code tiers que vous ne voulez pas exécuter dans le bridge : il tourne
dans son propre conteneur et expose trois routes JSON.

| Route | Corps | Réponse |
|---|---|---|
| `POST /v1/search` | `SearchQuery` | `{"releases": [Release]}` |
| `POST /v1/recent` | `{"limit": n}` | `{"releases": [Release]}` |
| `POST /v1/links` | `Release` | `{"candidates": [Candidate]}` |

Les modèles sont dans `src/ddl_bridge/sdk/contracts.py`. `/v1/links` reçoit la
`Release` entière et doit filtrer sur tous ses champs d'édition, pas seulement
sur `ref`. `token_file` ajoute un en-tête `Authorization: Bearer`.

## Plugin Python externe

Copier le dossier dans `/config/providers/<type>/` avec son `manifest.yaml`,
puis déclarer l'instance avec `trusted: true`. Exemple complet :
[`examples/providers/example_catalog`](../examples/providers/example_catalog).

**Un plugin importé est du code de confiance, pas un bac à sable** : relisez-le.
Aucune dépendance n'est installée automatiquement.

## SDK 1.3

Fonctions communes de nommage, titres sans région, parallélisme et délais :
[PLUGINS-SDK13.md](PLUGINS-SDK13.md).

## SDK 1.1

Ajouts facultatifs ; un plugin 1.0 fonctionne sans changement.

- **Titres par langue** : capacité `search_titles`, `query.search_title` et
  `query.language`. Voir [LANGUES.md](LANGUES.md#pour-le-mainteneur-dun-plugin).
- **Rendu JavaScript, erreurs typées, sessions** : [plus bas](#sdk-11--rendu-public-avant-la-création-dun-candidat).

## SDK 2.0 — `context.solver`

`self.context.solver` (ou `self.solver`) est la façade vers
[turnsolver](TURNSOLVER.md) ; `None` sans solver configuré. Elle demande
`allow_render` sur l'instance. Aucun plugin n'appelle le service lui-même.

| Méthode | Retour | Échec |
|---|---|---|
| `render(page)` / `render_capability(url)` | `RenderResult` / `RenderCapability` | dans le résultat (`RenderFailure`) |
| `resolve_link(url, disable_cache=False)` | `ResolvedLink` | `ResolvedLink.error` |
| `turnstile_token(site_url, site_key=None, action=None)` | `str` | lève `SolverError(reason)` |
| `addon_call(addon, endpoint, payload=None, method="POST", timeout=60)` | `dict` | lève `SolverError(reason, status)` |

`context.renderer` (SDK 1.1 à 1.3) reste disponible et délègue à
`solver.render`. Les manifestes `sdk_version` 1.0 à 1.3 se chargent sans
changement ; `2.0` est la version courante. Contrôles, limites de turnsolver
(JavaScript exécuté seulement derrière une vérification) et codes d'erreur :
[TURNSOLVER.md](TURNSOLVER.md).

## Profils de filtrage

Filtres, classement et limites de `config/profiles.yaml` : voir
[PROFILES.md](PROFILES.md).

## SDK 1.1 — rendu public avant la création d'un candidat

Le plugin ne connaît ni l'adresse du solver ni ses limites : il remet au
bridge la réponse HTTP qu'il a reçue, si elle a besoin de JavaScript.

```python
self.http.clear_cookies()  # le rendu n'accepte qu'un GET anonyme
page = await self.http.get(url)
if 'id="resultats"' not in page.text():  # votre marqueur métier
    rendered = await self.context.renderer.render(page)
    if rendered.ok:
        html = rendered.text()
    # sinon rendered.failure : voir le tableau ci-dessous
```

`ProviderContext(provider_id, config, http, logger, renderer=None)` reste
compatible avec les quatre arguments du SDK 1.0. Le registre (y compris lors
du rechargement) fournit un `PageRenderer` limité aux droits de l'instance.
`Candidate.needs_render` est uniquement un indice pour la résolution des liens :
il ne sert pas au catalogue, aux détails ni aux métadonnées.

Imports publics :

```python
from ddl_bridge.sdk import (
    SDK_VERSION,
    Fetched,
    PageRenderer,
    RenderCapability,
    RenderFailure,
    RenderResult,
    InteractionRequired,
    InteractionSignal,
    OperationSignal,
    ProviderOperationError,
    SafeHttp,
    RateLimited,
    parse_retry_after,
)
```

Signatures (asynchrones) :

- `PageRenderer.capability(url: str) -> RenderCapability` : vérifie configuration,
  politique et résolution DNS actuelle ; `allowed` ne prouve pas que le service
  est joignable. `reason` est un `RenderFailure` en cas de refus.
- `PageRenderer.render(source: Fetched) -> RenderResult` : `source` est la
  réponse d'un GET reçue avec `self.http`, **en 200, en HTML, complète et sans
  cookie ni en-tête d'authentification**. Son adresse ne porte ni fragment,
  ni identifiants, ni paramètre ressemblant à un secret (`sid`, `token`,
  `apikey`…) ; `?q=film&page=2` convient. Le plugin doit connaître le marqueur
  JavaScript métier, distinct d'une vérification humaine.
- `RenderResult` : `source_status: int`, `status: int | None` (statut annoncé
  par le service de rendu), `final_url: str | None` (contrôlée, absente en cas
  d'échec), `content: bytes`, `content_type: str | None` (`text/html`),
  `truncated: bool`, `duration_ms: int`, `failure: RenderFailure | None`,
  `retry_after: float | None` ; `ok` et `text()` (UTF-8). Limite DOM 512 Kio,
  enveloppe API 2 Mio. Un résultat en échec ne contient aucun HTML. Ne jamais
  journaliser la réponse, le chemin ni le contenu. Les échecs attendus sont
  retournés, `asyncio.CancelledError` se propage.

| `RenderFailure` | Sens |
|---|---|
| `disabled` | solver non configuré (`SOLVER_ENABLED`) |
| `instance_denied` | `allow_render` absent, ou instance rechargée |
| `destination_denied` | hors des domaines de l'instance, adresse interne, port, paramètre sensible |
| `not_html`, `too_large` | la réponse directe ou le DOM ne convient pas |
| `http_error` | la page a répondu autre chose que 200 (`source_status`) |
| `human_verification` | vérification humaine : lever `InteractionRequired` |
| `authentication_required` | page de connexion, ou réponse obtenue avec des cookies |
| `rate_limited` | 429 ; respecter `retry_after` |
| `unavailable`, `timeout`, `invalid_response` | le solver ou le chargement a échoué, ou la page n'a pas été exécutée |

Le bridge retient la cause : une recherche dont le rendu a échoué n'est ni
comptée ni gardée comme « aucun résultat ». Les pages qu'un plugin désigne avec
`Candidate(needs_render=True)` passent par le même service.

- `InteractionRequired(InteractionSignal(stage=..., reason=..., http_status=...))`
  avant tout `Candidate`, pendant `search`, `details`, `get_links` et `resolve`.
  `stage` vaut `search`, `login`, `details`, `links` ou `resolve` ; `reason` vaut
  `human_verification`, `session_expired`, `authentication_required`.
- `ProviderOperationError(OperationSignal(stage=..., reason=..., http_status=...,
  retry_after=..., render_failure=...))` pour un échec non interactif. Les motifs
  sont `validation_failed`, `forbidden`, `unauthorized`, `rate_limited`,
  `invalid_json`, `http_error`, `render_failed`, `network`, `timeout`.
  Un blocage n'est pas un catalogue vide. Le rapport de recherche garde le
  signal et le cache d'erreur est temporaire ; les erreurs de liens n'entrent
  pas dans le cache de listes de candidats et les verdicts interactifs de
  résolution ne sont pas persistés. Le code `422` seul ne prouve pas un CAPTCHA.

### Reprise sur une page à coquille JavaScript

`examples/providers/recette_coquille/` montre le chemin complet à reprendre :
GET anonyme de la page connue, signature positive de la coquille pour cette
édition, `capability(page.url)` puis `render(page)` avec l'objet reçu, et
résultat accepté seulement s'il décrit la même édition à la même révision. Un
seul rendu par tentative. L'instance peut limiter le rendu à ces pages
(`render_pages`, voir [TURNSOLVER.md](TURNSOLVER.md#droits-dune-instance)).

Voir le plugin exécutable `examples/providers/example_render/` (catalogue
synthétique, API JSON directe ou HTML avec marqueur JS et repli central).
La fixture `tests/data/render_sdk/turnstile_422.json` représente le constat
`validation_failed` + champ `turnstileToken`, pas une capture du corps réel.
Le plugin réel doit confirmer la structure exacte du JSON officiel.

### Sessions applicatives officielles

Une instance par compte ; pour une session dédiée à une origine :
`client = self.http.session_for_origin("https://catalog.example")`.
Il s'agit d'un nouveau `SafeHttp` avec sa propre jar HTTPX et les mêmes quotas,
DNS vérifié et règles réseau. Le schéma, hôte et port sont verrouillés, même
lors d'une redirection. Le cookie jar applique domaine, chemin, Secure et
expiration. Ne créer qu'une session par couple compte/origine et la réutiliser ;
le registre ferme les enfants au rechargement d'une configuration remplacée.
Ne pas utiliser les cookies du navigateur ou en exporter/importer. Si l'API
fournit officiellement un bearer, le garder en mémoire dans l'instance, jamais
sur le renderer, dans `Release.data`, dans un diagnostic ou une exception.

Le plugin reste responsable du protocole applicatif : durée de vie fournie par
l'API, empreinte non publique de ses identifiants relus, `asyncio.Lock` par
session et double contrôle de validité sous verrou avant renouvellement.
Si fichier secret/compte/configuration change : effacer cookies et bearer et
invalider la session avant tout appel. En cas de 401 attestant une session
expirée, invalider seulement la génération qui a échoué et au plus une tentative
sur demande officielle. Respecter `Retry-After` (`parse_retry_after` et
`RateLimited`), ne pas tourner en boucle, et retenir un blocage de vérification
jusqu'à une reprise officielle ou un changement d'identifiants. Le moteur
change les clés de cache de recherche et de résolution et écarte les listes de
candidats de l'ancien état lorsque les secrets désignés changent ; il ne valide pas
l'authentification applicative à la place du plugin. Les méthodes de reprise
recontrôlent le service, sans secret navigateur, et ne déclenchent pas une
nouvelle remise si la tâche initiale est déjà terminée/annulée/expirée.
