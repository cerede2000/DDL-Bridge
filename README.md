# DDL Bridge FR

Indexeur intelligent Docker de recherche de liens DDL, extensible par plugins.
Un seul moteur, un SDK commun, deux sorties indépendantes :

- **Newznab**, ajouté dans Prowlarr puis synchronisé vers Sonarr et Radarr.
  Les liens sont remis à **RDT Client**, seul gestionnaire de téléchargement.
- **Addon Stremio privé pour AIOStreams** : remise de sources HTTP/HLS ou
  d'autres références dont la compatibilité est démontrée, avec les
  métadonnées et conditions de lecture autorisées.

Le noyau centralise le client HTTP, les sessions, la qualification, les
débrideurs et le renderer FlareSolverr. Les plugins restent spécialisés
dans leur source. Aucun fournisseur n'est actif par défaut.

**Architecture de référence approuvée le 30 décembre 2026 : le Bridge ne
transporte, ne télécharge, ne stocke et ne transcode aucun média.**
AIOStreams/lecteur (et leur proxy éventuel) transportent la vidéo ; RDT
télécharge. Aucun contournement de vérification humaine ou de contrôle d'accès.

> Important : cette branche est documentaire. La candidate historique 0.7.0
> contient encore un chemin de cache vidéo et MediaFlow à retirer. Ne pas
> activer ces fonctions. Voir [l'architecture cible](docs/ARCHITECTURE.md).

```mermaid
flowchart LR
  ARR[Sonarr / Radarr] --> P[Prowlarr]
  P -->|Newznab| B[DDL Bridge]
  S[Stremio] --> A[AIOStreams]
  A -->|Addon privé| B
  B <--> F[Plugins de sources]
  B --> C[Services communs SDK / cache métadonnées]
  C --> D[Débrideurs / FlareSolverr]
  B -->|Liens corrélés| R[RDT Client]
  B -->|URL et en-têtes autorisés| A
  H[Source média] -->|Fichier| R
  H -->|Flux direct ou proxy externe| S
```

## Version de test

La branche `main` contenait DDL Bridge 0.5.0 et le SDK 1.1 lors de la
préparation de cette documentation ; la PR #3 de 0.7.0 (SDK 1.2) est en revue.
Elle annonce une image historique de recette `:sha-92cdd04`, non conforme à
la cible tant que le retrait du transport n'est pas validé. Le tag GHCR
`:test` est une version de recette, pas une version stable. Pour un
déploiement reproductible, privilégier un tag `sha-…` ou le digest vérifié,
et suivre la procédure correspondant à l'image réellement validée. La
[recette historique 0.7.0](docs/RECETTE-0.7.0.md) n'est pas celle de la cible.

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
| RDT, Prowlarr, Sonarr, Radarr, AIOStreams, FlareSolverr | [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md) |
| Fournisseurs : catalogue JSON, HTTP/WebDAV, Internet Archive, plugins | [docs/PROVIDERS.md](docs/PROVIDERS.md) |
| Rendu JavaScript avec un FlareSolverr existant | [docs/FLARESOLVERR.md](docs/FLARESOLVERR.md) |
| Langue des titres recherchés | [docs/LANGUES.md](docs/LANGUES.md) |
| Débrideur et hébergeurs de RDT Client, découverts | [docs/CAPACITES_RDT.md](docs/CAPACITES_RDT.md) |
| Remise Stream à AIOStreams (cible, sans transport) | [docs/STREAM.md](docs/STREAM.md) |
| Recette historique 0.7.0 et retour arrière | [docs/RECETTE-0.7.0.md](docs/RECETTE-0.7.0.md) |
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
