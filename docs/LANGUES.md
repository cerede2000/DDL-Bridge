# Langue des titres recherchés

Ce réglage choisit **le titre** demandé aux sources. Ce n'est pas un filtre
audio : une recherche en `en-US` trouve aussi des versions françaises.

## Réglages et priorité

1. `search_language` du fournisseur ;
2. `search_language` de son groupe ;
3. `DDL_SEARCH_LANGUAGE` ;
4. `fr-FR`.

Forme `langue-RÉGION`. Essayées : `fr-FR`, `fr-CA`, `en-US`, `en-GB`
(`fr_ca` est accepté et normalisé). Une valeur illisible est refusée.

```yaml
# providers.yaml
providers:
  - id: site_francais
    type: remote_http
    enabled: true
    config: {url: "http://site-fr:8000"}            # DDL_SEARCH_LANGUAGE

  - id: site_quebecois
    type: remote_http
    enabled: true
    config: {url: "http://site-qc:8000"}            # fr-CA par son groupe

  - id: archive
    type: internet_archive
    enabled: true
    search_language: en-US                          # prime sur tout groupe

groups:                                             # facultatif
  quebec:
    providers: [site_quebecois]
    search_language: fr-CA
```

Un fournisseur membre de deux groupes de langues différentes doit avoir son
propre `search_language`. Sinon il n'est pas chargé au démarrage, et un
rechargement à chaud est refusé (l'ancienne configuration reste). Un groupe qui
nomme un fournisseur inconnu est aussi signalé. `providers.yaml` se recharge à
chaud ; les deux variables d'environnement demandent de recréer le conteneur.

La langue ne fait pas partie de l'identité d'une édition : la changer ne change
ni GUID, ni `postUrl`, ni tâche RDT, et ne vide pas la base. Les réponses en
cache sont séparées par langue.

## D'où viennent les titres

| Source | Ce qu'elle donne |
|---|---|
| TMDB (clé facultative) | titre par langue et région, titre original, titre anglais, alias |
| Wikidata (sans clé, 0.9.0) | titre original, titres français et anglais, alias ; **sans région** (`fr`, jamais `fr-FR`) |
| Cinemeta (sans clé) | un seul nom, en anglais ; **aucune traduction** (vérifié : les paramètres de langue sont ignorés) |
| aucune | le titre tel que demandé |

L'ordre est TMDB, puis Wikidata si TMDB est absent, en panne ou incomplet, puis
Cinemeta s'il manque encore le titre ou l'année. Une source moins fiable ne fait
que compléter la précédente ; la panne de l'une n'empêche pas les autres ; une
réponse amputée n'est gardée que cinq minutes. `METADATA_BUDGET_SECONDS` (8)
borne l'ensemble. Quand Wikidata connaît plusieurs années de sortie, Cinemeta
tranche ; à défaut, la première est retenue. Wikidata n'est interrogé que par identifiant IMDb ou TMDB ;
s'il désigne deux éléments ou un autre type, la réponse est ignorée.

**Sans clé TMDB**, la traduction vient de Wikidata : une œuvre qui n'y a pas de
libellé français est cherchée sous ses titres original et anglais. Couper
Wikidata : `METADATA_WIKIDATA_ENABLED=false`. Son contact peut être donné dans
`WIKIDATA_USER_AGENT` (politique de Wikimedia).

`TMDB_LANGUAGE`, facultative, fixe la langue demandée à TMDB ; absente, c'est
`DDL_SEARCH_LANGUAGE`. La préférence d'un fournisseur reste servie par les
traductions de la même réponse. Une recherche par texte, sans identifiant, n'est
jamais traduite : associer deux œuvres par ressemblance serait une invention.

Le titre transmis aux Arr ne change pas avec la langue (anglais, sinon original).

## Replis

Un fournisseur qui déclare la capacité `search_titles` reçoit, un à la fois et
quatre au plus, sans répétition :

1. le titre de sa langue et région, s'il existe ;
2. le titre original ;
3. le titre anglais ;
4. un autre alias (titre canonique, même langue d'une autre région, autres).

Le suivant n'est essayé **que si** le précédent n'a rien donné qui réponde à la
question (identifiant ou titre, année, saison, épisode) **et** que la source n'a
opposé aucun 401, 403, 429, erreur serveur, résultat partiel, vérification ou
échec de rendu. Les essais partagent le délai de recherche du fournisseur et ses
limites par domaine.

## Ce que fait chaque source

| Fournisseur | Titres réellement demandés | Replis | Vérifié par |
|---|---|---|---|
| `json_catalog` | aucun appel : compare tous les titres connus à son catalogue | sans objet | tests |
| `http_index` | aucun appel : compare tous les titres connus à son index | sans objet | tests |
| `internet_archive` | une requête `OR` avec trois titres, celui de la langue d'abord | dans la requête | tests, et réel (ci-dessous) |
| `remote_http` | sans `search_titles: true` : la requête du SDK 1.0, inchangée ; avec : `search_title` et `language` | oui, avec l'option | double local |
| `example_catalog` | comparaison locale de tous les titres | sans objet | tests |
| FS24 (externe) | titre canonique et liste `media.titles`, à laquelle le titre localisé est ajouté ; ce que le plugin envoie vraiment est inconnu | non | **non vérifiable** : source absente |
| autre plugin SDK 1.0 | comme avant | non | tests (plugin d'essai) |

### Essai réel (archive.org, 29 décembre 2026)

*La Nuit des morts-vivants* (`tt0063350`, domaine public), métadonnées Cinemeta
réelles, recherche seule, aucun média lu.

| Langue | Titres connus | Requête émise | Retenus | Durée |
|---|---|---|---|---|
| `fr-FR`, `fr-CA`, `en-US` | Cinemeta : anglais | `title:("night of the living dead")` | 22 | 5 à 7 s |
| `fr-FR`, `fr-CA` | traductions **simulées** | `title:("la nuit des morts vivants") OR title:("night of the living dead")` | 22 | 3,5 à 8 s |

Aucune intégration avec TMDB réel n'a été faite (pas de clé) : ses réponses sont
reproduites par des doubles.

## Pour le mainteneur d'un plugin

Un plugin SDK 1.0 continue de fonctionner sans changement. Pour qu'il cherche le
titre préféré (nouvelle version du plugin requise) :

1. `manifest.yaml` : `sdk_version: "1.1"`, ajouter `search_titles` à
   `capabilities`.
2. Dans `search(query)`, envoyer au site `query.search_title` (quand il n'est pas
   `None`) au lieu de `query.media.title` ; **ne pas** boucler soi-même sur les
   titres, le bridge le fait.
3. `Release.title` et `Release.name` restent **ce que la source publie**, jamais
   le titre cherché : ils entrent dans l'identité de l'édition, et les recopier
   créerait un GUID par langue.
4. Retirer toute langue codée en dur (`fr-FR`, listes de titres triées à la
   main) ; `query.language` donne la langue effective, `query.media.localized`,
   `original_title`, `english_title` et `titles_by_preference()` les titres.
5. Si le plugin a son propre cache, y mettre `query.search_title` et
   `query.language`.
6. Tests de compatibilité : avec un faux site, vérifier la requête émise pour
   `search_title` en `fr-FR` puis en `en-US`, qu'une même édition garde le même
   identifiant, qu'un 403 lève au lieu de rendre une liste vide, et que l'ancien
   comportement reste quand `search_title` est `None`.

Comme toute mise à jour d'un plugin, cela renouvelle les releases de ce
fournisseur (nouveaux GUID) : à faire sans téléchargement en attente. Activer
`search_titles` sur `remote_http` ne les renouvelle pas.

Une image antérieure à la 0.4.0 refuse un manifeste qui déclare `search_titles` :
remettre l'ancien plugin en même temps que l'ancienne image.
