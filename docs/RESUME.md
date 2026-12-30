# Reprise

## Restaurer le dépôt

Le dépôt de travail est local à la machine de la session. Après chaque lot, un
bundle Git complet est déposé dans le dossier partagé du projet :

```bash
git clone /mnt/project-files/ddl-bridge-fr/ddl-bridge-fr.bundle ddl-bridge-fr
cd ddl-bridge-fr && git checkout main
# puis : uv sync && uv run pytest -q
```

Créer le bundle : `scripts/bundle.sh`.

## Prochain geste

Mission « noyau, capacités RDT, Stream et cache 4K » (2026-12-30), version
**0.7.0**, SDK 1.2, branche `claude/recette-rendu-17985851919689` (PR 3).
`main` = `a62db2c`. **Rien n'est fusionné, publié ni déployé** : demander avant.

Faits : AUD-01 à AUD-11 corrigés, découverte RDT (`docs/CAPACITES_RDT.md`),
Stream et cache (`docs/STREAM.md`), recettes `lab/recette_test.sh` et
`lab/stream_test.sh`, outil Mac `contrib/mac/`. Résultats et limites :
[PROGRESS.md](PROGRESS.md) et [AUDIT-a15601d.md](AUDIT-a15601d.md).

Reste, sur son installation seulement : essai avec le vrai RDT Client et les
vrais débrideurs, clé AllDebrid du Stream, AIOStreams, VLC, mesures 4K ; recette
de l'outil Mac sur le Mac.

Point de retour : 0.5.0 (`a62db2c`, `:sha-a62db2c`), et 0.3.0 (`c3677b4`).
Plugins non modifiés, rien n'est déployé par la session.

## Branche isolée feature/interaction-delivery

Le lot [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md) complète
la remise unique. Rebaser après la livraison Claude, résoudre les migrations
et les conflits de qualification, obtenir les sources exactes des plugins et
valider en lab avant toute publication.

### Navigateur embarqué (historique)

Retiré en 0.5.0 ; ne pas le réintroduire pour la recette. Voir
[CHANGELOG.md](../CHANGELOG.md). La validation humaine reste explicite ;
aucun état navigateur ni jeton de vérification ne doit être transmis au SDK.
