# DDL Bridge FR

Service Docker d'indexation et de recherche de liens DDL, avec deux sorties :

- **Newznab**, ajouté dans Prowlarr puis synchronisé vers Sonarr et Radarr ; les
  liens sont remis à **RDT Client**, seul gestionnaire de téléchargement ;
- **addon Stremio**, compatible AIOStreams, pour les flux HTTP et HLS lisibles.

Le service ne télécharge, ne relaie et ne stocke aucun média. Aucun fournisseur
n'est actif par défaut.

> Version de travail : la documentation d'installation arrive avec la première
> image de test.

```bash
# Essai sans aucun secret tiers (catalogue de démonstration)
docker compose -f compose.yaml -f compose.test.yaml up -d --build
docker compose -f compose.yaml -f compose.test.yaml exec ddl-bridge ddl-bridge keys
```
