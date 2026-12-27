# Reprise

## Restaurer le dépôt

Le dépôt de travail est local à la machine de la session. Après chaque lot, un
bundle Git complet est déposé dans le dossier partagé du projet :

```bash
git clone /mnt/project-files/ddl-bridge-fr/ddl-bridge-fr.bundle ddl-bridge-fr
cd ddl-bridge-fr && git checkout dev/v1
# puis : uv sync && uv run pytest -q
```

Créer le bundle : `scripts/bundle.sh`.

## Prochain geste

Lot 3 : tests de sécurité réseau et de résolution, fournisseurs externes,
Dockerfile, Compose, CI, documentation. Puis banc réel (`lab/`), revue Opus et
matrice de validation.
