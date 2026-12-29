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

Stabilisation 0.2.3 (demande du 2026-12-29), branche
`claude/project-thread-k29hp2`, base `c31dc19` (image `:sha-c31dc19`). Les deux
lots, les deux revues et les validations sont faits ([AUDIT-POST-0.2.2.md](AUDIT-POST-0.2.2.md), D48 à
D50). Publication : `git push origin <commit>:publish/<nom>` (jamais `latest`),
puis la PR 2, **à ne pas fusionner** : l'utilisateur la valide. Aucun déploiement
chez l'utilisateur.
