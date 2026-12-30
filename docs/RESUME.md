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

Version **0.8.1** (candidate), SDK 1.2, branche
`claude/recette-rendu-17985851919689` (PR 3). `main` = `a62db2c`. Revue
corrective de la 0.8.0 faite ([AUDIT-0.8.1.md](AUDIT-0.8.1.md), D106 à D117).
**Rien n'est fusionné ni déployé** : demander avant.

Dernière image publiée (0.8.1) : `:sha-565bd31` (`sha256:d47ed498…`),
`publish.yml` run 52780833743, sans `test` ni `latest`. Précédentes : 0.8.0
`:sha-3448c6c` (`sha256:7607bdd6…`), 0.7.0 avec transport `:sha-92cdd04`
(`sha256:4669251c…`). Procédure : [RECETTE-0.8.1.md](RECETTE-0.8.1.md).

Reste : essais du laboratoire utilisateur (AIOStreams,
lecteur, AllDebrid, RDT) ; signalement HLS à proposer à AIOStreams
([STREAM.md](STREAM.md), sur accord) ; PR rdt-client 1097/1100 à suivre ;
migration des plugins par leurs agents.

Point de retour : 0.8.0 (`3448c6c`), puis 0.5.0 (`a62db2c`, `:sha-a62db2c`).

## Branche isolée feature/interaction-delivery

Le lot [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md) complète
la remise unique. Rebaser après la livraison Claude, résoudre les migrations
et les conflits de qualification, obtenir les sources exactes des plugins et
valider en lab avant toute publication.

### Navigateur embarqué (historique)

Retiré en 0.5.0 ; ne pas le réintroduire pour la recette. Voir
[CHANGELOG.md](../CHANGELOG.md). La validation humaine reste explicite ;
aucun état navigateur ni jeton de vérification ne doit être transmis au SDK.
