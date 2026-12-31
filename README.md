# DDL Bridge FR

Indexeur intelligent Docker de recherche de liens DDL, extensible par plugins.
Un seul moteur, un SDK commun, deux sorties indépendantes :

- **Newznab**, ajouté dans Prowlarr puis synchronisé vers Sonarr et Radarr.
  Les liens sont remis à **RDT Client**, seul gestionnaire de téléchargement.
- **Addon Stremio privé pour AIOStreams** : remise de sources HTTP/HLS ou
  d'autres références dont la compatibilité est démontrée, avec les
  métadonnées et conditions de lecture autorisées.

Le noyau centralise le client HTTP, les sessions, la qualification, les
débrideurs et le solver (turnsolver, facultatif). Les plugins restent spécialisés
dans leur source. Aucun fournisseur n'est actif par défaut.

**Architecture de référence approuvée le 30 décembre 2026 : le Bridge ne
transporte, ne télécharge, ne stocke et ne transcode aucun média.**
AIOStreams/lecteur (et leur proxy éventuel) transportent la vidéo ; RDT
télécharge. Rendu de pages et challenges passent exclusivement par
[turnsolver](docs/TURNSOLVER.md), facultatif et désactivé par défaut.

```mermaid
flowchart LR
  ARR[Sonarr / Radarr] --> P[Prowlarr]
  P -->|Newznab| B[DDL Bridge]
  S[Stremio] --> A[AIOStreams]
  A -->|Addon privé| B
  B <--> F[Plugins de sources]
  B --> C[Services communs SDK / cache métadonnées]
  C --> D[Débrideurs / turnsolver]
  B -->|Liens corrélés| R[RDT Client]
  B -->|URL et en-têtes autorisés| A
  H[Source média] -->|Fichier| R
  H -->|Flux direct ou proxy externe| S
```

## Versions

La 0.9.0 (SDK 1.3) est la candidate en recette, publiée en `:sha-8e66c25`, non
fusionnée. La 0.8.1 (SDK 1.2), corrective, est publiée en `:sha-565bd31`. La 0.8.0 reste en `:sha-3448c6c`. La 0.7.0 (`:sha-92cdd04`)
contient encore le cache vidéo et MediaFlow. Pour un déploiement reproductible,
utiliser un tag `sha-…` ou un digest vérifié. Recette, mise à jour et retour
arrière : [docs/RECETTE-0.8.1.md](docs/RECETTE-0.8.1.md).

## Essai rapide, sans aucun secret tiers

```bash
git clone https://github.com/cerede2000/DDL-Bridge && cd DDL-Bridge
docker compose pull
docker compose -f compose.yaml -f compose.test.yaml up -d
docker compose -f compose.yaml -f compose.test.yaml exec ddl-bridge ddl-bridge keys
```

La dernière commande affiche la clé Newznab et l'URL du manifeste. La démo
contient des films libres (Sintel `tt1727587`, Big Buck Bunny `tt1254207`) et la
série Pioneer One (`tt1748166`).

## Documentation

| Sujet | Fichier |
|---|---|
| Architecture de référence (prioritaire) | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Mission de recentrage pour Claude | [docs/PROMPT-CLAUDE-RECENTRAGE.md](docs/PROMPT-CLAUDE-RECENTRAGE.md) |
| Installation, réseau, mise à jour | [docs/INSTALLATION.md](docs/INSTALLATION.md) |
| RDT, Prowlarr, Sonarr, Radarr, AIOStreams, turnsolver | [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md) |
| Fournisseurs : catalogue JSON, HTTP/WebDAV, Internet Archive, plugins | [docs/PROVIDERS.md](docs/PROVIDERS.md) |
| Solver : rendu, liens protégés, challenges | [docs/TURNSOLVER.md](docs/TURNSOLVER.md) |
| Langue des titres recherchés | [docs/LANGUES.md](docs/LANGUES.md) |
| Débrideur et hébergeurs de RDT Client, découverts | [docs/CAPACITES_RDT.md](docs/CAPACITES_RDT.md) |
| Remise Stream à AIOStreams | [docs/STREAM.md](docs/STREAM.md) |
| Recette 0.8.1 et retour arrière | [docs/RECETTE-0.8.1.md](docs/RECETTE-0.8.1.md) |
| Bilan de la revue corrective | [docs/AUDIT-0.8.1.md](docs/AUDIT-0.8.1.md) |
| Recette 0.9.0 et retour arrière | [docs/RECETTE-0.9.0.md](docs/RECETTE-0.9.0.md) |
| Revue de la 0.9.0 | [docs/AUDIT-0.9.0.md](docs/AUDIT-0.9.0.md) |
| Guide des agents des plugins (SDK 1.3) | [docs/PLUGINS-SDK13.md](docs/PLUGINS-SDK13.md) |
| Étude de DDLArr Suite | [docs/ETUDE-DDLARR.md](docs/ETUDE-DDLARR.md) |
| Diagnostic, secrets, sauvegarde, retour arrière | [docs/EXPLOITATION.md](docs/EXPLOITATION.md) |
| Ce qui est vérifié, et ce qui ne l'est pas | [docs/VALIDATION.md](docs/VALIDATION.md) |
| Banc de test avec les vraies applications | [docs/LAB.md](docs/LAB.md) |

## Développement

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check . && uv run mypy src
scripts/smoke.sh   # construit l'image et fait un essai de bout en bout
```

## Licence

Tous droits réservés : voir [LICENSE](LICENSE). Aucune licence de réutilisation
n'est accordée pour l'instant. Les composants tiers gardent les leurs :
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
