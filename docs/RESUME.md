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

0.6.0 (mission « rendu réel et reprise » du 2026-12-29) : pages désignées,
attente, clé Turnstile d'essai, exemple `recette_coquille`, `lab/recette_test.sh`,
contrat [CONTRAT_PLUGIN.md](CONTRAT_PLUGIN.md). **Image non publiée** : demander
avant `publish/…`.
0.5.0 et SDK 1.1 intégrés dans `main` par la PR 2 : merge `59820f5`,
avec le même arbre que la candidate `eae918b`. Publication de test réussie
(`sha-eae918b`, digest `sha256:7b696b4330d3ef5485ce04cc5f9a4df8d2230894204d6ec61e2c18600ef65796`).
La version stable et le déploiement serveur restent hors périmètre.
Non démontré pour la 0.6.0 : l'appel depuis le plugin `recherche_ddl` (hors\npérimètre sur demande), une page HTTPS publique, le vrai RDT et un débrideur.\nEnsuite : la recette de l'utilisateur ([RECETTE-0.5.0.md](RECETTE-0.5.0.md)), puis
l'adaptation des plugins s'il la demande ([LANGUES.md](LANGUES.md#pour-le-mainteneur-dun-plugin)).
Point de retour : 0.3.0, commit `c3677b4` (`:sha-c3677b4`), validée chez lui.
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
