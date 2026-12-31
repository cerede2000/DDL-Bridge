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

Version **0.10.0** (candidate), SDK 2.0, branche
`claude/turnsolver-integration-8b4f68`, empilée sur la 0.9.0
(`claude/noyau-ddlarr-1798646607`). turnsolver remplace FlareSolverr
([TURNSOLVER.md](TURNSOLVER.md), D129 à D132). **Rien n'est fusionné ni
déployé** : demander avant.

Ensuite : la partie **plugins** (migration vers `context.solver`, contrat dans
[PROVIDERS.md](PROVIDERS.md)) ; côté dépôt turnsolver, une option de rendu forcé
sans laquelle le JavaScript des pages sans vérification n'est pas exécuté.

Image publiée : `:sha-015b2d0`
(`sha256:e4563e41f4eb2ff84047a94cbf4e110c5a634f6a4ecad56bc2534bd3fd54dc15`),
`publish.yml` run 52949431379, sans `test` ni `latest` ; recette :
[RECETTE-0.10.0.md](RECETTE-0.10.0.md).
Précédente (0.9.0) : `:sha-8e66c25` (`sha256:9c857f1e…`).
Point de retour : 0.9.0, puis 0.8.1 (`565bd31`).

Reste aussi de la 0.9.0 : essais du laboratoire utilisateur (AIOStreams,
lecteur, AllDebrid, RDT, Wikidata) ; signalement HLS à proposer à AIOStreams
([STREAM.md](STREAM.md), sur accord) ; PR rdt-client 1097/1100 à suivre ;
pistes étudiées seulement dans [ROADMAP.md](ROADMAP.md).

## Branche isolée feature/interaction-delivery

Le lot [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md) complète
la remise unique. Rebaser après la livraison Claude, résoudre les migrations
et les conflits de qualification, obtenir les sources exactes des plugins et
valider en lab avant toute publication.

### Navigateur embarqué (historique)

Retiré en 0.5.0 ; ne pas le réintroduire pour la recette. Voir
[CHANGELOG.md](../CHANGELOG.md). La validation humaine reste explicite ;
aucun état navigateur ni jeton de vérification ne doit être transmis au SDK.
