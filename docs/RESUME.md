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

Version **0.7.0**, SDK 1.2, branche `claude/recette-rendu-17985851919689`
(PR 3). `main` = `a62db2c`. Image de recette publiée le 2026-12-30 avec son
accord : `:sha-92cdd04` (`sha256:4669251c…`), sans `test` ni `latest`. **Rien
n'est fusionné ni déployé** : demander avant ; toute autre publication aussi.

Fait : AUD-01 à AUD-11, découverte RDT, Stream et cache, puis la préqualification
des débrideurs (`CONTRAT-PLUGINS-DEBRID.md`, socle `b02c25c` intégré). Recettes
`lab/*_test.sh`. Résultats et limites : [VALIDATION.md](VALIDATION.md) et
[PROGRESS.md](PROGRESS.md).

Reste, sur son installation (`RECETTE-0.7.0.md`) : essai avec le vrai AllDebrid (`inspect-check`) et le vrai RDT Client ; clé du
Stream, AIOStreams, VLC, mesures 4K ; migration des plugins par leurs agents.

Point de retour : 0.5.0 (`a62db2c`, `:sha-a62db2c`), et 0.3.0 (`c3677b4`).

## Branche isolée feature/interaction-delivery

Le lot [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md) complète
la remise unique. Rebaser après la livraison Claude, résoudre les migrations
et les conflits de qualification, obtenir les sources exactes des plugins et
valider en lab avant toute publication.

### Navigateur embarqué (historique)

Retiré en 0.5.0 ; ne pas le réintroduire pour la recette. Voir
[CHANGELOG.md](../CHANGELOG.md). La validation humaine reste explicite ;
aucun état navigateur ni jeton de vérification ne doit être transmis au SDK.
