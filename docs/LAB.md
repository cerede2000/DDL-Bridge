# Banc de test avec les vraies applications

> **Architecture cible du 30/12/2026 :** voir [ARCHITECTURE.md](ARCHITECTURE.md). Le Bridge
> ne transporte plus aucun média dans la cible ; les fonctions de proxy,
> cache vidéo et intégration directe MediaFlow de la candidate 0.7.0 sont
> historiques, en attente de retrait du code. Ne pas les activer.
> Les descriptions et tests historiques ne constituent pas une validation
> du futur parcours AIOStreams.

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
4. Ajout de Sintel et de Pioneer One, au moins une release acceptée, grab en
   `mode=addfile`.
5. Exactement deux tâches DDL, une par catégorie, avec la bonne URL de release,
   la bonne release et ses liens, sans erreur.
6. Une seule remise par tâche, aucune erreur dans le journal du bridge, contrôle
   refait 30 secondes plus tard.
7. Sur les flux donnés par AIOStreams : HEAD 200, GET Range 206 et début de MP4.
8. Média qui exige un en-tête secret : le bridge ne le propose qu'à travers
   MediaFlow, lu en HEAD 200 puis 206, directement et par AIOStreams.

Toute assertion non tenue termine le script avec un code non nul. Chaque passage
repart de zéro et teste l'image construite depuis les sources présentes
(`DDL_BRIDGE_IMAGE` pour en imposer une autre).

## Images (épinglées dans `lab/compose.yaml`)

| Image | Version |
|---|---|
| rogerfar/rdtclient | 2.0.147 |
| linuxserver/prowlarr | 3.2.1.5871 |
| linuxserver/sonarr | 4.0.20.3014 |
| linuxserver/radarr | 7.1.2.11103 |
| viren070/aiostreams | v2.39.3 |
| flaresolverr/flaresolverr (profil `browser`) | v3.5.2 |
| mhdzumair/mediaflow-proxy | `latest` épinglée par empreinte |

## Essai du navigateur optionnel

Vérifié à la main le 2026-12-27 avec FlareSolverr 3.5.2 et le proxy de sortie :
une page locale qui n'affiche son lien qu'après exécution de JavaScript a donné
un flux lisible, et les requêtes du navigateur hors liste ont été refusées.

## Pagination avec Prowlarr, Sonarr et Radarr

`lab/pagination/` monte le bridge devant une source synthétique (publications
inventées, latence, source bloquée, versions mortes), un relais qui note chaque
page demandée, et les vrais Prowlarr, Sonarr et Radarr. Aucun média, aucun
compte, aucun service existant.

```sh
docker network create ddl-lab   # une fois
python3 lab/pagination/run.py <image> sain|bloquees|mortes resultat.json
```

`LAB_HTTP_PROXY` sert aux Arr pour leurs métadonnées. Le banc est détruit après
chaque passage, car Prowlarr garde les capacités sept jours.
