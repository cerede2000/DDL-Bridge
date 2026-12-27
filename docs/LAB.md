# Banc de test avec les vraies applications

```bash
lab/run_lab.sh          # démarre, configure par les API et vérifie la chaîne
lab/run_lab.sh down     # supprime conteneurs, volumes et réseau
```

Le banc est isolé (réseau `ddl-lab`, ports sur la boucle locale) et n'utilise
aucun jeton de débrideur. Sonarr et Radarr ont besoin d'accéder à leurs services
de métadonnées ; derrière un proxy, définir `LAB_HTTP_PROXY`.

## Ce qu'il vérifie

1. Compte et catégories créés dans RDT Client.
2. Client SABnzbd de Sonarr et Radarr vers RDT, test de connexion compris.
3. Indexeur Generic Newznab dans Prowlarr, synchronisé vers les deux Arr.
4. Ajout de Sintel et de Pioneer One, recherche, grab en `mode=addfile`.
5. Tâches DDL créées dans RDT et liens remis par le bridge (« links added »).
6. Lecture du film et de l'épisode à travers AIOStreams.

## Images (épinglées dans `lab/compose.yaml`)

| Image | Version |
|---|---|
| rogerfar/rdtclient | 2.0.147 |
| linuxserver/prowlarr | 3.2.1.5871 |
| linuxserver/sonarr | 4.0.20.3014 |
| linuxserver/radarr | 7.1.2.11103 |
| viren070/aiostreams | v2.39.3 |
| flaresolverr/flaresolverr (profil `browser`) | v3.5.2 |

## Essai du navigateur optionnel

Vérifié à la main le 2026-12-27 avec FlareSolverr 3.5.2 et le proxy de sortie :
une page locale qui n'affiche son lien qu'après exécution de JavaScript a donné
un flux lisible, et les requêtes du navigateur hors liste ont été refusées.
