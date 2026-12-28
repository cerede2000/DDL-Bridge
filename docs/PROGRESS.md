# Avancement

- [x] Analyse des dépôts de référence (`upstream.md`)
- [x] Initialisation : CLAUDE.md, docs, sous-agent Opus
- [x] Lot 1 : moteur, fournisseurs, Stremio, Newznab
- [x] Lot 2 : remise RDT
- [x] Lot 3 : extensions, Docker, CI, documentation
- [x] Banc réel Prowlarr/Sonarr/Radarr/RDT/AIOStreams
- [x] Revue de sécurité (Opus) et corrections
- [x] Image de test publiée : `ghcr.io/cerede2000/ddl-bridge-fr:test`
- [x] Audit externe de ca8ce07 : corrections P0, P1, P2 (`AUDIT-ca8ce07.md`)
- [x] Audit externe de 00f212e : quatre P1, deux relectures, MediaFlow sur le
      banc, image par commit (`AUDIT-00f212e.md`)
- [x] Audit externe de bd8ec77 : deux anomalies (`AUDIT-bd8ec77.md`), fusion et
      publication autorisées par l'utilisateur
- [ ] Recette isolée par l'utilisateur (`recette/`)
- [ ] Retours de l'essai par l'utilisateur

### Lot local — métadonnées et configuration à chaud

Base : 4b7eb07. Métadonnées déclarées normalisées, affichage des codecs et de
la VO, diagnostic des rejets, déduplication stricte par identité, distinction
des éditions d'un même fournisseur. Rechargement automatique sur fichier
stable, préparation isolée, bascule sous verrou lecteurs/rédacteur, retrait
des références périmées, maintien des tâches et secrets. Tests synthétiques
dans `tests/test_hot_reload.py`. Aucune publication ni modification des
services de l'utilisateur.
