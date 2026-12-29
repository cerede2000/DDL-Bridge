# Journal des versions

## 0.2.2 — 2026-12-29

### Corrigé
- **Fournisseur bloqué** : quand d'autres sources attendent, une source n'a
  qu'une part du délai de vérification pour les versions qui ne donnent rien,
  à toutes les étapes. Un miroir bloqué ne fait plus perdre la version saine
  déjà vérifiée. Après trois dépassements, pause de 30 s ; ses verdicts connus
  restent servis.
- **Échec de liens** : il n'est plus compté comme une absence de résultat
  (`source_en_echec`, total annoncé non exact, réponse Stremio non mise en
  cache). Une remise tente la source même en pause pour échecs.
- **Cache** : une version jugée inutilisable par un diagnostic ne reste plus
  masquée dans les réponses gardées ; chaque demande a ses propres objets.
- **Scripts de mise à jour** : seule l'image du service visé change dans le
  fichier Compose ; la configuration obtenue est vérifiée avant tout arrêt ; un
  service qui n'est pas sain, ou une mise à jour interrompue, revient à l'image
  d'avant ; un terminal fermé n'arrête rien.
- **Pagination Newznab** : une page coupée dès la première vérification ne fait
  plus sauter de résultats à un client qui avance de `limit`.

### À savoir
- Avec plusieurs fournisseurs, un fournisseur plus lent que sa part est écarté
  d'une première recherche ; il obtient presque tout le délai une fois les
  autres connus.
- `update.sh` et `rollback.sh` ont besoin de `compose_image.py` à côté d'eux et
  refusent une image partagée par ancre YAML ou déclarée par fusion (`<<:`).
- Aucune migration de base ni de configuration.

## 0.2.1 — 2026-12-29

Correctifs de l'audit de la 0.2.0 : [AUDIT-POST-0.2.0.md](docs/AUDIT-POST-0.2.0.md).

## 0.2.0 — 2026-12-29

Cache par fournisseur, coupe-circuit et métriques ; profils détaillés et
classement ; console d'administration.

## 0.1.0

Première version : moteur unique, sorties Newznab et Stremio, remise RDT Client.
