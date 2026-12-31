# Contrat à transmettre à l'agent Loadix

**Mise à jour 0.5.0** : la version de test intégrée à `main` conserve le SDK
1.1. La candidate vérifiée est `sha-eae918b` ; choisir l’image immuable
indiquée dans la [recette 0.5.0](RECETTE-0.5.0.md). La référence 0.4.0
ci-dessous documente le contrat d’origine.

Depuis la 0.6.0, les réglages de rendu d'une instance et la chaîne de reprise
attendue sont décrits dans [CONTRAT_PLUGIN.md](CONTRAT_PLUGIN.md). Les
signatures du SDK ci-dessous sont inchangées.

Le noyau est DDL Bridge 0.4.0, SDK `1.1`. L'image 0.3.0 (`c3677b4`) n'inclut
pas cette interface : vérifier le commit effectif, pas seulement le numéro.

Exemple exécutable, sans compte, lien ni réseau extérieur :

```bash
uv run python examples/sdk11_demo.py   # registre et moteur réels, faux site local
```

```
SDK 1.1
champ         état=error                  publiés=0 motif=validation_failed
direct        état=ok                     publiés=1
javascript    état=error                  publiés=0 motif=render_failed/disabled
verification  état=verification_required  publiés=0 interaction=human_verification
```

Le plugin exécuté est
[`examples/providers/example_render`](../examples/providers/example_render) :
JSON direct sans rendu, 422 `turnstileToken` en vérification humaine, autre 422
en `validation_failed`, page JavaScript publique par le rendu central.

## Consignes pour l'agent du plugin

Tu maintiens uniquement le plugin Loadix. Pars de la révision indiquée dans le
contrat ci-dessous, inspecte ses imports publics et l'exemple. Ne republie pas
le noyau, ne déploie rien et ne modifie aucun autre plugin. Préserve les
changements concurrents. Si le SDK actif est encore `1.0`, signale la
divergence ; n'ajoute jamais un appel FlareSolverr direct pour compenser.

- Cartographie le catalogue, les détails, la connexion officielle, la
  récupération de lien, l'expiration et la reprise. Catalogue JSON public :
  `self.http`, aucun rendu.
- HTML public : rendu seulement si un marqueur métier prouve le besoin de
  JavaScript. Jamais pour une connexion, une révélation ou une page de compte.
- Pars de la réponse observée 422 `validation_failed` + `turnstileToken`,
  vérifie le schéma exact sans exposer de valeur sensible, puis lève
  `InteractionRequired` avec `stage="login"` ou `stage="links"` et
  `http_status=422`. Ne confonds pas avec un 422 sur un autre champ, un 403, un
  401 sans session, une session expirée, un 429 ou un JSON invalide. Ne renvoie
  jamais `[]` à la place de l'erreur. Aucun jeton ni cookie de vérification
  n'est produit, exporté, capturé ou rejoué.
- Session officielle seulement si le service l'autorise : une par compte et par
  origine, expiration explicite, un seul renouvellement à la fois (verrou,
  double contrôle, génération), invalidation si les identifiants ou la
  configuration changent, respect de `Retry-After`, aucune boucle de
  reconnexion. Si aucun chemin autorisé ne permet la révélation, conclure que
  l'opération est bloquée.
- Fournis des tests contrôlés avec le vrai registre et le vrai moteur : JSON
  direct, HTML JavaScript autorisé, rendu indisponible, refusé ou hors délai,
  422 à la connexion et à la révélation, autres statuts, session et concurrence,
  cache, aucun secret, miroir sain, aucune remise RDT en double (simulée). Aucun
  téléchargement ni identifiant réel.
- Livrable : fichiers modifiés, diff, commit exact, version du SDK, résultats
  des tests, configuration `providers.yaml` validée contre le modèle du plugin,
  limites. Si le contrat oblige à changer le noyau, remonte-le à part avec une
  reproduction, sans le contourner.

## Contrat final à transmettre à l'agent Loadix

**Révision** : dépôt `cerede2000/DDL-Bridge`, commit `f00a59037045b1819d61573719cc64c950c2c90b`, image
`ghcr.io/cerede2000/ddl-bridge-fr:sha-f00a590` (`sha256:3c05d9f0c0abef9933b2b89fdbf5816017dab6cf8deb9296f9533d116248933c`). Bridge 0.4.0, SDK `1.1`. Un
manifeste `sdk_version: "1.0"` reste chargé sans changement.

**Imports** : uniquement depuis `ddl_bridge.sdk`.

### Classe du plugin

```python
class Provider(ABC):
    config_model: ClassVar[type[BaseModel]]
    def __init__(self, context: ProviderContext) -> None
    # posés par __init__ : self.context, self.config, self.http, self.log, self.renderer
    async def initialize(self) -> None
    async def search(self, query: SearchQuery) -> list[Release] | SearchOutcome   # obligatoire
    async def resume_search(self, query: SearchQuery, request: InteractionResume) -> list[Release] | SearchOutcome
    async def recent(self, limit: int) -> list[Release]
    async def details(self, release: Release) -> Release
    async def get_links(self, release: Release) -> list[Candidate]                # obligatoire
    async def resume_interaction(self, release: Release, request: InteractionResume) -> list[Candidate]
    async def resolve(self, release: Release, candidate: Candidate) -> Candidate | Resolution
    async def healthcheck(self) -> HealthStatus
    async def close(self) -> None

@dataclass
class ProviderContext:
    provider_id: str
    config: Any
    http: SafeHttp
    logger: logging.Logger
    renderer: PageRenderer | None = None
```

`context.renderer` est fourni par le registre et utilisable pendant `search`,
`details`, `get_links` et `resolve`, limité aux domaines de l'instance.
`self.renderer` en est le raccourci.

### HTTP et sessions

```python
class SafeHttp:
    async def request(self, method: str, url: str, *, headers: Mapping[str, str] | None = None,
                      json_body: Any = None, data: Any = None, content: bytes | None = None,
                      max_bytes: int = 2 * 1024 * 1024, truncate: bool = False,
                      follow_redirects: bool = True) -> Fetched
    async def get(self, url: str, **kwargs: Any) -> Fetched
    async def post(self, url: str, **kwargs: Any) -> Fetched
    def session_for_origin(self, url: str) -> SafeHttp   # cookies isolés, une seule origine
    def clear_cookies(self) -> None

@dataclass
class Fetched:
    status: int
    url: str
    headers: httpx.Headers
    body: bytes
    truncated: bool = False
    http_version: str | None = None
    anonymous_get: bool = False   # posé par SafeHttp : GET sans cookie ni en-tête propre
    content_type: str             # propriété
    def text(self) -> str
    def json(self) -> Any

def parse_retry_after(value: str | None) -> float | None
```

Une session obtenue par `session_for_origin` est fermée avec le client parent.
Ne la créez qu'une fois par compte et par origine.

### Rendu

```python
class PageRenderer(Protocol):
    async def capability(self, url: str) -> RenderCapability
    async def render(self, source: Fetched) -> RenderResult

@dataclass(frozen=True)
class RenderCapability:
    allowed: bool
    reason: RenderFailure | None = None

@dataclass(frozen=True)
class RenderResult:
    source_status: int
    status: int | None = None
    final_url: str | None = None
    content: bytes = b""
    content_type: str | None = None
    truncated: bool = False
    duration_ms: int = 0
    failure: RenderFailure | None = None
    retry_after: float | None = None
    ok: bool                      # propriété : aucun échec, complet, non vide
    def text(self) -> str
```

`RenderFailure` : `disabled`, `instance_denied`, `unsafe_egress`,
`destination_denied`, `not_html`, `http_error`, `human_verification`,
`authentication_required`, `rate_limited`, `unavailable`, `timeout`,
`invalid_response`, `too_large`.

Conditions pour que `render(source)` parte : `source` vient de `self.http`, en
200, HTML, complète, GET sans cookie ni identifiant sur toute la chaîne de
redirections ; adresse sans fragment ni paramètre ressemblant à un secret ;
port 80 ou 443 (sauf `private_hosts`) ; domaine de l'instance ;
`allow_render: true`. `capability(url)` vérifie la configuration et le DNS, pas
la disponibilité du service. Un échec attendu est retourné, jamais levé ;
l'annulation se propage. DOM limité à 512 Kio.

### Erreurs typées

```python
class ProviderError(Exception)
class InteractionRequired(ProviderError):
    def __init__(self, signal: InteractionSignal) -> None
class ProviderOperationError(ProviderError):
    def __init__(self, signal: OperationSignal) -> None

class InteractionSignal(BaseModel):   # figé, champs en plus refusés
    stage: Literal["search", "login", "details", "links", "resolve"]
    reason: Literal["human_verification", "session_expired", "authentication_required"]
    http_status: int | None = None
    expires_at: float | None = None

class OperationSignal(BaseModel):     # figé, champs en plus refusés
    stage: Literal["search", "login", "details", "links", "resolve"]
    reason: Literal["validation_failed", "forbidden", "unauthorized", "rate_limited",
                    "invalid_json", "http_error", "render_failed", "network", "timeout"]
    http_status: int | None = None
    retry_after: float | None = None  # 0 à 86400
    render_failure: RenderFailure | None = None

class InteractionResume(BaseModel):
    id: str
    signal: InteractionSignal
```

Lever avant de créer un `Candidate`. Le statut HTTP d'origine est conservé. Un
blocage n'est pas « aucun résultat » et ne retire ni les autres sources ni les
autres miroirs.

### Modèles

`SearchQuery`, `Media`, `Release`, `SearchOutcome`, `Candidate`, `Resolution`,
`ResolutionState` et `MediaType` sont définis dans
[`sdk/contracts.py`](../src/ddl_bridge/sdk/contracts.py). Les champs nouveaux du
SDK 1.1 sont facultatifs. Recherche par langue : capacité `search_titles`,
`query.search_title` et `query.language` (voir [LANGUES.md](LANGUES.md)).

### Manifeste et configuration

```yaml
# /config/providers/loadix/manifest.yaml
sdk_version: "1.1"
id: loadix
name: Loadix
version: 1.0.0              # la version du plugin
entrypoint: provider:Loadix # le nom réel de la classe
capabilities: [search, links]
domains: []                 # les domaines fixes dont les pages ont besoin
timeout_seconds: 15
```

```yaml
# providers.yaml
- id: loadix
  type: loadix
  enabled: true
  trusted: true             # après relecture du code
  allow_render: true        # seulement si des pages publiques l'exigent
  domains: []               # domaines ajoutés par l'installation
  config: {}                # selon le modèle Pydantic du plugin
```

### Réseau et diagnostic

- Sans FlareSolverr, rien à faire : `render` répond `disabled`.
- Avec : `FLARESOLVERR_ENABLED=true`,
  `FLARESOLVERR_URL=http://flaresolverr:8191/v1`, un réseau Docker commun aux
  deux conteneurs, aucun port à publier. Le bridge impose son filtre au
  navigateur ; déclarez tous les domaines dont la page a besoin, les autres sont
  refusés. Depuis la 0.10.0, voir [TURNSOLVER.md](TURNSOLVER.md).
- Recette sans secret, sans RDT ni téléchargement :

```bash
docker compose exec ddl-bridge ddl-bridge render-check \
  --provider loadix --url https://PAGE_PUBLIQUE --marker TEXTE
```

### Limites

- Aucune vérification humaine n'est automatisée ; un défi résolu de lui-même
  par FlareSolverr est jeté.
- Aucune session de compte dans le navigateur : une page privée ne se rend pas.
- La boucle locale du conteneur FlareSolverr, les adresses `169.254` écrites
  telles quelles et l'UDP de WebRTC échappent au filtre.
- Essayé avec FlareSolverr 3.5.2 et des pages de test, pas avec Loadix ni un
  site réel.
