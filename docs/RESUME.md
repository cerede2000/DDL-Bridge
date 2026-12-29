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

Les audits de ca8ce07, 00f212e et bd8ec77 sont traités (rapports `AUDIT-*.md`).
Le 2026-12-28, l'utilisateur a autorisé la fusion de la PR 1 et la publication
de l'image corrigée (`:test` et `:sha-<commit>`). Attendre le retour de sa
recette (`recette/`). Toute nouvelle publication ou tout changement de ses
services demande de nouveau son accord.

## Lot local suivant

Appliquer le correctif de métadonnées/rechargement à chaud sur 4b7eb07,
valider la suite et reconstruire une image de lab. Le plugin externe
correspondant reste hors dépôt. Publication et déploiement soumis à accord.

## Lot HTTP/2 (2026-12-29)

Correctif local sur 7cea58c, branche `lab/safehttp-http2`.
Lire `docs/LAB-HTTP2.md` et les résultats de `docs/PROGRESS.md`.
Prochain geste : importer le bundle, construire l'image locale par commit
et réaliser la recette autorisée du lab via Cockpit. Ne pas publier ni
déployer sans autorisation. Aucun plugin externe n'a été modifié.
