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
  # FLARESOLVERR_PROXY_HOST: "ddl-bridge"                      # facultatif
```

Puis, dans `providers.yaml`, sur chaque fournisseur qui en a besoin :

```yaml
    allow_render: true
```

Ces variables sont lues au démarrage : les changer demande de recréer le
conteneur. `allow_render` et les domaines se rechargent à chaud.

## Le filtre réseau imposé au navigateur

À chaque rendu, le bridge donne à FlareSolverr un proxy qui est le sien
(champ `proxy` de `request.get`, vérifié sur la 3.5.2). Tout ce que le
navigateur demande passe par lui : la page, ses redirections, ses images, ses
appels réseau et ses WebSocket.

- Seuls les domaines **de l'instance qui demande** passent. Chaque rendu a un
  port neuf, choisi par le système et fermé avec lui : un navigateur resté en
  vie n'hérite pas des droits du rendu suivant.
- Le filtre résout lui-même les noms et se connecte à l'adresse qu'il vient de
  vérifier : pas de redirection ni de « DNS rebinding » vers votre réseau.
- Seule l'adresse de FlareSolverr peut l'utiliser, et seulement pendant un rendu,
  dans la limite de 64 connexions et 32 Mio par rendu.
- Ports 80 et 443, sauf pour un hôte déclaré dans `private_hosts`.
- **Un résultat dont la page n'est pas passée par le filtre est jeté**
  (`unsafe_egress`). Rien n'est à déclarer : la preuve est le trafic lui-même.

Il n'y a rien à configurer si les deux conteneurs partagent un réseau Docker :
le bridge annonce sa propre adresse sur ce réseau. `FLARESOLVERR_PROXY_HOST`
(un nom ou une adresse, sans port) sert seulement quand FlareSolverr doit
joindre le bridge par un autre nom. **Ne publiez aucun port pour le filtre** :
il ne sert que sur le réseau partagé. Votre FlareSolverr n'est pas
reconfiguré : ce proxy ne vaut que pour les demandes du bridge.

### Ce que le filtre ne couvre pas

Chromium n'envoie jamais certaines choses à un proxy, et FlareSolverr ne permet
pas de le lui imposer :

- la boucle locale **du conteneur FlareSolverr** (`127.0.0.1`, `localhost`) et
  les adresses `169.254.x.x` écrites telles quelles ;
- le trafic UDP de WebRTC.

Une page hostile sur un domaine autorisé pourrait donc y envoyer une requête à
l'aveugle. Elle n'en lit pas la réponse (règles d'origine du navigateur), ne
peut pas commander l'API de FlareSolverr (elle refuse le JSON d'une autre
origine), et un résultat dont l'adresse finale n'est pas passée par le filtre
est jeté. Si cela ne
suffit pas, isolez FlareSolverr sur un réseau sans autre service (profil Compose
`browser`). N'activez `allow_render` que pour des sites que vous choisissez.

## Domaines autorisés

Rien à redéclarer. Chaque instance de fournisseur active avec `allow_render: true`
peut faire rendre **ses propres** domaines : ceux de son manifeste, de `domains`,
de `private_hosts` et de l'adresse configurée d'une intégration.

| `FLARESOLVERR_ALLOWED_HOSTS` | Effet |
|---|---|
| absente ou vide | les domaines de chaque fournisseur |
| renseignée | l'intersection ; elle n'ajoute jamais un domaine |

- Un fournisseur ne peut pas demander le domaine d'un autre.
- **Déclarez tous les domaines dont la page a besoin** (CDN de scripts, API) :
  les autres sont refusés par le filtre, et la page peut alors rester vide.
  `renderer-test --provider` et `render-check` les nomment.
- Une page intermédiaire située sur un autre domaine (un protecteur de liens,
  par exemple) n'est pas rendue tant que ce domaine n'est pas dans les `domains`
  de l'instance. La console compte le refus. La 0.3.0 la rendait quand
  `FLARESOLVERR_ALLOWED_HOSTS` la nommait.
- Ajouter ou retirer `allow_render` ne renouvelle pas les releases ; changer
  `domains`, si.
- Désactiver un fournisseur, retirer `allow_render` ou changer ses domaines
  retire l'autorisation au rechargement, y compris pour un appel en attente.
- Aucune adresse interne non déclarée ; l'adresse de FlareSolverr lui-même n'est
  jamais une cible.

## Restreindre le rendu à des pages désignées

Trois réglages facultatifs de l'instance, dans `providers.yaml`. Sans eux, rien
ne change par rapport à la 0.5.0.

```yaml
    allow_render: true
    render_pages: ["https://site.example/intermediaire/"]
    render_wait_seconds: 2          # 0 à 10
    render_turnstile_test: false    # recette seulement
```

- `render_pages` : les seules pages que l'instance peut faire rendre, 20 au plus.
  Une entrée finissant par `/` couvre ce qui est dessous, les autres désignent
  une page exacte ; même schéma, même hôte, même port. Elle doit être dans les
  domaines de l'instance, en `https` (sauf hôte de `private_hosts`), sans
  identifiants, paramètre ni fragment. Une adresse ambiguë (`..`, `..;`, barre
  encodée, double encodage) est refusée. Une page à champ de mot de passe n'est
  alors jamais confiée au navigateur.
- La restriction porte sur la page demandée et sur la page d'arrivée. Une
  redirection intermédiaire sur le même domaine n'est pas vue : le filtre
  contrôle les domaines, pas les chemins d'une connexion chiffrée.
- `render_wait_seconds` : attente du navigateur avant de relire la page, pour un
  script qui écrit après le chargement. Elle est prise sur
  `FLARESOLVERR_TIMEOUT_MS` et sur le délai de la demande.
- `render_turnstile_test` : accepte le seul widget Turnstile portant une clé
  d'essai officielle « toujours réussie » de Cloudflare
  (`1x00000000000000000000AA` ou `…BB`), qui ne protège rien. Il demande
  `allow_render` et `render_pages`. Toute autre clé, un widget sans clé écrite en
  clair, un autre captcha, un jeton qui n'est pas le jeton factice ou un défi
  Cloudflare restent une vérification humaine. Le bridge ne résout et ne rejoue
  aucun défi.

Avec le vrai widget, `challenges.cloudflare.com` doit figurer dans les `domains`
de l'instance, sinon le filtre bloque son script.

Essai de bout en bout, sur cinq faux sites : `lab/recette_test.sh`
([VALIDATION.md](VALIDATION.md)). Pour le rejouer avec un FlareSolverr déjà en
service, sans le modifier : un projet Compose jetable démarre un bridge, les
faux sites et un faux RDT, et seul ce bridge lui parle, à travers son filtre.
Depuis une copie du dépôt :

```bash
RECETTE_FLARESOLVERR_NETWORK=NOM_DU_RESEAU \
RECETTE_FLARESOLVERR_CONTAINER=ddlflaresolverr \
DDL_BRIDGE_IMAGE=ghcr.io/cerede2000/ddl-bridge-fr:sha-XXXXXXX \
lab/recette_test.sh
```

Le résultat attendu finit par `recette : OK`. Avec `RECETTE_TURNSTILE=reel` en
plus, le vrai script de Cloudflare est chargé avec la clé d'essai (le réseau
doit joindre Internet). Cette variante n'a pas été essayée à travers le filtre.

## Ce qui n'est jamais fait

- Seule une page HTML publique, obtenue en 200 par un GET sans cookie ni
  identifiant, est confiée au navigateur. Une réponse 401, 403, 429 ou une
  vérification humaine ne l'est pas (seule exception : la clé d'essai ci-dessus).
- Un service de vérification (Turnstile, hCaptcha, reCAPTCHA, Arkose, GeeTest,
  DataDome) n'est jamais chargé. Une page qui le demande est refusée
  (`interaction_required`), même si le reste semble complet, et l'hôte n'est plus
  présenté au service de rendu pendant 10 minutes
  (`verification_humaine_recente`). Confirmer l'intervention dans la console
  lève cette attente. Exception : une instance de recette à clés
  d'essai.
- FlareSolverr sait passer certains défis Cloudflare de lui-même : quand il dit
  l'avoir fait (« Challenge solved! »), **le résultat est jeté** et la source est
  signalée en vérification humaine. Une source protégée par un tel défi ne
  fonctionnera donc pas par ce moyen.
- Limite : FlareSolverr n'offre aucun réglage pour ne pas résoudre, et un défi
  servi par le site lui-même ne peut pas être filtré en HTTPS. Le bridge ne
  confie au navigateur que des pages dont le GET direct n'en montre pas ; si le
  site en oppose un au navigateur seul, FlareSolverr peut le passer avant que le
  bridge jette le résultat. Aucun cookie obtenu n'est repris.
- Aucun cookie, en-tête, jeton de session ou de clearance n'est transmis ni
  repris. Une page réservée à un utilisateur connecté ne peut pas être rendue :
  le bridge le dit au lieu d'annoncer « aucun résultat ».
- L'adresse demandée part telle quelle à FlareSolverr, qui la journalise. Une
  adresse avec identifiants, fragment ou paramètre qui ressemble à un secret
  (`sid`, `token`, `apikey`, `ticket`, `sig`, `;jsessionid=`…) est refusée.

FlareSolverr ne permet pas de résoudre un CAPTCHA à la main : la console
propose d'ouvrir la page officielle dans votre navigateur (voir `ADMIN.md`).

## Essayer

Depuis le conteneur déployé :

```bash
docker compose exec ddl-bridge ddl-bridge renderer-test
```

```
ok    dns          flaresolverr
ok    connexion    port 8191
ok    api          version 3.5.2
ok    filtre       http://172.18.0.3:40213
ok    rendu
ok    javascript   script exécuté
```

La page d'essai est fabriquée par le filtre du bridge : elle n'exige aucun accès
à un site. La console (tableau de bord, « Tester le rendu ») fait le même essai.
Pour vérifier l'accès d'un fournisseur à l'une de ses pages :

```bash
docker compose exec ddl-bridge ddl-bridge renderer-test \
  --provider MON_FOURNISSEUR --url https://site.example/page
```

`render-check` fait la recette d'une page connue, sans RDT ni secret, et répond
en JSON : `ok` seulement si le texte `--marker` manque dans la page directe et
apparaît après rendu.

```bash
docker compose exec ddl-bridge ddl-bridge render-check \
  --provider MON_FOURNISSEUR --url https://site.example/page --marker TEXTE
```

| Étape en échec | Cause probable |
|---|---|
| `dns` | le bridge n'est pas sur le même réseau Docker, ou le nom est faux |
| `connexion` | FlareSolverr arrêté, ou mauvais port |
| `api` | ce n'est pas FlareSolverr, ou l'adresse ne finit pas par `/v1` |
| `filtre` | FlareSolverr ne joint pas le bridge, ou se présente avec une autre adresse (le détail la donne) |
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
| service injoignable, ou muet sans avoir demandé la page | `rendu_indisponible` | après trois fois, rendu suspendu 60 s, puis jusqu'à 10 min |
| page non chargée, trop grosse (DOM > 512 Kio), trop lente ou qui ne finit pas | `rendu_indisponible` | le service n'est pas suspendu |
| page pas passée par le filtre | `rendu_indisponible` (`unsafe_egress`) | résultat jeté, rendu suspendu après trois fois |
| rendu non autorisé | `rendu_refuse` | aucun appel |
| 401, 403, 429 sur la page | erreur `auth`, `forbidden`, `rate_limited` | le fournisseur est suspendu comme pour un appel direct |
| vérification humaine | `verification_required` | demande visible dans la console ; les autres sources continuent |

La console montre pour chaque fournisseur les domaines effectifs, le nombre de
rendus, les refus et leur raison, et le dernier appel.
