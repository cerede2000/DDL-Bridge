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

0.3.0 (2026-12-29) : intégration de la livraison « navigateur et interactions »
sur la branche `claude/project-thread-k29hp2`. Point de retour : 0.2.3, commit
`1302806` (image `:sha-1302806`). Plugins non modifiés. Rien n'est déployé.

Stabilisation 0.2.3 (demande du 2026-12-29), branche
`claude/project-thread-k29hp2`, base `c31dc19` (image `:sha-c31dc19`). Les deux
lots, les deux revues et les validations sont faits ([AUDIT-POST-0.2.2.md](AUDIT-POST-0.2.2.md), D48 à
D50). Publication : `git push origin <commit>:publish/<nom>` (jamais `latest`),
puis la PR 2, **à ne pas fusionner** : l'utilisateur la valide. Aucun déploiement
chez l'utilisateur.

Stabilisation 0.2.2 (demande du 2026-12-29), branche
`claude/project-thread-k29hp2`, base `90d7a2c` (image `:sha-90d7a2c`). Les
quatre corrections sont faites ([CHANGELOG.md](../CHANGELOG.md), D41 à D45) ;
reste la relecture, les bancs (`lab/rollback_test.sh`, `lab/compose_test.sh`,
`lab/run_lab.sh`), la publication
(`git push origin <commit>:publish/<nom>`, jamais `latest`) et la PR 2. La
fusion dans `main` suit les contrôles ; aucun déploiement chez l'utilisateur.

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
