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

Version **0.9.0** (candidate), SDK 1.3, branche
`claude/noyau-ddlarr-1798646607`, empilée sur la PR 3 (0.8.1,
`claude/recette-rendu-17985851919689`). `main` = `a62db2c`. Évolutions du noyau
et réutilisation de DDLArr : [ETUDE-DDLARR.md](ETUDE-DDLARR.md), D118 à D128,
revue et validation dans [AUDIT-0.9.0.md](AUDIT-0.9.0.md), guide des plugins
[PLUGINS-SDK13.md](PLUGINS-SDK13.md). **Rien n'est fusionné ni
déployé** : demander avant. Ordre de fusion : PR 3, puis la 0.9.0.

Dernière image publiée (0.9.0) : `:sha-8e66c25` (`sha256:9c857f1e…`),
`publish.yml` run 52820877494, sans `test` ni `latest`. Précédentes : 0.8.1
`:sha-565bd31` (`sha256:d47ed498…`), 0.8.0
`:sha-3448c6c` (`sha256:7607bdd6…`), 0.7.0 avec transport `:sha-92cdd04`
(`sha256:4669251c…`). Recette : [RECETTE-0.9.0.md](RECETTE-0.9.0.md).

Reste : essais du laboratoire utilisateur (AIOStreams, lecteur, AllDebrid,
RDT, Wikidata depuis le Bridge) ; signalement HLS à proposer à AIOStreams
([STREAM.md](STREAM.md), sur accord) ; PR rdt-client 1097/1100 à suivre ;
migration des plugins par leurs agents ; pistes étudiées seulement dans
[ROADMAP.md](ROADMAP.md).

Point de retour : 0.8.1 (`565bd31`), puis 0.8.0 (`3448c6c`).

## Branche isolée feature/interaction-delivery

Le lot [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md) complète
la remise unique. Rebaser après la livraison Claude, résoudre les migrations
et les conflits de qualification, obtenir les sources exactes des plugins et
valider en lab avant toute publication.

### Navigateur embarqué (historique)

Retiré en 0.5.0 ; ne pas le réintroduire pour la recette. Voir
[CHANGELOG.md](../CHANGELOG.md). La validation humaine reste explicite ;
aucun état navigateur ni jeton de vérification ne doit être transmis au SDK.
