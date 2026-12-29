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

0.4.0 publiée : commit `f00a590`, `ghcr.io/cerede2000/ddl-bridge-fr:sha-f00a590`
(`sha256:3c05d9f0c0ab…`), PR 2 à jour, non fusionnée.
Ensuite, demandé par Benjamin le 2026-12-29 à 21:11 : retirer le navigateur
manuel devenu inutile (code, image, Compose, essais, publication) sans toucher au
filtre du rendu FlareSolverr, et raccourcir le build et les tests sans en
supprimer d'utile (suite lancée deux fois, tests en parallèle).
Ensuite : la recette de l'utilisateur ([RECETTE.md](RECETTE.md)), puis
l'adaptation des plugins s'il la demande ([LANGUES.md](LANGUES.md#pour-le-mainteneur-dun-plugin)).
Point de retour : 0.3.0, commit `c3677b4` (`:sha-c3677b4`), validée chez lui.
Plugins non modifiés, rien n'est déployé par la session.

## Branche isolée feature/interaction-delivery

Le lot [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md) complète
la remise unique. Rebaser après la livraison Claude, résoudre les migrations
et les conflits de qualification, obtenir les sources exactes des plugins et
valider en lab avant toute publication.

### Navigateur embarqué

Voir [MANUAL-BROWSER-LAB.md](MANUAL-BROWSER-LAB.md). Branche isolée, pas de
publication. Valider les deux images et la recette Chromium dans le lab.
Fusionner ensuite le dernier travail de Claude ; vérifier les signaux et
les hooks de reprise par plugin. Ne transférer aucun état navigateur
ou jeton de vérification au SDK.
