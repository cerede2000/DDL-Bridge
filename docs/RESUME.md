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

0.3.0 publiée le 2026-12-29 : commit `c3677b4`, images `:sha-c3677b4` (= `:test`)
et `:sha-c3677b4-browser`. Point de retour : 0.2.3, commit `1302806`
(`:sha-1302806`). La PR 2 contient les deux et attend la validation de
l'utilisateur : **ne pas la fusionner**. Plugins non modifiés, rien n'est
déployé. Ensuite : sa recette avec `docs/examples/compose.ddlbridge.yaml`, puis
l'adaptation des plugins (hooks de reprise) s'il la demande.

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
