# Stabilisation après l'audit de la version 0.2.1

Audit indépendant de `90d7a2c39ffd0bd4ec15b166bc04063c5315ae36`. Correctifs :
version 0.2.2. Rien n'a été essayé sur le serveur réel.

## P1 — Un fournisseur bloqué vidait les résultats

- **Cause** : la vérification d'une version n'avait que le délai global, et seul
  le temps passé dans `details`/`get_links` était attribué à la source. Bloquée
  dans `resolve` ou la sonde HTTP, classée devant, elle consommait tout à chaque
  demande.
- **Correctif** : `Resolver.turn()`. Quand d'autres sources attendent, une
  source a au plus la moitié (deux sources) ou le tiers du délai pour ses
  versions sans résultat, quelle que soit l'étape. Au-delà : écartée de la
  demande, comptée, en pause 30 s après trois dépassements ; ses verdicts en
  cache restent servis. La remise RDT et `/play` ne sont pas concernés.
- **Tests** : `test_provider_isolation.py` (les quatre étapes, Newznab et
  Stremio, demandes répétées et simultanées, film puis série et l'inverse,
  rétablissement).
- **Limites** : un fournisseur plus lent que sa part est écarté d'une première
  recherche quand d'autres attendent. Un plugin qui bloque la boucle asyncio (code synchrone) n'est pas
  interruptible. La recherche elle-même attend toujours la source la plus lente,
  jusqu'à son `timeout_seconds`.

## P2 — Objets partagés par les caches

- **Cause** : la réponse gardée en mémoire et celle partagée entre demandes
  simultanées contenaient les mêmes objets `Stored` que la première demande ; un
  diagnostic y marquait `superseded`.
- **Correctif** : copie à l'entrée et à la sortie (`engine._detached`) ; la
  release, jamais modifiée en place, reste commune.
- **Tests** : `test_cache_isolation.py`.

## P2 — Scripts Compose

- **Cause** : toute ligne `image:` contenant `ddl-bridge` était remplacée.
- **Correctif** : `compose_image.py` réécrit la seule valeur du service visé ;
  `docker compose config` est comparé avant tout arrêt ; retour automatique si
  le service n'est pas sain.
- **Tests** : `test_compose_image.py`, `lab/compose_test.sh` (interruption et
  terminal fermé compris).
- **Limite** : image déclarée par ancre, alias ou fusion `<<:` : refus, à écrire
  directement dans le service.

## P2 — Pagination Newznab

- **Cause des deux échecs** : les tests comptaient des pages pleines alors que le
  délai de 20 s, atteint sur une machine lente sous couverture, les coupait.
- **Défaut réel trouvé** : coupée dès la première vérification, une page ne
  notait aucune suite ; « `offset=limit` » sautait alors des versions jamais
  rendues.
- **Correctif** : suite provisoire notée sans progression ; délai mis hors jeu
  dans les deux tests (assertions inchangées), coupures choisies dans
  `test_pagination_stable.py`.
- **Limite conservée** : le total n'est jamais gonflé. Un client qui avance de
  `limit` sans lire `X-DDL-Next-Offset` peut s'arrêter avant la fin après des
  pages courtes ; relancer la recherche reprend les vérifications déjà faites.

## Relecture interne avant publication

Dix constats, tous corrigés, avec leurs essais :

1. Miroir bloqué : la version saine déjà vérifiée était perdue.
2. Part comptée par version et non par source.
3. `update.sh` interrompu : la nouvelle image restait dans le fichier.
4. Source lente mais saine coupée à chaque demande.
5. Total annoncé exact sur les pages suivant un dépassement.
6. Remise refusée pendant une pause.
7. Échec de liens confondu avec « aucun résultat ».
8. Scripts sans `compose_image.py` : réécriture vide.
9. Configuration non déployée appliquée sans le dire (avertissement ; les
   `--env-file` du conteneur sont repris).
10. Retrait d'une release invisible des demandes simultanées.

Une seconde lecture de ces correctifs a trouvé un onzième défaut : la part,
calculée sur le délai total, pouvait dépasser le temps restant et masquer la
source saine placée derrière deux sources bloquées. Corrigé et testé.

## Validation (commit `f79b626`, code identique à la livraison)

- Suite complète avec couverture, trois fois : 674 réussis, 0 échec, 1 ignoré
  (droits en lecture seule, exécution en root) ; couverture 90 %.
- Nouveaux essais rejoués sur le code de la 0.2.1 : 36 échecs, 15 réussites
  (une partie échoue parce que la fonction n'existait pas).
- `uv lock --check`, Ruff, Mypy, ShellCheck, validation Compose.
- Image : versions `h2`/`httpx`/`httpcore`, démarrage et santé, `caps`,
  recherche et flux synthétiques, plugin externe, rechargement à chaud,
  recréation du conteneur (clés, GUID et NZB conservés).
- `lab/rollback_test.sh` depuis `90d7a2c` (0.2.1), `98e14d6` et `270489f` ;
  `lab/compose_test.sh` ; `lab/run_lab.sh` (Prowlarr, Sonarr, Radarr, RDT
  Client, AIOStreams, MediaFlow, médias synthétiques).

Non essayé : le serveur réel, les vrais fournisseurs et débrideur, Dockman,
Cockpit, une machine arm64.
