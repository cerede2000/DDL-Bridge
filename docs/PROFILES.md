# Profils de filtrage et de classement

Les profils de la cible distinguent les décisions Download et Stream,
voir [ARCHITECTURE.md](ARCHITECTURE.md). Les métadonnées neutres peuvent
être partagées, pas les droits ou résultats dépendant du compte, de la
politique ou de l'usage. La remise privée AIOStreams ne dépend d'aucun
proxy côté Bridge. Les champs réellement livrés seront documentés à
l'intégration ; cette branche documentaire n'ajoute pas de configuration
opérationnelle.

`/config/profiles.yaml`. Exemple complet et commenté :
[`examples/profiles.complete.yaml`](../examples/profiles.complete.yaml).

## Quel profil s'applique

- **Sonarr / Radarr (Newznab)** : le profil `arr` s'il existe, sinon `default`.
- **Stremio** : le profil porté par le jeton (`ddl-bridge token add <profil>`).
- **Films / séries** : si `<profil>-movie` ou `<profil>-series` existe, il
  remplace `<profil>` pour ce type. Il ne s'en inspire pas : écrire tous ses
  critères. Les jetons et les liens gardent le nom du profil de base.

Une configuration antérieure garde exactement le même comportement : tout ce qui
suit est facultatif.

## Filtres

| Clé | Effet |
|---|---|
| `require_french_audio` | Exige VF, VFF, VFQ, VFI, TRUEFRENCH ou FRENCH (MULTI seul ne suffit pas). |
| `languages`, `resolutions`, `providers` | Listes autorisées, comparées telles quelles. |
| `min_size_gb`, `max_size_gb` | Bornes de taille (0 : aucune). |
| `video_codecs`, `excluded_video_codecs` | `x265`, `x264`, `AV1`, `XviD` (alias `hevc`, `h264`…). |
| `audio_codecs`, `excluded_audio_codecs` | `TrueHD`, `DTS-X`, `DTS-HD`, `DTS`, `EAC3`, `AC3`, `AAC`, `FLAC`, `OPUS`, `LPCM`, `MP3`, `Atmos`. Un format exclu n'écarte que s'il ne reste aucune autre piste ; `Atmos` exclu écarte dès qu'il est annoncé. |
| `sources`, `excluded_sources` | `REMUX`, `BluRay`, `WEB-DL`, `HDLight`, `WEBRip`, `HDTV`, `DVDRip`, `HDCAM`… |
| `hdr`, `excluded_hdr` | `DV`, `HDR10+`, `HDR10`, `HLG`, `SDR` ; `HDR` désigne toute la famille, Dolby Vision compris. Autorisé : un format suffit. Exclu : sa présence suffit. |
| `exclude_packs` | Écarte les saisons entières. |
| `exclude_cam` | Écarte CAM, TS, TC, screener, workprint, R5. |
| `playback_headers` | `true` par défaut. `false` : aucune source qui exige un en-tête de lecture n'est proposée à ce profil. |
| `debrid_inspection` | `true` par défaut. `false` : ce profil ne consulte jamais le débrideur, et les versions qui l'exigent ne sont pas proposées ([contrat](CONTRAT-PLUGINS-DEBRID.md)). |

### Informations absentes

`unknown` dit que faire quand un critère demandé n'est pas annoncé : `keep` ou
`reject`, pour tous (`unknown: reject`) ou par critère
(`unknown: {hdr: reject}`). Critères : `resolution`, `language`, `source`,
`video_codec`, `audio_codec`, `hdr`, `size`. Par défaut, `resolution` et
`language` écartent (comportement historique), les autres gardent. Rien n'est
deviné : une release sans HDR annoncé n'est pas supposée SDR.

## Classement

`sort` liste les critères, dans l'ordre : `language`, `resolution`, `source`,
`video_codec`, `audio_codec`, `hdr`, `provider`, `size_desc`, `size_asc`,
`score`. Sans `sort`, les critères sont ceux dont un ordre est donné
(`language_order`, `resolution_order`, `source_order`, `video_codec_order`,
`audio_codec_order`, `hdr_order`, `provider_priority`). Une valeur non listée
passe après la liste ; `unknown` place les informations absentes. Les égalités
suivent l'ordre historique (résolution, source, taille), puis l'identifiant :
l'ordre est le même d'une page Newznab à l'autre.

Pour un navigateur, préférer la compatibilité à la qualité :

```yaml
video_codec_order: [x264, unknown, x265, AV1]
hdr_order: [unknown, SDR, HDR10, DV]
sort: [video_codec, hdr, resolution, source]
```

Ce classement ne remplace pas les Custom Formats de Sonarr et Radarr, qui
choisissent parmi les résultats transmis.

## Limites

`max_results` (nombre total) et `max_per_resolution`, 0 : aucune. Elles ne
comptent que les versions réellement utilisables : une version indisponible
laisse sa place à la suivante, dans la limite du budget de vérification.

| Sortie | Ce que la limite compte |
|---|---|
| Newznab, recherche générale, film, série ou épisode | groupes d'éditions, sur l'ensemble de la recherche |
| Newznab, recherche d'une saison | groupes d'éditions, **pour chaque épisode ou pack** |
| Newznab, flux des nouveautés (sans critère) | aucune limite : il sert à découvrir |
| Stremio | flux proposés (miroirs compris) |

Les filtres du profil, eux, s'appliquent partout, flux compris.

### Éditions équivalentes (facultatif)

`equivalent_editions: true` sélectionne avant publication Newznab une édition
compatible selon le classement et les critères stricts décrits dans
[INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md). Aucun changement
d'édition après grab ; désactivé par défaut.

## Vérifier

Le fichier est rechargé à chaud. Un mot inconnu rend le fichier invalide : la
configuration précédente reste active et l'erreur apparaît dans
`/diagnostics.json` et la console. Les rejets sont comptés par fournisseur
(`profil_resolution`, `profil_codec_video`, `profil_hdr_inconnu`, `profil_cam`…).
