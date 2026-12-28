# Audit de 00f212e : rapport avant/après

Corrections sur la branche `fix/audit-ca8ce07` (PR 1), 2026-12-28. **Rien n'est
fusionné ni publié** : `ghcr.io/cerede2000/ddl-bridge-fr:test` contient toujours
`ca8ce07`.

## Résultats

| | Avant (00f212e) | Après |
|---|---|---|
| Tests | 245 passent | 349 passent |
| Couverture | 87 % | 88 % |
| `ruff`, `mypy` | propres | propres |
| Les quatre anomalies | reproduites (20 tests en échec) | corrigées |
| Banc avec MediaFlow | MediaFlow jamais essayé | lu à travers un MediaFlow réel |
| Retour à l'ancienne image | non essayé | essayé, sur base migrée |

## Matrice des anomalies

| Anomalie | Avant | Après | Preuve (`tests/test_audit_00f212e.py`) | Correction |
|---|---|---|---|---|
| P1-01 cache de résolution | destination privée retirée, redémarrage : 302 et flux proposé | 404, aucun flux | `test_revoked_private_destination_after_restart`, `test_changed_headers_are_checked_again`, `test_resolution_settings_change_is_checked_again`, `test_cached_destination_is_checked_again` | a86c146 |
| P1-02 profil supprimé | repli sur `default`, liens remis à RDT | remise en échec `profil_supprime`, aucun envoi ; NZB et `/play` en 404 | `test_removed_profile_never_delivers`, `test_removed_stremio_profile_closes_its_play_links` | a86c146, 13146ff |
| P1-03 identité du média | `AutreFilm.2020…` accepté pour `Film.2020…` | refusé `edition_divergente_titre` | `test_another_work_is_refused`, `test_link_to_another_film_is_not_delivered`, `test_legitimate_variations_are_accepted` | a86c146 |
| P1-04 substitution | ancienne release livrant le nouveau fichier | `fichier_substitue`, nouvel identifiant à la recherche suivante | `test_substituted_file_is_refused`, `test_substituted_file_never_reaches_rdt` | a86c146 |

### Ce qui a changé

- **P1-01.** Un verdict en cache est lié au lien, à ses en-têtes, à l'empreinte
  du fournisseur (configuration, politique réseau, contenu des fichiers
  secrets) et aux réglages de résolution (hébergeurs, FlareSolverr, MediaFlow).
  Sa destination est recontrôlée à chaque lecture du cache.
- **P1-02.** Plus aucun repli de profil, ni à la remise, ni au NZB, ni à
  `/play`, ni dans les diagnostics.
- **P1-03.** Le titre du fichier est comparé aux titres de la release, à ses
  `aliases`, aux titres connus par IMDb ou TMDB, avec l'année, la saison,
  l'épisode, les identifiants écrits dans le nom et les caractéristiques
  techniques. Un nom opaque n'affirme rien.
- **P1-04.** La taille vue la première fois fait foi (annonce de la source,
  lien au même emplacement, somme d'un conditionnement, sonde). L'URL n'entre
  pas dans l'identité : un lien renouvelé ou un miroir identique passent. Règles
  détaillées : [PROVIDERS.md](PROVIDERS.md).

## Relectures indépendantes

Les corrections ont été relues deux fois par un second examinateur chargé de
chercher des défauts. Il en a trouvé dans les corrections elles-mêmes.

| Passe | Trouvé | Tests avant correction | Correction |
|---|---|---|---|
| Première | releases saines retirées (packs, découpages, miroirs) ; autres œuvres encore acceptées ; noms légitimes refusés ; lien `/play` valable après révocation du jeton ; NZB ou envoi RDT pour une release retirée entre-temps ; double envoi après un délai dépassé ; URL illisible qui fait échouer la recherche ; lien à plusieurs lignes transmis à RDT ; migration en double | 32 en échec | bb5cafd |
| Seconde | noms usuels refusés (`Episode.02`, `CD1`, `[Team]…`) ; saison hors plage acceptée ; liens retirés encore servis ; renvoi après un arrêt pendant l'envoi ; miroir disparu pris pour une substitution ; un lien illisible d'un fournisseur distant arrêtait la source | 19 en échec | 49a5477, 6758046 |

La seconde passe n'a pas été suivie d'une troisième : ses corrections sont
couvertes par leurs tests et le banc, pas par une relecture.

Autres commits : 9cf22e7 (MediaFlow dans le banc), 48a93ab (révision portée par
l'image), a840e2d (documentation). 8905c4f contient les premiers tests rouges.

## Non-régression

Les 245 tests d'avant passent toujours, avec les nouveaux. Ils couvrent le
moteur unique, les deux sorties, la pagination, les catégories, le flux des
nouveautés, les NZB de liaison, `x-ddl-source` et `x-ddl-post`, la remise en
`addfile`, l'attente de la tâche RDT, les erreurs 401 à 5xx, l'expiration et la
reprise après redémarrage.

## Intégrations réellement exécutées

En conteneurs jetables, avec des médias synthétiques (voir [LAB.md](LAB.md)) :

| Application | Version | Exécuté |
|---|---|---|
| RDT Client | 2.0.147 | deux tâches DDL créées et alimentées, une remise chacune |
| Prowlarr, Sonarr, Radarr | 3.2.1, 4.0.20, 7.1.2 | indexeur synchronisé, grabs en `addfile` |
| AIOStreams | 2.39.3 | HEAD 200 puis GET Range 206 |
| MediaFlow Proxy | image épinglée dans `lab/compose.yaml` | média à en-tête secret lu à travers lui, par le bridge et par AIOStreams |

Le banc échoue si MediaFlow est arrêté (essayé). Aucun secret du banc n'apparaît
dans les journaux du bridge. Les fournisseurs et les débrideurs restent des
doubles : **aucun essai réel** avec vos services.

## Image

`scripts/image.sh` construit l'image depuis le dernier commit (et non depuis le
répertoire de travail), l'étiquette `ddl-bridge-fr:sha-xxxxxxx`, vérifie les
labels OCI `revision` et `source`, l'utilisateur 10001, puis joue
`scripts/smoke.sh` (démarrage, healthcheck, licences présentes). `publish.yml`
publierait la même révision sous `sha-xxxxxxx` et `test` ; il n'est pas
déclenché.

## Impacts de la mise à jour

- La migration `0004` s'applique au premier démarrage. Elle garde les releases,
  les remises, les clés et les jetons, et vide les résolutions en cache.
- Les liens `/play` déjà émis répondent 404 (format changé) : relancer la
  recherche dans le lecteur.
- Une release dont le fichier change prend un nouvel identifiant ; Sonarr ou
  Radarr peuvent alors la proposer de nouveau.
- Changer `STREMIO_TOKEN` révoque désormais l'ancienne valeur.
- Des releases auparavant acceptées peuvent être refusées : fichier portant un
  autre titre que la page, sans `imdb_id` ni `aliases`.

Depuis `sha-ca8ce07`, la migration `0003` s'applique aussi (index reconstruit) :
voir [INSTALLATION.md](INSTALLATION.md).

## Retour arrière

```bash
# dans .env
DDL_BRIDGE_IMAGE=ghcr.io/cerede2000/ddl-bridge-fr:sha-ca8ce07
docker compose pull && docker compose up -d
```

Essayé avec une image reconstruite depuis `ca8ce07` sur une base migrée :
démarrage sans erreur, mêmes clés, recherches et NZB servis ; puis remise à jour
sans erreur. L'ancienne image ignore les retraits de releases et retrouve tous
les défauts corrigés depuis. Pour revenir à l'état exact d'avant, restaurer
l'archive de `/data` ([EXPLOITATION.md](EXPLOITATION.md)).

## Limites restantes

- Un fichier sans aucun indice (`AutreFilm.mkv`) reste accepté : le fournisseur
  en répond seul.
- Un remplacement de même taille (à 5 % près) sous le même nom n'est pas vu.
- Un lien direct remplacé avant sa première vérification, sans que la source
  change la taille annoncée, n'est pas vu.
- Deux miroirs au même emplacement (même hébergeur, sans `package` ni nom) ne
  sont plus comparés par taille.
- Un titre très différent (romanisation, titre alternatif) sans alias connu est
  refusé.
- La révocation d'un jeton ferme les liens `/play`, pas une URL directe déjà
  remise à un lecteur.
- RDT n'offre pas d'envoi conditionnel : la tâche peut changer entre la dernière
  lecture et l'envoi. Après un envoi sans réponse, le bridge attend puis renvoie
  si la tâche attend encore.
- Non vérifié : vrai débrideur, RDT réellement déployé, fournisseurs réels, pack
  de saison sur le banc, lecteur Stremio, migration concurrente d'une grosse
  base existante.
