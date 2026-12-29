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
corrections de relecture sont faits (562 tests). Publication de l'image
`:sha-<commit>` autorisée pour cette livraison (`git push origin
<commit>:publish/<nom>`), jamais `latest`, aucun déploiement chez
l'utilisateur. Ensuite : attendre sa recette (`RECETTE.md`).
