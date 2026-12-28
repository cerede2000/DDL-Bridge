# Audit de ca8ce07 : rapport avant/après

Corrections sur la branche `fix/audit-ca8ce07`, 2026-12-28. **Aucune image n'a
été publiée** : l'image `ghcr.io/cerede2000/ddl-bridge-fr:test` contient encore
le code audité et ses défauts.

## Résultats

| | Avant (ca8ce07) | Après |
|---|---|---|
| Tests | 155 passent | 245 passent |
| Couverture | 85,43 % (audit) | 87 % |
| `ruff`, `mypy` | propres | propres |
| Banc Prowlarr, Sonarr, Radarr, RDT, AIOStreams | pouvait réussir malgré un échec | réussi, et en échec quand le média est coupé |
| Essai de l'image (`scripts/smoke.sh`) | n'essayait pas forcément les sources | réussi sur l'image construite |

Méthode : les tests de régression ont été écrits d'abord. Sur le code audité,
59 échouaient et 6 garde-fous passaient. Les corrections ont ensuite été relues
par un second examinateur, qui a trouvé 8 défauts dans ces corrections ; leurs
tests échouaient eux aussi avant correction (23 échecs, `tests/test_audit.py` et
`tests/test_lab.py`).

## Les défauts, un par un

### P0-01 : identité des éditions

- Avant : les liens étaient indexés par `release.ref` seul. Deux éditions 720p
  et 1080p d'une même page donnaient les liens de la dernière.
- Après : une édition est identifiée par type, titre, nom, année, saison,
  épisodes, résolution, source, codecs, HDR, langues et groupe
  (`sdk/identity.py`). Le fournisseur, le moteur, la résolution et la remise RDT
  utilisent la même identité.
- Refus : entrées ambiguës, entrée modifiée depuis la recherche, fichier dont le
  nom contredit l'édition.

### P0-02 : état de la tâche RDT

- Avant : `error` était lu puis ignoré ; une tâche en erreur sans
  téléchargement recevait des liens.
- Après : les liens ne partent que si la tâche attend des liens (statut exact
  « Waiting for links »), sans erreur, non terminée, sans téléchargement, de
  catégorie attendue et créée depuis une URL. La tâche est relue juste avant
  l'envoi. Une tâche remplacée après envoi n'est pas réalimentée. La
  réconciliation après délai dépassé est conservée.

### P1-01 : recherche TMDB

- Avant : `_number(value, "")` construisait une expression régulière invalide.
- Après : identifiants, saisons et épisodes ont chacun leur lecture ; une valeur
  invalide rend l'erreur Newznab 201.

### P1-02 : pagination

- Avant : 60 versions valides, 50 demandées : 40 rendues, total annoncé 40.
- Après : 50 rendues puis 10, total 60. Le budget de résolution reste borné
  (`QUALIFY_BUDGET_SECONDS`, 20 s) et la page suivante reprend là où la
  précédente s'est arrêtée.

### P1-03 : cache et profils

- Avant : un résultat 1080p restait servi après restriction du profil à 720p et
  redémarrage.
- Après : la clé de cache porte une empreinte du profil et des fournisseurs, et
  les filtres sont réappliqués à la lecture, au NZB, à la résolution et à
  `/play`. Le retrait d'un fournisseur est couvert.

### P1-04 : laboratoire

- Avant : des assertions fonctionnelles échouées pouvaient laisser un code de
  sortie nul.
- Après : deux tâches DDL identifiées et alimentées, catégories attendues, un
  seul envoi chacune, aucune erreur, puis `HEAD` 200 et `GET Range` 206 sur le
  média donné par AIOStreams. Toute assertion non tenue sort en échec.

### P2 : distribution

- `LICENSE` et `THIRD_PARTY_NOTICES.md` sont dans `/app/` de l'image.
- Licence du projet : aucune pour l'instant (tous droits réservés), selon votre
  choix.
- Les licences des dépendances distribuées sont listées dans
  `THIRD_PARTY_NOTICES.md`.
- Limites par intégration : [VALIDATION.md](VALIDATION.md).

## Défauts trouvés à la relecture des corrections

| Défaut | Correction |
|---|---|
| La pagination sautait des versions quand le budget coupait une page | reprise à la dernière version examinée |
| Même nom mais tailles différentes : traités en miroirs, les deux envoyés | miroirs seulement à 5 % près, identifiants concordants |
| Faux refus sur le nom de fichier (`HEVC`, `DDP5.1`, `4K`…) | vocabulaire normalisé |
| Différences non vues (VOSTFR, HDCAM, année, pack de saison) | détectées |
| Un lien expiré connu rappelait la source à chaque recherche | plus de nouvel appel |
| Une source en panne consommait tout le budget | pause de 30 s après 3 échecs |
| Une base existante pouvait encore livrer la mauvaise édition | migration `0003` |
| Le banc pouvait réussir à tort (étape mal tapée, mauvais fichier, second envoi refusé) | chacun fait échouer |

## Autre défaut trouvé en rejouant les vérifications

`scripts/smoke.sh`, lancé sans `DDL_BRIDGE_IMAGE`, ne construisait rien :
Compose prenait l'image portant l'étiquette publiée. Le travail `image` de la CI
pouvait donc essayer l'image publiée et non les sources. Le script construit
désormais les sources.

## À savoir avant de mettre à jour

La migration `0003` vide l'index des releases, le cache de recherche et les
résolutions. Les remises encore ouvertes passent en échec
(`mise_a_jour_relancer_le_grab`) et les releases changent d'identifiant :
relancer les recherches en cours. Voir [INSTALLATION.md](INSTALLATION.md).

## Non vérifié

Vrai débrideur, RDT réellement déployé, fournisseurs réels, pack de saison sur
le banc, lecteur Stremio. Tous les essais sont isolés et synthétiques ; aucun de
vos services n'a été touché.
