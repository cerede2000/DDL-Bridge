# Fournisseurs

`config/providers.yaml` liste des **instances**. Chacune a un `id`, un `type`,
et `enabled: true` pour être active. Champs communs :

| Champ | Rôle |
|---|---|
| `private_hosts` | noms ou IP privés que cette instance a le droit de joindre |
| `domains` | domaines publics ajoutés à ceux du manifeste |
| `timeout_seconds` | délai propre (60 s au plus) |
| `allow_render` | autorise le navigateur optionnel pour ses pages |
| `config` | réglages propres au type |

Sans `private_hosts`, toute adresse privée, locale ou de métadonnées cloud est
refusée. `ddl-bridge check` signale les instances non chargées.

## Identité d'une édition

Une édition est désignée par sa référence **et** par ses champs d'édition :
type, titre, nom, année, saison, épisodes, résolution, source, codecs, HDR,
langues et groupe (`edition_key` dans `ddl_bridge.sdk`). Règles :

- `get_links` ne renvoie que les liens de l'édition reçue, jamais ceux d'une
  autre édition de la même référence ;
- la référence suit le contenu, pas sa position dans une liste ;
- deux choses annoncées sous la même identité sont refusées toutes les deux ;
- un lien dont le nom de fichier contredit l'édition (résolution, codec,
  saison, épisode, groupe, VFQ/VFF, identifiant IMDb ou TMDB) est écarté ;
- un nom qui porte un autre titre et au moins un indice de release (année,
  définition, source, codec, langue, saison) est écarté ;
- une URL illisible ou contenant un retour à la ligne est ignorée.

Un nom de fichier opaque (`?abc123`, `AutreFilm.mkv` sans aucun indice) ne
permet aucune vérification : là, seul le fournisseur garantit la
correspondance. Ce que le nom de la release dit lui-même n'est jamais compté
comme une contradiction.

### Titres traduits

Le titre d'un fichier est comparé au titre de la release, à celui écrit dans son
nom, aux `aliases` de la release et aux titres connus par l'identifiant IMDb ou
TMDB. Sont ignorés : articles, mentions d'édition (« Extended », « Vol. »,
« Partie »…), chiffres romains et ordinaux courants, traits d'union, élisions et
publicité de site. Pour un film, un sous-titre ajouté ou omis n'est admis que si
l'année concorde ; un numéro de suite ne l'est jamais. Pour une série, le titre
doit être le même, à une année ou un pays final près (`NCIS` n'est pas
`NCIS: Los Angeles`). Donnez `imdb_id` ou `aliases` quand le fichier porte un
autre titre que la page : sans cela il est refusé.

### Un fichier remplacé sous la même référence

La taille vue la première fois fait foi. Une release est retirée quand :

- la source annonce une taille qui s'écarte de plus de 5 % ;
- un lien change de taille de plus de 5 % au même endroit (même hébergeur, même
  `package`, même épisode, même partie) ;
- pour un film ou un épisode seul, la somme d'un conditionnement complet
  s'écarte de plus de 12 % de la taille annoncée (la marge couvre Go contre Gio).
  S'il reste un autre conditionnement conforme, seul l'intrus est écarté ;
- pour un média direct, la sonde d'un fichier de même `filename` change de taille.

La release retirée ne mène plus nulle part (`fichier_substitue`) et une nouvelle
recherche en propose une autre. Une URL renouvelée ou un miroir de même taille ne
changent rien. Ce qui ne peut pas être apparié sans doute (deux miroirs d'un même
hébergeur sans `package` ni nom) n'est pas comparé. **Sans aucune taille, un
remplacement ne se voit que par le nom du fichier** : déclarez `size`.

### Liens temporaires

`expires_at` borne le verdict mis en cache : l'avancer le fait recalculer. Un
lien `/play` signe le fichier (`filename` ou nom porté par l'URL, `part`,
épisode) : après renouvellement, seul ce fichier est servi. Donnez `filename` et
gardez-le d'une URL à l'autre.

La méthode `details(release)` d'un plugin doit renvoyer la release telle que la
source la décrit maintenant : le bridge l'appelle avant de demander les liens.

Entre deux sources, des versions ne servent de miroirs que si leurs tailles,
quand elles sont connues, diffèrent de moins de 5 %.

## Catalogue JSON (`json_catalog`)

`config: {path: /config/catalogue.json}` ou `{url: https://…}`.

```json
{
  "version": 1,
  "releases": [
    {
      "id": "page-42-1080p",
      "name": "Titre.2024.MULTi.VFF.1080p.WEB-DL.x264-GRP",
      "title": "Titre",
      "year": 2024,
      "imdb_id": "tt0000000",
      "size": "4.2 GB",
      "published": "2026-12-01T12:00:00+00:00",
      "links": [
        {"url": "https://1fichier.com/?abc", "package": "1fichier"},
        {"url": "https://fichiers.exemple.org/titre.mkv", "package": "direct"}
      ]
    }
  ]
}
```

Seuls `id`, `name` et `links` sont obligatoires ; le reste est lu dans le nom.
Ajoutez `season` et `episodes` pour les séries si le nom ne les porte pas, et
au besoin `languages`, `resolution`, `source`, `video_codec`, `audio_codec`,
`hdr`, `group`, `aliases` (liste d'autres titres).

Les liens d'un même `package` forment un conditionnement. Pour une archive en
plusieurs parties, donnez `part` et `parts_total` : une partie manquante écarte
tout le conditionnement. Autres champs d'un lien : `filename`, `size`,
`headers`, `expires_at`, `needs_render`.

Les hébergeurs de `RDT_SUPPORTED_HOSTERS` alimentent Newznab (Arr). Les liens
HTTP ou HLS directs ne servent qu'à la lecture Stremio.

## Serveur de fichiers (`http_index`)

```yaml
config:
  base_url: https://fichiers.exemple.org/films/
  mode: autoindex        # ou webdav
  username: bridge       # facultatif
  password_file: /config/secrets/serveur
```

Le parcours reste sous `base_url` (profondeur 3, 100 dossiers, 5 000 fichiers).
Les fichiers vidéo sont identifiés par leur nom.

## Internet Archive (`internet_archive`)

Ne retient que les éléments sous licence libre (`require_open_license: true`),
d'une collection listée (`collections`) ou nommés (`identifiers`). Films
seulement.

## Fournisseur HTTP isolé (`remote_http`)

Pour du code tiers que vous ne voulez pas exécuter dans le bridge : il tourne
dans son propre conteneur et expose trois routes JSON.

| Route | Corps | Réponse |
|---|---|---|
| `POST /v1/search` | `SearchQuery` | `{"releases": [Release]}` |
| `POST /v1/recent` | `{"limit": n}` | `{"releases": [Release]}` |
| `POST /v1/links` | `Release` | `{"candidates": [Candidate]}` |

Les modèles sont dans `src/ddl_bridge/sdk/contracts.py`. `/v1/links` reçoit la
`Release` entière et doit filtrer sur tous ses champs d'édition, pas seulement
sur `ref`. `token_file` ajoute un en-tête `Authorization: Bearer`.

## Plugin Python externe

Copier le dossier dans `/config/providers/<type>/` avec son `manifest.yaml`,
puis déclarer l'instance avec `trusted: true`. Exemple complet :
[`examples/providers/example_catalog`](../examples/providers/example_catalog).

**Un plugin importé est du code de confiance, pas un bac à sable** : relisez-le.
Aucune dépendance n'est installée automatiquement.

## Profils de filtrage

`config/profiles.yaml` : `require_french_audio`, `languages`, `resolutions`,
`providers`, `max_size_gb`. Le profil `arr`, s'il existe, s'applique à Newznab.
Chaque jeton Stremio porte un profil (`ddl-bridge token add <profil>`).
