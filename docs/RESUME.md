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
tests), branche `claude/project-thread-k29hp2`.

- Lot 1 (cache par fournisseur, coupe-circuit, métriques) : fait et relu.
- Lot 2 (parseur, profils, classement) : fait.
- Lot 3 (console d'administration) : à faire.
- Ensuite : relecture de sécurité, recette complète, image `:sha-<commit>`
  (publication autorisée pour cette livraison, jamais `latest`, aucun
  déploiement chez l'utilisateur).
