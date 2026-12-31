# turnsolver : le service solver (facultatif)

[turnsolver](https://github.com/cerede2000/turnsolver) est le seul point
d'entrée du bridge pour le rendu de pages, la résolution de liens protégés, les
jetons de challenge et les addons (D129). Il remplace FlareSolverr depuis la
0.10.0. Sans lui, ou quand il tombe, le bridge continue de fonctionner.

Contrats utilisés, lus dans turnsolver 0.2 : `GET /health`, `POST /v1`
(`request.get`, `request.post`, sessions), `POST /resolve`,
`POST /loadix/turnstile`, `POST /loadix/login` et les endpoints d'addons.

## Ce qu'il faut savoir avant de l'activer

- **Le JavaScript d'une page n'est exécuté que derrière un écran de
  vérification.** turnsolver lit d'abord la page par un client HTTP ; il ne lance
  son navigateur que s'il y reconnaît un défi. Le bridge demande l'exécution
  (`forceBrowser`, `waitInSeconds`), mais turnsolver 0.2 ignore ces champs. Une
  page qui n'a besoin que de JavaScript revient donc non exécutée : le bridge
  répond `rendu_indisponible` (`javascript_non_execute`), jamais « aucun
  résultat ». `render_wait_seconds` est sans effet pour la même raison.
- **turnsolver n'a ni filtre réseau ni isolation.** Son navigateur charge
  librement les sous-ressources et suit les redirections : une page hostile peut
  lui faire joindre votre réseau. Le bridge ne contrôle que l'adresse demandée
  et l'adresse finale. N'activez `allow_render` que pour des sites que vous
  choisissez, et donnez à turnsolver un réseau sans autre service sensible.
- **Son API n'a aucune authentification.** Ne publiez jamais le port 8191.
- **Un widget Turnstile dans une page de contenu n'est pas passé** par le rendu :
  turnsolver ne traite que les écrans de vérification. La page reste une
  vérification humaine. `turnstile_token` ne sert aujourd'hui que pour les sites
  dont le widget se charge sur `/auth/login` (endpoint `/loadix/turnstile`).

## Réglages

```yaml
environment:
  SOLVER_ENABLED: "true"
  SOLVER_URL: "http://turnsolver:8191"
  SOLVER_TIMEOUT_MS: "60000"        # budget d'un rendu (1 à 180000)
  SOLVER_MAX_CONCURRENCY: "2"       # demandes simultanées (1 à 16)
```

Puis, dans `providers.yaml`, sur chaque fournisseur qui en a besoin :

```yaml
    allow_render: true
```

Ces variables sont lues au démarrage ; `allow_render` et les domaines se
rechargent à chaud. `SOLVER_MAX_CONCURRENCY` ne doit pas dépasser
`TURNSOLVER_MAX_BROWSERS`.

Une page derrière un défi demande souvent plus de temps qu'une recherche
ordinaire : relevez au besoin `timeout_seconds` du fournisseur et
`SEARCH_BUDGET_SECONDS`.

### Depuis FlareSolverr

`FLARESOLVERR_ENABLED=true` active encore le solver (avec un avertissement) tant
que `SOLVER_ENABLED` n'est pas défini. Les autres `FLARESOLVERR_*` sont ignorées
et signalées au démarrage : l'adresse de FlareSolverr n'est pas celle de
turnsolver. `render_turnstile_test` est accepté et sans effet.

## Démarrer le service

Avec le profil Compose fourni :

```bash
docker compose --profile solver up -d
```

Avec un turnsolver déjà installé : mettez le bridge sur son réseau Docker
(`external: true`) et donnez son nom dans `SOLVER_URL`. Ne publiez pas son port.

Le cache des liens dl-protect est celui de turnsolver (`/data/dlprotect-cache`,
à monter sur un volume pour le garder). Son cache **distant** est désactivé par
défaut : l'activer envoie vos liens à un tiers.

## Essayer

```bash
docker compose exec ddl-bridge ddl-bridge renderer-test
```

```
ok    dns          turnsolver
ok    connexion    port 8191
ok    api          version 0.2.1
ok    addons       dlprotect, loadix, turnstile
```

La console (« Tester le rendu ») fait le même essai. Il ne prouve pas qu'une
page sera exécutée. Pour l'accès d'un fournisseur à l'une de ses pages :

```bash
docker compose exec ddl-bridge ddl-bridge renderer-test \
  --provider MON_FOURNISSEUR --url https://site.example/page
```

`render-check` répond `ok` seulement si le texte `--marker` manque dans la page
directe et apparaît après rendu :

```bash
docker compose exec ddl-bridge ddl-bridge render-check \
  --provider MON_FOURNISSEUR --url https://site.example/page --marker TEXTE
```

| Étape en échec | Cause probable |
|---|---|
| `configuration` | `SOLVER_ENABLED` n'est pas à `true` |
| `dns` | le bridge n'est pas sur le même réseau Docker, ou le nom est faux |
| `connexion` | turnsolver arrêté, ou mauvais port |
| `api` | ce n'est pas turnsolver |

## Droits d'une instance

Sans `allow_render: true`, aucun appel au solver. Avec lui :

| Appel | Contrôle |
|---|---|
| `render` | adresse dans les domaines de l'instance (et `render_pages` s'il y en a) ; adresse finale recontrôlée |
| `turnstile_token` | site dans les domaines de l'instance |
| `resolve_link` | adresse `http(s)` sans identifiants ; turnsolver n'accepte que `dl-protect.*` |
| `addon_call` | endpoint d'addon seulement : `/v1`, `/health` et la documentation sont refusés |

Aucune destination interne non déclarée, aucun port inhabituel, aucune adresse
portant un paramètre qui ressemble à un secret (`sid`, `token`, `apikey`…),
jamais l'adresse de turnsolver lui-même. Le corps d'un `addon_call` appartient
au plugin, code de confiance : le bridge ne l'inspecte pas.

`render_pages` : 20 pages au plus ; une entrée finissant par `/` couvre ce qui
est dessous ; `https` hors `private_hosts` ; sans paramètre, identifiant ni
fragment.

## Ce que fait le rendu

- Une réponse directe 401 ou 429 n'est jamais confiée au solver ; une page
  ordinaire ne l'est qu'après un GET anonyme en 200.
- Un **écran de vérification** (page d'attente Cloudflare, 403 ou 503 à défi)
  est confié au solver quel que soit son statut : c'est son rôle.
- S'il reste un écran de vérification après lui, la page est refusée
  (`human_verification`) et l'hôte ne lui est plus présenté pendant 10 minutes
  pour cette instance. Confirmer l'intervention dans la console lève l'attente.
- Aucun cookie, en-tête ni session du fournisseur n'est envoyé par le rendu.
  Une page réservée à un utilisateur connecté ne peut pas être rendue.

## Pour un plugin (SDK 2.0)

`context.solver` vaut `None` sans solver configuré. `context.renderer` (SDK 1.1
à 1.3) reste disponible et délègue à `context.solver`.

```python
solver = self.context.solver
if solver is None:
    ...  # dire que le service manque, pas « aucun résultat »

rendered = await solver.render(page)  # page : le Fetched d'un GET anonyme
link = await solver.resolve_link(url)  # link.ok, link.resolved_url, link.error
token = await solver.turnstile_token(site)  # lève SolverError
data = await solver.addon_call("monaddon", "/monaddon/chose", {"a": 1})
```

`render` et `resolve_link` rendent leurs échecs ; `turnstile_token` et
`addon_call` lèvent `SolverError(reason, status)`. Un addon ajouté à turnsolver
ne demande aucune modification du bridge : le plugin donne son endpoint.

## Quand ça échoue

Une panne du solver n'est jamais comptée comme « aucun résultat » ni reprochée
au fournisseur. La réponse est gardée `CACHE_TTL_ERROR` (60 s).

| Situation | Code | Effet |
|---|---|---|
| service injoignable, muet ou hors contrat | `rendu_indisponible` | après trois fois, suspendu 60 s, puis jusqu'à 10 min |
| page non chargée, trop grosse, trop lente, non exécutée | `rendu_indisponible` | le service n'est pas suspendu |
| rendu non autorisé | `rendu_refuse` | aucun appel |
| 401, 403, 429 sur la page | `auth`, `forbidden`, `rate_limited` | comme pour un appel direct |
| vérification non passée | `verification_required` | demande visible dans la console |

La console montre par fournisseur les domaines, les rendus, les autres appels,
les refus et le dernier rendu.

## Essais

`lab/turnsolver_test.sh` essaie l'image du bridge face à la vraie image de
turnsolver. `lab/recette_test.sh` rejoue la chaîne complète sur cinq faux sites
avec un **double** de turnsolver : elle prouve la logique du bridge, pas
l'exécution de JavaScript.
\n
## Files d'attente et appels longs

`SOLVER_MAX_CONCURRENCY` borne les demandes simultanées. `resolve_link`,
`turnstile_token` et `addon_call` peuvent durer plusieurs minutes : avec au
moins deux voies, ils en laissent toujours une aux rendus. Le plugin, lui, reste
borné par le délai de son fournisseur (60 s au plus) : passé ce délai il reçoit
`delai_restant_insuffisant`, mais la demande se poursuit chez turnsolver et
garde sa voie jusqu'à sa réponse.

`/resolve` et `/loadix/turnstile` ne passent pas par `addon_call` : utiliser
`resolve_link` et `turnstile_token`. Un écran de vérification opposé à un POST
n'est pas confié au solver, qui ne sait faire qu'un GET.
