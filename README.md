# DDL Bridge FR

Service Docker d'indexation et de recherche de liens DDL, avec un seul moteur et
deux sorties indépendantes :

- **Newznab**, ajouté dans Prowlarr puis synchronisé vers Sonarr et Radarr. Les
  liens sont remis à **RDT Client**, seul gestionnaire de téléchargement ;
- **addon Stremio**, compatible AIOStreams, pour les flux HTTP et HLS lisibles
  et, si vous l'activez, les liens d'hébergeur débloqués à la lecture par
  AllDebrid.

Le service ne télécharge aucun média pour la bibliothèque et ne transcode rien.
Il ne relaie et ne garde des octets que si vous activez le cache de lecture.
Aucune vérification humaine (CAPTCHA) n'est contournée. Aucun fournisseur n'est
actif par défaut, et aucun adaptateur de site DDL n'est livré.

```mermaid
flowchart LR
  subgraph bridge[DDL Bridge]
    F[Fournisseurs] --> M[Moteur unique + cache SQLite]
    M --> R[Résolution et vérification]
  end
  P[Prowlarr] -- Newznab --> M
  P -- synchronise --> A[Sonarr / Radarr]
  A -- NZB de liaison, mode=addfile --> D[RDT Client]
  R -- liens d'hébergeur --> D
  S[Stremio / AIOStreams] -- addon --> M
  S -- lecture directe --> H[(Hébergeur ou serveur de fichiers)]
  S -. lecture avec cache, facultative .-> bridge
```

## Version de test

La branche `main` contient DDL Bridge 0.5.0 et le SDK 1.1 ; la 0.7.0
(SDK 1.2) est en revue, non publiée. Le tag GHCR
`:test` est une version de recette, pas une version stable. Pour un
déploiement reproductible, privilégier un tag `sha-…` ou le digest vérifié,
et suivre la [recette](docs/RECETTE-0.7.0.md).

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
| Installation, réseau, mise à jour | [docs/INSTALLATION.md](docs/INSTALLATION.md) |
| RDT, Prowlarr, Sonarr, Radarr, AIOStreams, MediaFlow, FlareSolverr | [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md) |
| Fournisseurs : catalogue JSON, HTTP/WebDAV, Internet Archive, plugins | [docs/PROVIDERS.md](docs/PROVIDERS.md) |
| Rendu JavaScript avec un FlareSolverr existant | [docs/FLARESOLVERR.md](docs/FLARESOLVERR.md) |
| Langue des titres recherchés | [docs/LANGUES.md](docs/LANGUES.md) |
| Débrideur et hébergeurs de RDT Client, découverts | [docs/CAPACITES_RDT.md](docs/CAPACITES_RDT.md) |
| Stream AllDebrid et cache disque 4K | [docs/STREAM.md](docs/STREAM.md) |
| Recette de mise à jour et retour arrière | [docs/RECETTE-0.7.0.md](docs/RECETTE-0.7.0.md) |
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
