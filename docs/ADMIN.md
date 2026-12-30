# Console d'administration

> **Architecture cible du 30/12/2026 :** voir [ARCHITECTURE.md](ARCHITECTURE.md). Le Bridge
> ne transporte plus aucun média dans la cible ; les fonctions de proxy,
> cache vidéo et intégration directe MediaFlow de la candidate 0.7.0 sont
> historiques, en attente de retrait du code. Ne pas les activer.
> Les descriptions et tests historiques ne constituent pas une validation
> du futur parcours AIOStreams.

`http://<hôte>:<port>/admin/` (avec le préfixe de `PUBLIC_URL` derrière un proxy).
La clé est `ADMIN_API_KEY`, ou celle générée au premier démarrage :

```bash
docker compose exec ddl-bridge ddl-bridge keys      # « Clé de diagnostic »
```

`ADMIN_UI_ENABLED=false` retire toutes les routes `/admin`.
`ADMIN_SESSION_TTL` : durée d'une session (8 h). Un redémarrage déconnecte.

## Pages

| Page | Contenu et actions |
|---|---|
| Tableau de bord | version et commit, ancienneté, SQLite, fournisseurs, recherches, latences, cache, erreurs, intégrations, remises, rechargement |
| Fournisseurs | santé, coupe-circuit, HTTP demandé et négocié, compteurs, configuration (valeurs sensibles masquées) ; test explicite, réinitialisation du circuit |
| Recherche | même moteur que Newznab et Stremio : critères, bilan par source, classement expliqué, résultats écartés et pourquoi ; vérification facultative des liens |
| Cache | liste filtrable, statistiques, suppression d'une entrée, invalidation par fournisseur ou média, purge des expirées |
| Profils | profils effectifs, comparaison, vérification, enregistrement ou export |
| RDT Client | état, débrideur et hébergeurs découverts, test de connexion, historique des remises, relecture de l'avancement d'une tâche ; préqualification : état du compte, appels et constats, sans adresse |
| Stream | compte AllDebrid, sources, cache disque, lecteurs, refus et dernières demandes de lecture, sans titre ni adresse |
| Maintenance | base, réglages effectifs, journal d'administration, export de diagnostic |

La console observe RDT : elle ne crée, n'alimente et ne relance aucune tâche.
Une purge ne touche que le cache des recherches, jamais les releases, les NZB
émis ni les remises.

## Diagnostic sans publication

La recherche de diagnostic et le test d'un fournisseur interrogent la source
avec le même moteur, mais n'écrivent rien de ce que les sorties lisent :

- ni index des releases, donc rien dans le flux des nouveautés, aucun GUID
  modifié et aucune édition retirée, même si la source a changé de fichier ;
- ni NZB, ni remise, ni appel d'écriture vers RDT, ni webhook ;
- ni cache persistant, ni verdict de lien, ni taille de référence.

Elle peut **lire** le cache d'une recherche déjà faite par Sonarr, Radarr ou
Stremio. Ses propres réponses restent en mémoire (100 au plus, mêmes durées) et
disparaissent au redémarrage. Une recherche opérationnelle qui suit interroge la
source et publie normalement. Ses appels sont comptés à part.

Elle appelle réellement la source : un refus d'accès ou une limite de débit
constatés suspendent la source comme pour toute recherche.

## Modifier les profils depuis la console

`/config` reste en lecture seule : sans dossier dédié, la console permet de
préparer, vérifier et exporter le fichier. Pour enregistrer directement, donnez
au bridge un dossier **réservé aux profils** :

```yaml
services:
  ddl-bridge:
    environment:
      PROFILES_DIR: /profiles
    volumes:
      - data:/data                    # inchangé
      - ./config:/config:ro           # inchangé : reste en lecture seule
      - ./profiles:/profiles
```

```bash
mkdir -p profiles && sudo chown 10001:10001 profiles
docker compose up -d ddl-bridge
```

Avec le `compose.yaml` du dépôt : `docker compose -f compose.yaml -f
compose.profiles.yaml up -d`. Un `docker compose up -d` sans les deux `-f`
retire le dossier dédié : définissez `COMPOSE_FILE` dans `.env` ou reportez ces
lignes dans votre fichier. Les scripts de `scripts/stack/` reprennent seuls les
fichiers du conteneur.

- Tant que `/profiles/profiles.yaml` n'existe pas, `/config/profiles.yaml` reste
  en vigueur. Le premier enregistrement crée le fichier dédié, qui devient
  prioritaire ; `/config` n'est jamais modifié.
- Montez un **dossier**, pas le seul fichier : un fichier monté seul ne peut pas
  être remplacé de façon atomique.
- L'ancien contenu est sauvegardé dans `/data/backups` (20 versions), les
  commentaires sont conservés, le rechargement à chaud applique le changement.
- La console n'écrit pas à travers un lien symbolique qui sort de son dossier ou
  qui désigne `providers.yaml` ou un plugin. Elle refuse les alias YAML et les
  fichiers de plus de 128 Kio.

Sans `PROFILES_DIR`, rendre tout `/config` accessible en écriture fonctionne
encore, mais donne aussi au conteneur le droit de modifier `providers.yaml` et
les plugins Python : préférez le dossier dédié.

## Sécurité

- Session par cookie `HttpOnly`, `SameSite=Strict` ; jeton CSRF sur les
  écritures. Les scripts utilisent l'en-tête `X-Api-Key`. Pas de clé dans l'URL.
- Huit essais de clé ratés par minute et par adresse (commun avec
  `/diagnostics`). Derrière un reverse proxy, indiquer son adresse dans
  `FORWARDED_ALLOW_IPS` (jamais `*`) pour que les adresses des clients soient
  distinguées ; sinon des essais ratés peuvent vous bloquer une minute.
- En HTTP simple, la clé et le cookie circulent en clair sur le réseau :
  réserver l'accès à un réseau de confiance ou passer par HTTPS.
- Si le bridge est publié sur Internet pour Stremio, **n'exposez pas `/admin`
  ni `/diagnostics`** : bloquez ces chemins au proxy.

## Validations officielles

Quand une source exige une action humaine, la page « Validations » la liste.
La console ouvre la page officielle (`interaction_url` du fournisseur) dans
votre navigateur ; la reprise doit être confirmée par le fournisseur. Aucun
cookie ni jeton n'est exporté. Le Chromium embarqué des versions 0.3.x et 0.4.x
a été retiré en 0.5.0.
