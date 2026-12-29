# Navigateur embarqué — lab isolé

Intégré à la version 0.3.0. Ce document remplace le constat « navigateur non
embarqué » de [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md).

Pour une installation réelle, partir de
[examples/compose.ddlbridge.yaml](examples/compose.ddlbridge.yaml) : images
publiées, variables dans le fichier, sans `.env`. La suite décrit un lab
construit sur place.

## Périmètre

La console `/admin/` affiche une vraie session Chromium distante appartenant
au Bridge (images JPEG, souris, clavier, défilement, retour/rechargement).
Il ne s'agit pas d'une iframe du site distant ni d'un simple lien externe.
L'utilisateur interagit manuellement avec la page officielle ; le Bridge
ne résout pas de challenge et ne simule pas de validation. Toute reprise
passe ensuite par les hooks métier du SDK. La session Chromium n'est pas
partagée avec les plugins et aucun cookie/jeton n'est exporté ou importé.
Les plugins réels devront confirmer la reprise par leurs interfaces
autorisées. Cette phase reste distincte.

Architecture :

- Bridge : console existante, contrôle d'accès, CSRF, propriétaire, génération
  et état SQLite ; client interne authentifié.
- manual-browser : processus Chromium neuf par demande, sandbox active,
  aucun profil persistant, images et entrées explicites uniquement.
- manual-egress : seul composant de cette paire connecté à un réseau ayant
  une sortie Internet. Proxy authentifié, CONNECT HTTPS/443 uniquement,
  autorisation signée par session et contrôle des DNS/IP avant connexion
  à une adresse publique vérifiée.
- Pas de port publié pour les deux services, pas d'accès RDT, aucun volume
  de téléchargement partagé. Pas de modification du FlareSolverr existant.
  Les réseaux de contrôle et de sortie intermédiaire sont internes.
- Deux navigateurs au maximum, 2 minutes d'inactivité, 15 minutes au plus
  (ou l'échéance de l'interaction si plus courte). 16 Mio par tunnel et
  64 Mio par session. Pas de média, téléchargement, WebSocket ni service worker.
- Le Bridge révoque immédiatement l'accès local en cas de fermeture,
  déconnexion administrative ou changement de génération. Le navigateur
  ferme aussi côté service. En cas de panne de communication, la fermeture
  distante n'est pas garantie immédiatement ; expiration indépendante.
  Une erreur de fermeture côté Chromium rend le contrôleur indisponible
  jusqu'au redémarrage du service.

## Construction de deux images locales

Exécuter dans une copie Git **isolée** du projet contenant le commit livré,
pas dans /server/stacks/ddlbridge. Docker Compose v2 et Docker BuildKit
sont requis. La construction de Chromium nécessite l'accès aux paquets
Debian, Python et à la distribution Playwright. Ne pas désactiver son
sandbox, ni exécuter le navigateur en root pour pallier un échec.

```bash
set -e
umask 077
export REVISION="$(git rev-parse HEAD)"
export DDL_BRIDGE_IMAGE="ddl-bridge-fr:browser-${REVISION:0:7}"
export DDL_MANUAL_BROWSER_IMAGE="ddl-bridge-manual-browser:${REVISION:0:7}"
export BRIDGE_BIND=127.0.0.1
export BRIDGE_HOST_PORT=18787
export CONFIG_PATH=./config

# Deux clés indépendantes, générées une seule fois.
sudo install -d -m 0700 secrets
for key in manual_browser_key manual_egress_key; do
  if ! sudo test -e "secrets/$key"; then
    openssl rand -hex 32 | sudo tee "secrets/$key" >/dev/null
  fi
  sudo chown 10001:10001 "secrets/$key"
  sudo chmod 0400 "secrets/$key"
done
```

En mode rootless, adapter les UID mappés de l'hôte sans rendre les secrets
lisibles par tous. Conserver les clés à l'écart de Git et des sauvegardes
non chiffrées. La copie de lab doit utiliser un volume de données neuf,
les fournisseurs de démonstration désactivés et aucun secret RDT ou
fournisseur de production. Si une copie de .env existe, ne pas la réutiliser.

```bash
set -e
test ! -e .env
cat > .env <<'ENV'
PUBLIC_URL=http://127.0.0.1:18787
ADMIN_UI_ENABLED=true
RDT_LINK_DELIVERY_ENABLED=false
FLARESOLVERR_ENABLED=false
METADATA_CINEMETA_ENABLED=false
ENV
dc() {
  docker compose -p ddl-browser-lab -f compose.yaml -f compose.manual-browser.yaml "$@"
}
dc config -q
dc build ddl-bridge manual-browser
docker image inspect "$DDL_BRIDGE_IMAGE" --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}'
docker image inspect "$DDL_MANUAL_BROWSER_IMAGE" --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}'
dc up -d --no-build ddl-bridge manual-egress manual-browser
dc ps
curl -fsS http://127.0.0.1:18787/readyz
```

Contrôler avec `dc config` que le Bridge garde ses réseaux d'origine et
rejoint manual-control ; aucun port du navigateur ni du proxy ne doit
être publié. Le healthcheck du sidecar confirme la disponibilité de son
API, pas le lancement de Chromium. Faire en plus le test réel, avec page
HTML synthétique servie par interception locale (aucune source distante) :

```bash
dc run --rm --no-deps \
  -v "$PWD/lab/manual_browser_smoke.py:/smoke.py:ro" \
  --entrypoint /app/.venv/bin/python manual-browser /smoke.py
```

Ce test valide le sandbox, les entrées, la capture et l'isolation des
contextes dans l'image. Le parcours de bout en bout avec le proxy et
un domaine officiel autorisé reste à valider séparément. N'exposer la
console qu'avec son authentification, sur HTTPS pour tout usage distant
avec identifiants ; en lab utiliser un tunnel SSH vers 127.0.0.1:18787.

## Configuration future des plugins

Après fusion et adaptation du fournisseur, ajouter les champs facultatifs
au bloc existant dans providers.yaml (exemple fictif uniquement) :

```yaml
interaction_url: https://example.test/account
interaction_browser_hosts:
  - static.example.test
```

L'URL doit appartenir à un domaine déclaré par le fournisseur et désigner
une page officielle statique. Les hôtes supplémentaires sont les noms
exacts des dépendances HTTPS nécessaires et approuvées par l'exploitant ;
pas de wildcard ni d'exception privée. Le navigateur accède uniquement
à l'hôte de cette URL et aux hôtes ajoutés explicitement. Les changements
de configuration invalident une interaction précédemment ouverte.

Le fournisseur émet un signal SDK d'interaction ; la console propose
« Ouvrir le navigateur intégré » lorsque celui-ci est configuré. Un
administrateur peut effectuer son action, fermer sans valider ou demander
« Vérifier et reprendre ». Le clic sur ce dernier bouton ne prouve pas
le succès. L'ouverture externe reste disponible. Les refus d'accès restent
explicites si le site ne prend pas en charge cette architecture.

## Retour arrière

Dans ce lab seulement : `dc down` (sans `-v`).
Pour conserver le fonctionnement antérieur lors d'une future fusion,
omettre l'overlay et laisser `MANUAL_BROWSER_ENABLED=false`. L'image
standard n'inclut ni Chromium ni Playwright. Aucune migration SQLite
nouvelle propre au navigateur.

## Validation

- Tests automatiques : protocole, proxy, contrôleur, routes et cas trouvés à la
  relecture (`tests/test_manual_browser.py`, `tests/test_integration_review.py`).
- `lab/manual_browser_test.sh` (images du bridge et du navigateur) : bac à sable
  de Chromium, navigateur sans Internet ni DNS public, proxy fermé sans
  laissez-passer, adresses privées refusées, aucun port publié, aucune clé
  journalisée ; avec `E2E=1`, une page réelle à travers le proxy. La publication
  l'exécute avant d'envoyer l'image.

## Ce qui reste ouvert

- Valider un CAPTCHA dans ce navigateur ne débloque pas, en général, la source :
  ses cookies ne sont pas transmis au plugin. Cela n'aide que si le site lie la
  validation à l'adresse IP ou au compte, ou si le plugin implémente la reprise.
- Les réseaux `internal` de Docker laissent joindre l'hôte par l'adresse de la
  passerelle : un processus Chromium compromis pourrait atteindre un service de
  l'hôte à l'écoute sur `0.0.0.0`. Chromium lui-même ne le peut pas (proxy
  obligatoire, résolution DNS coupée).
- Le filtre du navigateur refuse les ressources de type média, pas un média
  chargé par script ; le proxy borne une session à 64 Mio.
- Si la fermeture de Chromium échoue, le contrôleur reste indisponible jusqu'au
  redémarrage du service `manual-browser`.
