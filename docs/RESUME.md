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

Évolution « moteur, profils, administration » (demande du 2026-12-29), base
`270489f` (branche `publish/http2-lab-270489f`, image `:sha-270489f`, 413
tests), branche `claude/project-thread-k29hp2`. Les trois lots et les
corrections de relecture sont faits (561 tests, 1 ignoré). Image publiée le
2026-12-29 : `:sha-98e14d6`, digest
`sha256:e00aa13932847d4f8f7ba6ac10d1b675873ac25b99a56a62375bdf00bf4d024e`
(le tag `:test` la désigne aussi). Aucun déploiement chez l'utilisateur.
Ensuite : attendre sa recette (`RECETTE.md`).
