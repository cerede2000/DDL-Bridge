# FlareSolverr : rendu JavaScript facultatif

Le bridge sait confier à un FlareSolverr l'affichage d'une page qui a besoin de
JavaScript. Il peut s'agir du vôtre, déjà utilisé par d'autres services : le
bridge ne le configure pas et ne le redémarre pas. Sans FlareSolverr, ou
quand il tombe, le bridge continue de fonctionner.

API utilisée et vérifiée : **FlareSolverr 3.5.2** (`GET /`, `POST /v1` avec
`sessions.list` et `request.get`). Un autre logiciel qui imite cette API n'a pas
été essayé.

## Réglages

```yaml
environment:
  FLARESOLVERR_ENABLED: "true"
  FLARESOLVERR_URL: "http://flaresolverr:8191/v1"
  FLARESOLVERR_TIMEOUT_MS: "20000"
  FLARESOLVERR_MAX_CONCURRENCY: "1"
  # FLARESOLVERR_ALLOWED_HOSTS: "site.example,autre.example"   # facultatif
```

Puis, dans `providers.yaml`, sur chaque fournisseur qui en a besoin :

```yaml
    allow_render: true
```

Ces variables sont lues au démarrage : les changer demande de recréer le
conteneur. `allow_render` et les domaines se rechargent à chaud.

## Domaines autorisés

Rien à redéclarer. Chaque instance de fournisseur active avec `allow_render: true`
peut faire rendre **ses propres** domaines : ceux de son manifeste, de `domains`,
de `private_hosts` et de l'adresse configurée d'une intégration.

| `FLARESOLVERR_ALLOWED_HOSTS` | Effet |
|---|---|
| absente ou vide | les domaines de chaque fournisseur |
| renseignée | l'intersection ; elle n'ajoute jamais un domaine |

- Un fournisseur ne peut pas demander le domaine d'un autre.
- Une page intermédiaire située sur un **autre** domaine (un protecteur de
  liens, par exemple) n'est pas rendue tant que ce domaine n'est pas dans les
  `domains` de l'instance. La console compte le refus. La 0.3.0 la rendait quand
  `FLARESOLVERR_ALLOWED_HOSTS` la nommait.
- Ajouter ou retirer `allow_render` ne renouvelle pas les releases ; changer
  `domains`, si.
- Désactiver un fournisseur, retirer `allow_render` ou changer ses domaines
  retire l'autorisation au rechargement, y compris pour un appel en attente.
- Aucune adresse interne non déclarée, avant le rendu comme après les
  redirections ; l'adresse de FlareSolverr lui-même n'est jamais une cible.

**Limite.** Le navigateur a sa propre résolution DNS et charge seul ses
sous-ressources. Ces contrôles ne remplacent pas un filtrage réseau. Avec un
FlareSolverr externe, rien ne filtre ce que la page elle-même appelle. Le profil
Compose `browser` (FlareSolverr isolé derrière `egress`) filtre ; il exige alors
`FLARESOLVERR_ALLOWED_HOSTS`, qui sert aussi de liste au proxy.

## Ce qui n'est jamais fait

- Une réponse directe 401, 403, 429 ou une vérification humaine n'est pas
  envoyée au navigateur.
- FlareSolverr sait passer certains défis Cloudflare de lui-même : quand il dit
  l'avoir fait (« Challenge solved! »), **le résultat est jeté** et la source est
  signalée en vérification humaine. Une source protégée par un tel défi ne
  fonctionnera donc pas par ce moyen.
- Aucun cookie, en-tête, jeton de session ou de clearance n'est transmis ni
  repris. Une page qui ne s'affiche qu'à un utilisateur connecté ne peut pas être
  rendue : le bridge le dit (`session_non_transmise`) au lieu d'annoncer « aucun
  résultat ».
- L'adresse demandée part telle quelle à FlareSolverr, qui la journalise. Un
  fournisseur ne doit pas faire rendre une adresse contenant un secret.

FlareSolverr seul ne permet pas de résoudre un CAPTCHA à la main, et le
navigateur manuel (facultatif, voir `ADMIN.md`) n'est plus nécessaire.

## Essayer

Depuis le conteneur déployé :

```bash
docker compose exec ddl-bridge ddl-bridge renderer-test
```

```
ok    dns          flaresolverr
ok    connexion    port 8191
ok    api          version 3.5.2
ok    rendu
ok    javascript   script exécuté
```

La page d'essai est fabriquée par le bridge (`data:`) : elle n'exige aucun accès
à un site. La console (tableau de bord, « Tester le rendu ») fait le même essai.
Pour vérifier l'accès d'un fournisseur à l'une de ses pages :

```bash
docker compose exec ddl-bridge ddl-bridge renderer-test \
  --provider MON_FOURNISSEUR --url https://site.example/page
```

| Étape en échec | Cause probable |
|---|---|
| `dns` | le bridge n'est pas sur le même réseau Docker, ou le nom est faux |
| `connexion` | FlareSolverr arrêté, ou mauvais port |
| `api` | ce n'est pas FlareSolverr, ou l'adresse ne finit pas par `/v1` |
| `rendu` | le navigateur de FlareSolverr ne démarre pas (voir ses journaux) |
| `javascript` | la page revient sans que son script ait tourné |

## Réseau Docker

Le bridge doit joindre FlareSolverr par son nom sur un réseau commun. Ne publiez
pas le port 8191 pour cela. Trouvez d'abord ce qui existe :

```bash
docker ps --format '{{.Names}}\t{{.Image}}' | grep -i flaresolverr
docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' NOM_DU_CONTENEUR
```

- Si le conteneur est sur un réseau créé par vous ou par Compose, ajoutez ce
  réseau, déclaré `external: true`, au service `ddl-bridge`.
- S'il n'est que sur `bridge` (le réseau par défaut, sans résolution de noms),
  créez un réseau et branchez-y FlareSolverr sans le recréer :
  `docker network create ddl-rendu && docker network connect ddl-rendu NOM`.
  Ce branchement disparaît si FlareSolverr est recréé : ajoutez alors le réseau
  dans son Compose.
- Le nom dans `FLARESOLVERR_URL` est celui du conteneur (ou du service).

## Quand ça échoue

Une page non rendue n'est jamais comptée comme « aucun résultat », et une panne
de FlareSolverr n'est pas reprochée au fournisseur. Comme toute erreur, la
réponse est gardée 60 s (`CACHE_TTL_ERROR`) : la même recherche n'interroge de
nouveau la source qu'ensuite.

| Situation | Ce que voit la recherche | Effet |
|---|---|---|
| service injoignable ou muet | `rendu_indisponible` | après trois fois, rendu suspendu 60 s, puis jusqu'à 10 min |
| page non chargée, trop grosse (> 4 Mio), trop lente | `rendu_indisponible` | le service n'est pas suspendu |
| rendu non autorisé | `rendu_refuse` | aucun appel |
| 401, 403, 429 sur la page | erreur `auth`, `forbidden`, `rate_limited` | le fournisseur est suspendu comme pour un appel direct |
| vérification humaine | `verification_required` | demande visible dans la console ; les autres sources continuent |

La console montre pour chaque fournisseur les domaines effectifs, le nombre de
rendus, les refus et leur raison, et le dernier appel.
