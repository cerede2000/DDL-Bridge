# Contrat pour l'agent d'un plugin : rendu et reprise sur la même page

> **0.10.0 (SDK 2.0).** turnsolver remplace FlareSolverr. `context.renderer`
> reste valable et délègue à `context.solver`. Deux différences pratiques : le
> JavaScript d'une page n'est exécuté que derrière un écran de vérification
> (sinon `unavailable`, `javascript_non_execute`), et un tel écran est confié au
> solver au lieu d'être refusé. `render_turnstile_test` n'a plus d'effet. Détail :
> [TURNSOLVER.md](TURNSOLVER.md).

Noyau : DDL Bridge **0.8.1**, SDK **`1.2`**. Aucune signature du SDK n'a changé
depuis la 0.4.0 ; la 1.2 ajoute trois valeurs de `capabilities`, `context.debrid`
et `Candidate.kind`. Un plugin 1.0 ou 1.1 n'a rien à changer.

## Ce que la 0.8.1 change pour un plugin

Aucune signature ne change et un plugin existant démarre sans modification. Pour
que la sortie Stream reste complète et stable :

| Attendu du plugin | Sinon |
|---|---|
| `filename` **et** `size` sur chaque candidat direct | une adresse renouvelée par `resolve()` sans nom n'est acceptée que si elle est la seule à correspondre et de même taille (la seule suffit pour du HLS) |
| Des tailles cohérentes entre `search` et `resolve()` | à plus de 12 % d'écart avec la taille annoncée au lecteur, la remise est refusée : c'est un autre fichier |
| Une extension réelle dans le nom, ou `Resolution.content_type` | aucun nom n'est annoncé, le lecteur est prévenu |
| Valeurs d'en-têtes ordinaires, sans jeton (`Referer` : une page, pas un chemin signé) | `entetes_non_transmissibles` |
| Un `retry_after` transmis tel quel | — le noyau ne le raccourcit pas |

- Une page qui charge un service de vérification humaine rend
  `human_verification` ; la levée attendue reste `InteractionRequired`. La source
  est alors laissée dix minutes, ou jusqu'à la confirmation faite dans la
  console : ne pas la relancer dans le plugin.
- Cas de recette à conserver côté plugin : JSON direct, page JavaScript permise,
  renderer indisponible, vérification (422), 401, 403, 429, JSON invalide, échec
  partiel. Les doubles de `ddl_bridge.testing` suffisent ; aucun site réel.

Exemple, sans modifier le dépôt d'un autre agent :

```python
Candidate(
    url="https://media.example/serie/episode.mkv",
    filename="Serie.S01E02.1080p.WEB.mkv",
    size=1_503_238_553,
    headers={"User-Agent": "MonPlugin/1.0"},
)
```

## Ce que la 0.8.0 change pour un plugin

Le bridge ne relaie plus aucun média ([ARCHITECTURE.md](ARCHITECTURE.md)). Une
source directe est lue par le lecteur lui-même, donc :

| Le candidat | Sortie Stream |
|---|---|
| adresse HTTP ou HLS sans en-tête | remise telle quelle |
| `headers` sans secret (`User-Agent`, `Referer`, `Origin`, `Accept`, `Accept-Language`) | remis au lecteur avec l'adresse |
| tout autre en-tête (cookie, `Authorization`, clé) | source indisponible |
| `expires_at` | adresse rafraîchie par `resolve()` à l'ouverture, puis redirection |
| adresse sur un nom de service Docker | indisponible |
| archive, multipartie | indisponible en Stream, inchangé en Download |

- Un `Referer` qui porte des paramètres est refusé : n'y mettre que la page.
- Une source qui ne peut pas être lue sans session ne doit déclarer que
  `download`, ou ne rien rendre pour le Stream.
- Ne jamais mettre de secret dans l'adresse d'un fichier direct : elle est remise
  au lecteur autorisé.
- `ddl-bridge` ne journalise ni adresse ni valeur d'en-tête ; le plugin non plus.

## Pages intermédiaires et préqualification

Liens cachés derrière une page lue par un débrideur, ou disponibilité à vérifier
avant publication : voir [CONTRAT-PLUGINS-DEBRID.md](CONTRAT-PLUGINS-DEBRID.md).
Le plugin n'embarque aucun client de débrideur.

## Sorties `stream` et `download` (facultatif, depuis la 0.7.0)

Exemples minimaux : [Stream seul](../examples/providers/example_stream/provider.py),
[Download seul](../examples/providers/example_download/provider.py),
[mixte avec pages intermédiaires](../examples/providers/example_debrid/provider.py).
Une instance se déclare avec `id`, `type`, `enabled: true`, `trusted: true` et
`config` ; `private_hosts` seulement pour une source sur le réseau local.

Dans le manifeste, avec `sdk_version: "1.2"` :

| `capabilities` contient | La source est interrogée pour |
|---|---|
| ni `stream` ni `download` | Stremio et Newznab (comme avant) |
| `stream` seul | Stremio |
| `download` seul | Newznab et la remise à RDT |
| les deux | Stremio et Newznab |

- Déclarer une de ces capacités avec un `sdk_version` antérieur à 1.2 est refusé
  au chargement.
- Versions : même majeure, mineure au plus égale à celle du bridge ; `X.Y` ou
  `X.Y.Z`. Un bridge antérieur à la 0.7.0 refuse un plugin qui les déclare.
- Rien à changer dans `resolve()` : un résultat `HOSTER_LINK` devient lisible par
  le Stream AllDebrid quand l'installation l'active. La source réservée au
  Stream n'est pas interrogée pour le flux des nouveautés. Renseigner
  `Candidate.filename` quand la source le connaît : sans nom de fichier, un lien
  n'est reconnu à la lecture que par son adresse exacte.
- Une source qui n'a rien à proposer renvoie une liste vide. Un compte expiré ou
  une vérification humaine se signalent par leurs erreurs typées, pas par une
  liste vide.

## Ce qui change par rapport à la 0.5.0

| Sujet | 0.5.0 | 0.6.0 |
|---|---|---|
| Pages rendables | toute page des domaines de l'instance | les mêmes, ou seulement `render_pages` si l'instance le renseigne |
| Page hors de `render_pages`, au départ ou à l'arrivée | sans objet | `destination_denied` |
| Champ de mot de passe | pas de refus propre | `authentication_required`, seulement avec `render_pages` |
| Widget Turnstile à clé d'essai | `human_verification` | accepté seulement avec `render_turnstile_test: true` |
| Attente après chargement | aucune | `render_wait_seconds`, 0 à 10 |
| Widget ou captcha réel | `human_verification` | `human_verification` |

Une instance sans ces réglages se comporte comme en 0.5.0.

## Ce que le plugin doit faire

Dans `resolve(release, candidate)`, et dans cet ordre :

1. `self.http.clear_cookies()`, puis un GET de l'adresse **du candidat** avec
   `self.http`. Pas de recherche relancée, pas d'autre adresse ni d'autre miroir.
2. Traiter la réponse directe avant tout rendu : 404 ou 410 en `UNAVAILABLE` ;
   429 en `ProviderOperationError(reason="rate_limited", retry_after=…)` ; autre
   statut, page tronquée ou non HTML en `http_error` ; vérification humaine en
   `InteractionRequired` ; destination déjà présente : la contrôler, sans rendu.
3. Exiger un marqueur métier positif de la coquille JavaScript, pour **cette**
   édition, au même chemin. Sinon `EXTERNAL` (`signature_absente`).
4. `await self.context.renderer.capability(page.url)`, puis, si `allowed`,
   `await self.context.renderer.render(page)` avec l'objet `Fetched` d'origine.
   Un seul rendu par tentative, aucune boucle, aucun appel direct à turnsolver.
5. N'accepter le résultat que si `ok`, même origine et même chemin, marqueur
   absent du HTML initial, même édition, révision, saison, épisode et type. Sinon
   `ERROR` (`contrat_modifie`) : aucune substitution d'édition ni de miroir.
6. Contrôler la destination (schéma, hébergeur, nom) et rendre
   `Resolution(state=HOSTER_LINK, url=…, size=…)`.

Exemple exécutable :
[`examples/providers/recette_coquille/provider.py`](../examples/providers/recette_coquille/provider.py).

Le bridge appelle `resolve` à la vérification pendant la recherche, puis à la
remise. La même chaîne sert aux deux ; `get_links` ne fait que désigner la page.
Une logique commune à plusieurs sources se factorise dans le plugin ; seuls le
marqueur et les contrôles propres à chaque site changent.

## Interfaces

Imports depuis `ddl_bridge.sdk` seulement.

```python
class PageRenderer(Protocol):               # self.context.renderer, ou None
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
    ok: bool                                # propriété
    def text(self) -> str

class InteractionSignal(BaseModel):
    stage: Literal["search", "login", "details", "links", "resolve"]
    reason: Literal["human_verification", "session_expired", "authentication_required"]
    http_status: int | None = None
    expires_at: float | None = None

class OperationSignal(BaseModel):
    stage: Literal["search", "login", "details", "links", "resolve"]
    reason: Literal["validation_failed", "forbidden", "unauthorized", "rate_limited",
                    "invalid_json", "http_error", "render_failed", "network", "timeout"]
    http_status: int | None = None
    retry_after: float | None = None
    render_failure: RenderFailure | None = None
```

`RenderFailure` : `disabled`, `instance_denied`, `unsafe_egress`,
`destination_denied`, `not_html`, `http_error`, `human_verification`,
`authentication_required`, `rate_limited`, `unavailable`, `timeout`,
`invalid_response`, `too_large`.

- `render` retourne les échecs attendus, il ne les lève pas. Convertissez
  `human_verification` en `InteractionRequired`, et les autres en
  `ProviderOperationError(reason="render_failed", render_failure=…)`.
- `source` : GET en 200, HTML complet, sans cookie ni identifiant sur toute la
  chaîne de redirections ; adresse sans fragment ni paramètre ressemblant à un
  secret. DOM limité à 512 Kio.
- Un échec n'est jamais une liste vide.

## Configuration de l'instance (côté installation, pas côté plugin)

```yaml
- id: MA_SOURCE
  type: MON_PLUGIN
  enabled: true
  trusted: true
  allow_render: true
  render_pages: ["https://domaine.example/intermediaire/"]
  render_wait_seconds: 2
  config: {}                      # selon votre modèle
```

Le plugin ne lit ni n'impose ces réglages. Déclarez dans le manifeste ou dans
`domains` tous les domaines dont la page a besoin.

## Essais attendus du plugin

Avec le vrai registre et un faux navigateur **annoncé comme simulé**, puis avec
un vrai turnsolver : rendu appelé seulement après la signature ; direct et
page protégée sans rendu ; 302 vers 404 distinct d'une vérification humaine ;
grille vide ; 429 avec `Retry-After` ; édition ou révision changée ; miroir sain
conservé quand un autre échoue ; aucun second envoi après une réponse perdue.

## Limites

- Le plugin ne résout aucun défi : seul turnsolver en traite.
- Le navigateur n'a ni session ni cookie : une page privée ne se rend pas.
- `render_pages` contrôle la page demandée et la page d'arrivée, pas les
  redirections intermédiaires d'un même domaine.
- Vérifié avec des fournisseurs et des sites fictifs, pas avec votre plugin ni
  avec un site réel.
