# Recette 0.5.0 — version de test

DDL Bridge 0.5.0, SDK 1.1. La PR [#2](https://github.com/cerede2000/DDL-Bridge/pull/2)
a été fusionnée avec autorisation pour une version de test ; aucun déploiement
en production ni test avec les identifiants réels n'est implicite.

## Candidate déjà vérifiée

- Révision `eae918bfd0bfab8d510dcb21d6903c7773b7e3e2`.
- Image immuable `ghcr.io/cerede2000/ddl-bridge-fr:sha-eae918b`.
- Digest `sha256:7b696b4330d3ef5485ce04cc5f9a4df8d2230894204d6ec61e2c18600ef65796`.
- [CI](https://github.com/cerede2000/DDL-Bridge/actions/runs/52609109079) : 996 essais, couverture 90,51 %.
- [Publication](https://github.com/cerede2000/DDL-Bridge/actions/runs/52611726023) :
  image essayée, vrai FlareSolverr isolé, digest relu et tags vérifiés.

Le tag flottant `test` suit la dernière publication de recette. Une nouvelle
publication depuis `main` peut changer son digest : vérifier le commit annoncé
avant tout remplacement de service. Ne pas utiliser `latest`.

## Avant une mise à jour

- Garder le digest de l'image actuellement installée et sauvegarder le Compose,
  la configuration et `/data` avec les scripts [stack](INSTALLATION.md#mise-à-jour-et-retour-arrière-depuis-cockpit).
- Retirer les anciens services et variables du navigateur manuel et de son
  proxy, voir [CHANGELOG](../CHANGELOG.md#avant-de-mettre-à-jour). Conserver le
  FlareSolverr indépendant si utilisé.
- Valider les réseaux et la configuration Compose, sans démarrer d'autres
  services. Les volumes, identités de release et secrets doivent être conservés.
- La découverte automatique du débrideur et des hébergeurs n'est pas livrée
  dans 0.5.0 : conserver les réglages RDT actuels pour cette recette.

## Contrôles en lecture seule après une mise à jour volontaire

```bash
cd /server/stacks/ddlbridge
docker compose config -q
docker compose ps ddl-bridge
docker inspect --format '{{.Config.Image}} {{index .Config.Labels "org.opencontainers.image.revision"}}' ddl-bridge
curl -fsS http://127.0.0.1:8787/version
curl -fsS http://127.0.0.1:8787/readyz
docker compose exec ddl-bridge ddl-bridge check
```

Adapter l'adresse et le port à l'installation. Vérifier la version 0.5.0,
le commit de la candidate retenue, l'état des plugins et l'absence de nouvelles
remises RDT. L'essai de rendu intégré `ddl-bridge renderer-test` utilise une
page synthétique du lab ; il ne nécessite ni clé de débrideur ni téléchargement.
Ne l'exécuter que si le renderer est configuré et autorisé.

Dans Cockpit, tester une recherche de diagnostic légitime, les profils et les
sources. La compatibilité avec les plugins réels et leur état de session reste
à valider. Aucune vérification humaine n'est automatisée.

## Retour arrière

Utiliser `scripts/stack/rollback.sh` avec la sauvegarde réalisée avant mise à
jour ; ne pas supprimer les volumes. Les images historiques 0.4.0
(`sha-f00a590`) et 0.3.0 (`sha-c3677b4`) restent les points de retour documentés.
Voir la [procédure historique](RECETTE.md#retour-arrière) pour les différences de
configuration. Ne restaurer la base que si nécessaire et après analyse des
remises créées depuis la sauvegarde.
