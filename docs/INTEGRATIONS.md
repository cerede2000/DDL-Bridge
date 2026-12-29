# Raccorder les applications

Ces réglages ont été appliqués et vérifiés sur le banc (voir [LAB.md](LAB.md))
avec Prowlarr 3.2.1, Sonarr 4.0.20, Radarr 7.1.2, rdt-client 2.0.147 et
AIOStreams 2.39.3.

## RDT Client

1. Version **2.0.147 ou plus** (les « Direct downloads » n'existent pas avant).
   La branche `integration` du fork `cerede2000/rdt-client` ne les contient pas.
2. Débrideur **AllDebrid** ou **Real-Debrid** : ce sont les seuls qui acceptent
   l'ajout de liens.
3. Réglages → General → Categories : `sonarr,radarr`. **Sans cela, le test du
   client dans Sonarr et Radarr échoue** (« Category does not exist »).

Dans `.env` du bridge :

```ini
RDT_LINK_DELIVERY_ENABLED=true
RDT_BASE_URL=http://rdtclient:6500
RDT_USERNAME=…
RDT_PASSWORD=…            # ou RDT_PASSWORD_FILE
RDT_DEBRID_PROVIDER=alldebrid
```

## Prowlarr

Indexers → Add → **Generic Newznab** :

| Champ | Valeur |
|---|---|
| URL | `http://ddl-bridge:8787` |
| API Path | `/api` |
| API Key | clé Newznab (`ddl-bridge keys`) |

Puis Settings → Apps → ajouter Sonarr et Radarr en « Full Sync ». N'ajoutez pas
le bridge à la main dans Sonarr ou Radarr.

## Sonarr et Radarr

Settings → Download Clients → **SABnzbd** :

| Champ | Valeur |
|---|---|
| Host / Port | `rdtclient` / `6500` |
| Username / Password | ceux de RDT (laisser API Key vide) |
| Category | `sonarr` ou `radarr` |

Un profil de qualité réglé sur la langue « Original » refuse les releases
`MULTi.VFF` d'un film anglophone (« English is wanted, but found French »).
Choisir « Any » ou « French » selon vos préférences.

Ensuite : Sonarr ou Radarr envoie le NZB de liaison à RDT, la tâche passe à
« Waiting for links », le bridge y ajoute les liens. Le suivi, le
téléchargement et l'import restent ceux de RDT.

## AIOStreams

Addons → **Custom** → Manifest URL : l'URL complète affichée par
`ddl-bridge keys`, qui se termine par `/manifest.json`. L'adresse doit être
joignable par AIOStreams, et `PUBLIC_URL` / les liens de lecture par le lecteur.

## Stremio

Ajouter la même URL de manifeste. L'addon ne fournit que des flux
(`stream`) pour les identifiants IMDb.

## MediaFlow (facultatif)

Nécessaire seulement pour un flux qui exige des en-têtes secrets (serveur de
fichiers protégé). Sans MediaFlow, ces flux ne sont pas proposés.

```ini
MEDIAFLOW_URL=https://mediaflow.exemple.fr
MEDIAFLOW_API_PASSWORD=…
```

## FlareSolverr (facultatif, désactivé) — SDK 1.1

Le noyau offre désormais aux plugins le même renderer central que pour les
liens. `FLARESOLVERR_ENABLED=true`, une liste `FLARESOLVERR_ALLOWED_HOSTS`
non vide et `allow_render: true` sont nécessaires mais ne suffisent pas.
Le renderer est GET public uniquement : pas de POST, de login, de cookies,
de session privée, de CAPTCHA, de 403/429 ni d'URL signée. Le GET direct doit
être un HTML 200 anonyme et complet ; le plugin vérifie son marqueur métier.

**Sécurité fail-closed** : `FLARESOLVERR_EGRESS_VERIFIED=false` par défaut.
Un conteneur externe joignable et un HTML 200 ne prouvent pas le confinement
réseau. `true` est une attestation explicite de l'administrateur, pas une
preuve générée par le Bridge. Ne l'activer que si des tests indépendants ont
confirmé que toutes les requêtes Chromium (navigation, redirections, DNS,
WebSocket, sous-ressources) passent par un contrôle de sortie qui applique la
même liste globale sans exceptions d'IP privées, ports 80/443 uniquement,
résolution et connexion à l'IP vérifiée, ni accès direct à la boucle locale,
au LAN, aux métadonnées cloud, aux autres conteneurs ou au réseau d'administration.
Le profil compose `browser` fournit un proxy à ACL statique sur un réseau
interne, mais cette topologie seule ne prouve pas l'absence de contournement
(par exemple accès aux pairs du réseau interne ou proxy ignoré). Pour un
service externe, on ne peut pas introspecter son DNS, contrôler chacune de ses
requêtes ou s'assurer qu'il ne tente pas une vérification automatique. Si ces
conditions, y compris l'absence d'automatisation d'une vérification humaine,
ne peuvent être garanties, laisser le flag à `false` ; utiliser HTTP direct.

L'ACL globale doit être **entièrement contenue** dans les domaines déclarés
par l'instance (manifeste + instance + domaines dérivés), sans héritage d'une
autre source. Si plusieurs instances ont des ACL différentes et la liste
commune est trop large, le renderer refuse `unsafe_egress`. Les exceptions
`private_hosts` HTTP ne sont jamais accordées au navigateur. Les destinations
initiales/finales sont validées par le moteur, DNS public compris. Le contrôle
final n'arrête pas rétroactivement une redirection : la protection au proxy et
au réseau du navigateur doit être effective. Pas de nouveau navigateur pour
un plugin. Aucun résultat de challenge, cookie de clearance ou jeton n'est
fourni au SDK. FlareSolverr peut être capable de résoudre des protections :
ce contrat ne constitue pas un mode "no solve" vérifié de ce logiciel ; ne pas
activer l'attestation sur les sites pour lesquels ce risque demeure.

La concurrence globale est `FLARESOLVERR_MAX_CONCURRENCY`, le quota domaine
est partagé avec HTTP. L'attente et le rendu font partie du budget de recherche.
Une annulation localement interrompt l'attente, mais ne peut pas annuler un
Chromium distant : le créneau du renderer reste pris jusqu'à la fin bornée de
la requête API, et aucun résultat tardif n'est réinjecté. Le service distant
respecte son propre `maxTimeout` ; ce n'est pas une garantie d'arrêt réseau.

Recette **lecture seule** dans le conteneur actif, une fois la révision 1.1
installée (aucune création de tâche, aucun login, aucun RDT). Utiliser une page
HTTPS de test contrôlée, autorisée, sans paramètres, dont le JavaScript ajoute
un marqueur absent du HTML initial :

```bash
docker exec ddl-bridge ddl-bridge render-check \
  --provider INSTANCE_DE_TEST \
  --url https://DOMAINE_DE_TEST_AUTORISE/js-test \
  --marker BRIDGE_JS_READY
```

Le nom de conteneur et les valeurs majuscules sont à adapter. La commande
charge les définitions du registre, sans initialiser les plugins ni ouvrir la
base du Bridge. Elle affiche version, révision, SDK, autorisation, statuts,
taille, délai et `marker_added`; jamais le HTML, l'URL finale ni des secrets.
Code retour 0 seulement si le marqueur est ajouté par le rendu. Sinon, échec
explicite ; ne pas contourner les refus par un appel direct à FlareSolverr.

## Notification (facultative)

`NOTIFY_WEBHOOK_URL` reçoit un message unique, sans lien, quand une tâche attend
une intervention manuelle.
