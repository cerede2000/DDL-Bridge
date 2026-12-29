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

Correctifs post-audit 0.2.0 (demande du 2026-12-29), version 0.2.1, branche
`claude/project-thread-k29hp2`, base `98e14d6` (image `:sha-98e14d6`, retour
arrière possible aussi vers `:sha-270489f`). Détail :
[AUDIT-POST-0.2.0.md](AUDIT-POST-0.2.0.md). Publication autorisée :
`git push origin <commit>:publish/<nom>` (le workflow essaie l'image avant de
déplacer `:test`), jamais `latest`, aucun déploiement chez l'utilisateur.
L'intégration dans `main` se fait par PR ; la fusion revient à l'utilisateur.
