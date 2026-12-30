# Étude de DDLArr Suite

Document de référence, à tenir à jour à chaque étude (consigne de `CLAUDE.md`).

| | |
|---|---|
| Source | <https://github.com/z-m-g/ddlarr-suite>, MIT, « Copyright (c) 2024 z-m-g » |
| Révision étudiée | 1.3.9, commit `76e9982c816b2f0a9a62b9ebf99fc47646b2786a` (2026-12-18), toujours la tête au 2026-12-30 |
| DDL Bridge comparé | 0.8.1, SDK 1.2, commit `565bd31` |
| Méthode | lecture du code et des essais ; aucun code de DDLArr n'a été exécuté, aucune dépendance ajoutée |

## Reprises et adaptations (0.9.0)

| Fonction | Fichiers DDLArr | Décision | Ce qui change dans le Bridge | Essais |
|---|---|---|---|---|
| Wikidata comme source de titres | `indexer/src/utils/imdb.ts` | **Adaptation** | `metadata/wikidata.py` : requête par identifiant IMDb ou TMDB, une branche par propriété (pas d'`OPTIONAL` croisés), ambiguïté refusée, aucune région inventée ; cache SQLite avec expiration au lieu du fichier JSON permanent ; fusion par fiabilité avec TMDB et Cinemeta au lieu d'une source unique | `tests/test_metadata.py` |
| `year` explicite et année en fin de requête | `indexer/src/routes/torznab.ts` | **Adaptation** | lu et prioritaire, mais non annoncé ([upstream.md](upstream.md)) ; les titres à chiffres restent entiers | `tests/test_newznab_year.py` |
| Correspondance des titres | `indexer/src/utils/text.ts` | **Adaptation partielle** | reprise : accents, ponctuation et espaces ignorés (`title_key`, égalité seule, plus chiffres romains). **Rejet** : Levenshtein et « titre contenu », qui confondent *Heat*/*Head*, *Alien*/*Aliens*, *Cars*/*Cars 2* | `tests/test_title_corpus.py` |
| Qualité, langue, saison, taille | `indexer/src/scrapers/base.ts` | **Déjà présent** (`parsing/release.py`, `parsing/text.py`, plus complet) ; publié dans le SDK 1.3 | `tests/test_ddlarr_cases.py` |
| Stratégies d'essais | `indexer/test/{base,loadix-normalize,loadix-scraper,wawacity,zonetelecharger,torznab-routes,xml,text}.test.ts` | **Adaptation** des cas (épisode et pack, identifiant décisif, titre français, GUID distincts, années) avec des données synthétiques | `tests/test_ddlarr_cases.py` |

## Déjà présent, non repris

| DDLArr | Équivalent du Bridge |
|---|---|
| `utils/http.ts` | `net/http.py` : destinations contrôlées, quotas par domaine, `Retry-After` |
| `utils/flaresolverr.ts` | `resolve/renderer.py`, confiné par le proxy de rendu |
| `utils/xml.ts`, routes Torznab | sortie Newznab, catégories, pagination sans perte |
| scrapers (`bookys`, `darkiworld`, `loadix`, `wawacity`, `zonetelecharger`) | ce sont des plugins : hors périmètre du noyau, laissés à leurs agents |
| sessions de site (`loadix.ts`) | sessions isolées du SDK |

## Rejeté

| DDLArr | Raison |
|---|---|
| `utils/dlprotect.ts`, `botasaurus-service/` : traitement automatique de pages de protection | interdit : une vérification humaine est signalée (`interaction_required`), jamais traitée ni déléguée |
| cache distant de résolution de liens | interdit : cache local seulement ; aussi un contournement indirect possible |
| `downloader/`, `qbittorrent/` : gestionnaire de téléchargement intégré | RDT Client est le seul gestionnaire |
| résultat factice pour le test de connexion, faux torrent, `seeders` inventés | un résultat publié doit être réel |
| résultats sans taille écartés | la taille inconnue reste inconnue, la release reste |
| erreurs rendues en liste vide | un échec n'est jamais un résultat vide |
| identité fondée sur l'adresse | une adresse temporaire change ; l'identité vient de `ref` |
| `User-Agent` avec contact figé | agent générique, contact réglable par l'exploitant |

## Reporté (voir [ROADMAP.md](ROADMAP.md))

Catégorie anime (5070), numérotation absolue, ebooks, magazines et bandes
dessinées, autres débrideurs pour le Stream.

## Licences des dépendances tierces de DDLArr

Aucune n'est reprise : le Bridge n'importe ni DDLArr ni ses paquets.
