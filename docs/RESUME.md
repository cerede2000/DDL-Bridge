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

Corrections des audits de ca8ce07 et 00f212e sur la branche
`fix/audit-ca8ce07` (PR 1, rapports `AUDIT-*.md`). La version est prête pour un
audit externe : attendre ses conclusions. **Ne pas fusionner la PR, publier
d'image (`publish/**`, étiquettes `v*`) ni toucher aux services existants sans
l'accord de l'utilisateur.** Image à essayer en local : `scripts/image.sh`.
