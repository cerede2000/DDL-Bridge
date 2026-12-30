# Recette 0.9.0 (laboratoire utilisateur)

Évolution du noyau : Wikidata, SDK 1.3, comparaison des titres, parallélisation.
Aucune migration de base ; `/play`, NZB et GUID inchangés depuis la 0.8.1.
Image à essayer, publiée avec l'accord du mainteneur, sans `test` ni `latest` :
`ghcr.io/cerede2000/ddl-bridge-fr:sha-8e66c25`
(`sha256:9c857f1ec1d1e332048e1409d87feea402145aee43ee0fbf33285a4322da3c8a`).

Point de retour : `ghcr.io/cerede2000/ddl-bridge-fr:sha-565bd31`
(`sha256:d47ed4985dd0be07ec9958da560fdbb82f2f6f11a0ac37815fce56d41a5fb2e6`).

## 1. Mettre à jour

```bash
cd /server/stacks/ddlbridge
bash update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-8e66c25   # scripts/stack
```

`update.sh` sauvegarde, ne change que la ligne `image:` de `ddl-bridge` et
revient seul en arrière si le service n'est pas sain. Aucun réglage nouveau
n'est obligatoire. À connaître : le Bridge joint désormais
`query.wikidata.org` (`METADATA_WIKIDATA_ENABLED=false` pour le couper ; si une
politique réseau filtre ses sorties, y ajouter cet hôte).

## 2. Contrôles en lecture seule

```bash
curl -fsS http://127.0.0.1:8787/version      # 0.9.0, SDK 1.3
curl -fsS http://127.0.0.1:8787/readyz
docker compose exec ddl-bridge ddl-bridge check
docker compose logs --since 10m ddl-bridge
```

Dans les journaux, `métadonnées … indisponibles` nomme une source qui ne répond
pas ; la console (langues) donne `metadata_failures` dans ce cas.

## 3. Ce qu'il faut essayer

| Essai | Attendu |
|---|---|
| Un film à titre français différent (sans clé TMDB si possible) | retrouvé sous le titre de Wikidata |
| Un titre à apostrophe, trait d'union ou chiffre romain | mêmes versions qu'avant, parfois davantage, jamais une autre œuvre |
| Une source lente ou en panne avec une autre saine | les résultats de la saine arrivent dans les délais, bilan partiel |
| Deux recherches identiques en même temps | un seul appel par source (compteurs de la console) |
| Vos plugins actuels | chargés sans changement |

Puis, comme à la recette 0.8.1 : AIOStreams et lecteur, et **un seul** grab
choisi ([RECETTE-0.8.1.md](RECETTE-0.8.1.md), sections 3 et 4).

## Retour arrière

```bash
cd /server/stacks/ddlbridge
bash rollback.sh <sauvegarde indiquée par update.sh>
```

La base reste celle en service. Les liens `/play`, NZB et tâches RDT restent
compris dans les deux sens. Les métadonnées en cache sont simplement relues.
Un plugin passé au SDK 1.3 ne se charge pas sur la 0.8.1 : garder sa version
précédente pour le retour.

## Ce qui n'a pas été vérifié

Wikidata, TMDB et Cinemeta réels (doubles seulement, voir
[VALIDATION.md](VALIDATION.md)), AllDebrid réel, votre RDT Client, vos lecteurs
et vos plugins.
