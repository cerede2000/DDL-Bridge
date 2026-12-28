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

Corrections de l'audit sur la branche `fix/audit-ca8ce07` (rapport :
`AUDIT-ca8ce07.md`). Attendre la relecture de l'utilisateur. **Ne publier aucune
image sans son accord** (`publish/**`, étiquettes `v*`).
