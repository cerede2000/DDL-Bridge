# Stabilisation après l'audit de la version 0.2.2

Audit indépendant de `c31dc1956f1ea0486c3f41f1ff94e98e16ce06f0`. Correctifs :
version 0.2.3. Sources synthétiques uniquement ; rien n'a été essayé sur le
serveur réel ni avec des comptes personnels.

## Lot 1 — le délai dépendait du nombre de fournisseurs

- **Constat** : A, B, C bloqués classés devant, D sain répondant en 500 ms,
  délai de 3 s : aucun résultat.
- **Cause** : la 0.2.2 découpait le délai en parts, au plus trois (`MAX_SHARES`),
  et vérifiait l'une après l'autre. Au-delà de trois sources bloquées, il ne
  restait rien ; augmenter le nombre de parts ne fait que déplacer le seuil.
- **Correctif** : `resolve/schedule.py`, une file par fournisseur, en parallèle,
  sous un délai commun. Approches comparées et garanties : D48.
- **Tests** : `test_scheduling.py` (matrice 1/0/1 à 10/5/5 à chacune des trois
  étapes, ordre stable, mise en commun des appels, pause, rétablissement,
  annulation, aucune tâche restante).

## Lot 2 — des pages perdues pour les clients

- **Constat** : 60 publications, pages de 20, interrompues après 8 : un client à
  pas fixe n'en voyait que 48.
- **Amont** : Prowlarr ne pagine pas lui-même ; Sonarr et Radarr s'arrêtent à la
  première page plus courte que la taille annoncée, ne lisent ni `total` ni
  `offset` ni les en-têtes `X-DDL-*` (`upstream.md`).
- **Correctif** : page annoncée de 50, reprise par identifiants, recherche
  relancée qui remplace la suite (D49, D50).
- **Choix de l'utilisateur** : une page coupée reste courte et ne contient que
  des versions vérifiées (carte de décision du 2026-12-29).
- **Tests** : `test_pagination_clients.py`, trois clients (pas fixe, imitation de
  Prowlarr et des Arr, client lisant les en-têtes).

## Revue contradictoire

Un second modèle a relu les deux lots en cherchant à les casser. Dix défauts
reproduits, tous corrigés, un test chacun (`test_scheduling_review.py`).

| # | Gravité | Défaut | Correctif |
|---|---|---|---|
| 1 | Haute | 8 sources bloquées ou plus prenaient toutes les places | une place propre par source ; tours au-delà de 16 |
| 2 | Haute | Reprogrammer une échéance déjà atteinte : erreur 500 | échéance expirée ignorée |
| 3 | Haute | Attendre le quota d'un domaine mettait la source en pause | attente comptée même interrompue ou partagée |
| 4 | Moyenne | Le plafond revenait à la source la plus rapide | plafond par fournisseur |
| 5 | Moyenne | La réponse Stremio grossissait à chaque appel | 30 groupes au plus |
| 6 | Moyenne | Un miroir revenu était ignoré si son pair était mort | filtre par « tous morts » |
| 7 | Moyenne | L'annulation d'une tâche d'un plugin arrêtait la file | traitée comme un échec de la source |
| 8 | Basse | Un plugin lent à s'interrompre retenait la réponse | attente bornée à 0,25 s |
| 9 | Basse | Un refus passager notait la version morte | réexaminée à la page suivante |
| 10 | Basse | Coût quadratique de l'ordonnanceur | fusion mémorisée par groupe |

Une seconde relecture, ciblée sur ces correctifs, a trouvé six autres points,
corrigés avec leurs tests.

| # | Gravité | Défaut | Correctif |
|---|---|---|---|
| 1 | Haute | Stremio : 30 versions mortes en tête masquaient toutes les bonnes | seules les utilisables comptent |
| 2 | Moyenne à haute | Une source morte lançant 3 requêtes parallèles n'était jamais mise en pause | attendre derrière soi n'est pas attendre le quota |
| 3 | Moyenne | Un refus passager restait en cache jusqu'à 10 min ; un 502 notait la version morte | 60 s ; 502 et 504 passagers |
| 4 | Moyenne à basse | Des refus passagers en tête arrêtaient la pagination | ils comptent comme une progression |
| 5 | Basse | Total annoncé exact avec des versions mises de côté | dit inexact |
| 6 | Basse | La remise attendait un plugin lent à s'interrompre | attente bornée |

Reste du point 3 : une page demandée dans les 60 s relit le refus sans rappeler
la source, pour ne pas la solliciter de nouveau. La version manque donc à cette
pagination et revient à une recherche ultérieure.

## Vrai Prowlarr, Sonarr et Radarr

Banc jetable `lab/pagination/` : Prowlarr 3.2.1.5871, Sonarr 4.0.20.3014,
Radarr 7.1.2.11103, publications inventées. Nombre de publications obtenues sur
le nombre attendu.

Image finale (`6b683b6`), comparée à la 0.2.2 (`c31dc19`).

| Scénario | Recherche | Attendu | 0.2.2 | 0.2.3 | Durée 0.2.3 |
|---|---|---|---|---|---|
| sources saines | film (Radarr) | 140 | 93 | 140 | 24,1 s |
| sources saines | saison (Sonarr) | 120 | 81 | 120 | 14,6 s |
| sources saines | épisode (Sonarr) | 12 | 12 | 12 | 1,4 s |
| sources saines | interface Prowlarr, deux pages | 140 | 100 + 28 | 100 + 40 | |
| sources bloquées | film | 60 | 6 | 60 | 32,8 s |
| sources bloquées | saison | 60 | 10 | 60 | 10,3 s |
| sources bloquées | épisode | 6 | 6 | 6 | 1,0 s |
| sources bloquées | interface Prowlarr | 60 | 17 + 43 | 60 + 0 | |
| publications mortes | film | 112 | 112 | 112 | 11,4 s |
| publications mortes | saison | 90 | 90 | 90 | 8,5 s |
| publications mortes | épisode | 9 | 9 | 9 | 0,8 s |
| publications mortes | interface Prowlarr | 112 | 100 + 12 | 100 + 12 | |

Le total annoncé compte les versions non vérifiées : il reste un majorant
(`X-DDL-Total-Exact: false`). Avec des sources bloquées, il dépasse le nombre
rendu, et l'interface de Prowlarr peut proposer une page qui revient vide.

## Mesures

### Isolation (moteur, sources simulées, délai de 1,5 s)

| Fournisseurs (bloqués / sains) | Attendu | 0.2.2 | 0.2.3 |
|---|---|---|---|
| 1/1 à 40/1 | 2 | 2 | 2 |
| 5/5 | 10 | 0 | 10 |
| 3/1, délai 3 s, latence 0,5 s | 2 | 0 | 2 |

Aucune tâche ne reste après la réponse.

### Pagination (moteur, 60 publications)

| Client | 1re recherche 0.2.2 | 0.2.3 | Recherche suivante 0.2.3 |
|---|---|---|---|
| standard, sans coupure | 60 | 60 | 60 |
| standard, délai coupé | 48 | 48 | 60 (0.2.2 : 48) |
| Sonarr/Radarr, délai coupé | 8 | 8 | 60 |
| client qui lit les en-têtes, délai coupé | 60 | 60 | 60 |

Aucun doublon dans aucun cas.

### Charge (sources simulées, budget de 10 s)

Résultats à froid / à la recherche répétée / minimum sur 10 recherches
simultanées.

| Scénario | 0.2.2 | 0.2.3 |
|---|---|---|
| 1 source saine, 60 versions, 50 ms | 24 / 48 / 3 | 32 / 60 / 28 |
| 3 sources saines, 20 versions, 50 ms | 42 / 60 / 11 | 60 / 60 / 60 |
| 4 sources bloquées devant 1 saine | 0 / 0 / 0 | 10 / 10 / 10 |
| latences de 50 ms à 1,5 s | 8 / 16 / 5 | 34 / 38 / 34 |

Appels simultanés au plus : 20 en 0.2.2, 14 en 0.2.3.

## Limites restantes

- Quand le délai coupe la première page, Sonarr et Radarr n'en demandent pas
  d'autre ; la recherche suivante repart des verdicts acquis.
- Un refus passager n'est réexaminé qu'après 60 s.
- L'isolation est entre fournisseurs : deux versions bloquées d'un même
  fournisseur occupent ses deux places.
- Au-delà de 16 fournisseurs ayant du travail, les places tournent et une source
  muette n'est pas mise en pause.
- Des sources qui partagent un domaine partagent son quota réseau.
- Le plafond par fournisseur peut coûter plus de vérifications quand presque
  tout est mort chez plusieurs sources.
- La recherche elle-même attend toujours la source la plus lente, jusqu'à son
  `timeout_seconds`.
- Un plugin qui bloque la boucle asyncio n'est pas interruptible.

## Validation

Exécuté sur `6b683b6` :

- suite complète avec couverture, trois fois : 801 réussis, 1 sauté à chaque
  passage ; 90,82 %, 90,87 % et 90,87 % (0.2.2 : 675 tests, 90,08 %) ;
- Ruff, format, Mypy, `uv lock --check`, `docker compose config`, ShellCheck ;
- image : essai de démarrage, plugin externe, rechargement, recréation ;
- `lab/rollback_test.sh` depuis `c31dc19` et `270489f`, `lab/compose_test.sh` ;
- chaîne Prowlarr, Sonarr, Radarr, RDT Client, AIOStreams et MediaFlow du lab ;
- les trois scénarios `lab/pagination/`.

Non exécuté : vrai débrideur, fournisseurs réels, serveur de l'utilisateur.
