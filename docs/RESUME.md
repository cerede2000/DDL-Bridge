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

Stabilisation 0.2.2 (demande du 2026-12-29), branche
`claude/project-thread-k29hp2`, base `90d7a2c` (image `:sha-90d7a2c`). Les
quatre corrections sont faites ([CHANGELOG.md](../CHANGELOG.md), D41 à D45) ;
reste la relecture, les bancs (`lab/rollback_test.sh`, `lab/compose_test.sh`,
`lab/run_lab.sh`), la publication
(`git push origin <commit>:publish/<nom>`, jamais `latest`) et la PR 2. La
fusion dans `main` suit les contrôles ; aucun déploiement chez l'utilisateur.
