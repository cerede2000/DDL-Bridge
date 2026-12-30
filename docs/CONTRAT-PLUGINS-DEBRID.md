# Contrat SDK 1.2 — préqualification par les débrideurs

> **Contrat de préqualification, SDK 1.2 (inchangé en 0.8.0).** Le client
> AllDebrid est commun au Stream et à la préqualification ; la remise Stream est
> décrite dans [STREAM.md](STREAM.md).

À remettre au développeur d'un plugin. Le noyau lit les pages intermédiaires et
vérifie les fichiers par l'API officielle d'AllDebrid. **Un plugin n'embarque
aucun client de débrideur, ne lit aucune clé et ne crée aucune tâche.**

Exemples exécutables : [`examples/providers/example_debrid`](../examples/providers/example_debrid)
(SDK 1.2) et [`examples/providers/example_catalog`](../examples/providers/example_catalog)
(liens directs, SDK 1.0, inchangé). Essais de contrat :
`ddl_bridge.testing.debrid_contract`. Recette de bout en bout sur doubles :
`tests/test_debrid_wiring.py`.

## 1. Ce que fait chacun

| Composant | À sa charge | Jamais |
|---|---|---|
| Plugin | recherche, fiche, édition, liens publics de la source, regroupement des parties, relecture avant remise | clé ou client de débrideur, adresse de débrideur, tâche RDT, catégorie |
| Noyau | compte, clé, domaines autorisés, quotas, cache, choix du fichier, taille, remise idempotente, diagnostics | sélecteurs HTML de sites, déblocage d'un fichier pour le télécharger à la place de RDT |
| RDT Client | débridage final avec son compte, téléchargement | lecture de la page intermédiaire |

Seules deux opérations sont appelées pour le téléchargement :
`POST /v4/link/redirector` puis `POST /v4/link/infos`
([documentation AllDebrid](https://docs.alldebrid.com/)). Aucun déblocage, aucun
repli sur Real-Debrid. Le service est **désactivé par défaut**.

## 2. Imports et signatures

```python
from ddl_bridge.sdk import (
    SDK_VERSION,  # "1.2"
    Candidate,  # nouveau champ : kind="standard" | "redirector"
    DebridInspector,  # protocole de context.debrid
    DebridSource,
    Inspection,
    InspectionFile,
    InspectionIntent,  # "search" | "grab"
    InspectionState,
    ProviderContext,  # nouveau champ, en dernier : debrid
)
```

```python
ProviderContext(provider_id, config, http, logger, renderer=None, debrid=None)


class DebridInspector(Protocol):
    async def inspect(self, source: DebridSource, *, intent: InspectionIntent) -> Inspection: ...
```

| Modèle | Champs |
|---|---|
| `Candidate` | champs existants, plus `kind` (`"standard"` par défaut) |
| `DebridSource` | `release_ref` (1-512), `origin_ref` (1-512), `kind`, `url` (https, ≤4096), `package` (≤256), `part`, `parts_total` (1-1000, ensemble, avec `package`) |
| `InspectionFile` | `opaque_id`, `filename` (nom seul), `size` (>0 ou `None`), `available` |
| `Inspection` | `state`, `files` (≤32), `expires_at` (epoch), `http_status`, `retry_after` (0-86400 s) |

Les modèles sont stricts et figés ; `url` est exclue de `repr` et de la
sérialisation. `opaque_id` n'autorise rien.

### États

| État | Sens | La release |
|---|---|---|
| `ready` | fichiers disponibles, jusqu'à `expires_at` | publiable après contrôle de l'édition |
| `not_found`, `unsupported_host`, `ambiguous`, `denied` | ce miroir ne sert pas | peut être écartée si tous les miroirs sont dans ce cas |
| `rate_limited` | attendre `retry_after` | **à conserver** |
| `authentication_required` | compte refusé | **à conserver** ; l'administrateur agit |
| `human_verification` | action officielle nécessaire, jamais automatisée | **à conserver** |
| `disabled` | service ou instance non autorisés | **à conserver** |
| `unavailable`, `timeout`, `invalid_response`, `expired`, `budget_exhausted` | impossible à vérifier maintenant | **à conserver** |

Un échec de vérification n'est jamais un résultat vide : le noyau marque la
recherche partielle (`resultat_partiel`) et la garde peu de temps.

## 3. Deux parcours, un seul service

### A. Déclaratif (à préférer)

`get_links` rend un candidat par miroir. Une page intermédiaire porte
`kind="redirector"` ; elle n'est ni suivie ni rendue.

```python
async def get_links(self, release):
    entry = self._entries().get(release.ref)  # relire la source
    if entry is None or edition_key(self._release(entry)) != edition_key(release):
        return []
    return [
        Candidate(url=m.url, kind=m.kind, package=m.package, part=m.part, parts_total=m.parts_total)
        for m in entry.mirrors
    ]
```

Le noyau lit la page, écarte les extraits (« sample ») et les autres éditions,
exige **un seul** fichier correspondant (`Candidate.filename` le désigne si la
page en cache plusieurs), compare la taille à celle vue en premier, publie la
taille à Sonarr/Radarr, puis remet à RDT le lien virtuel du débrideur. Une page
qui mène à plusieurs fichiers de la même édition est refusée (`fichier_ambigu`).

Un paquet en plusieurs parties garde `package`, `part`, `parts_total` sur chaque
candidat : un candidat par partie, une page par partie.

### B. Préqualification avant publication

Quand le plugin doit écarter des éditions ou connaître la taille **avant** le
classement (limites de taille d'un profil), il consulte `context.debrid` depuis
`search` :

```python
debrid = self.context.debrid
if debrid is None:  # noyau sans le service, ou instance non autorisée
    return releases
result = await debrid.inspect(
    DebridSource(release_ref=release.ref, origin_ref=mirror_id, kind="redirector", url=page_url),
    intent="search",
)
```

Règles :

* consulter seulement depuis `search` / `resume_search` (ou `recent`), avec
  `intent="search"`. Dans `get_links` et `resolve`, laisser faire le noyau : une
  intention qui ne correspond pas à l'opération répond `denied` ;
* vérifier l'édition soi-même (`contradiction(release, file.filename)`) ;
* ne retirer une release que sur un refus définitif de tous ses miroirs ;
* ne pas relancer : les demandes identiques sont regroupées, `Retry-After` et le
  refus d'un compte sont appliqués par le noyau à toutes les instances ;
* l'annulation se propage ; ne pas l'attraper ;
* le budget d'une opération est `DEBRID_INSPECTION_MAX_PER_SEARCH` consultations
  et le délai de la source.

La préqualification est un constat, pas une permission : le noyau reprend
`get_links` puis refait ses contrôles avant toute remise.

## 4. Manifeste et configuration

```yaml
# manifest.yaml
sdk_version: "1.2"
capabilities: [search, links, debrid_inspection]
```

```yaml
# providers.yaml (côté installation)
providers:
  - id: ma_source
    type: ma_source
    enabled: true
    trusted: true                      # code tiers relu
    allow_debrid_inspection: true      # sans cela : context.debrid est None
    debrid_inspection_hosts:           # pages intermédiaires admises (et sous-domaines)
      - pages.example.org
    config: {}
```

```yaml
environment:
  DEBRID_INSPECTION_ENABLED: "true"
  DEBRID_INSPECTION_ALLDEBRID_API_KEY_FILE: /run/secrets/inspection_alldebrid_api_key
  # DEBRID_INSPECTION_MAX_PER_SEARCH: "64"    # 4 à 1000
  # DEBRID_INSPECTION_CACHE_SECONDS: "900"    # 60 à 3600, en mémoire seulement
```

Il faut les trois : le service activé avec sa clé, la capacité au manifeste,
l'autorisation sur l'instance. La clé est propre à ce service, jamais lue dans
RDT Client. Elle peut être la même que celle du Stream : les deux partagent
alors les limites du compte. Avec deux clés différentes, un lien virtuel obtenu
par la préqualification n'est pas proposé au Stream. Un profil peut
renoncer (`debrid_inspection: false`, [PROFILES.md](PROFILES.md)). Une page hors
`debrid_inspection_hosts` n'est jamais demandée ; un lien `standard` est admis
s'il est d'un hébergeur connu de la livraison ou d'un domaine désigné.

La remise n'a lieu que si RDT Client utilise AllDebrid, lu chez lui ou déclaré
par `RDT_DEBRID_PROVIDER` : un lien virtuel n'a de sens que chez ce débrideur
(`debrideur_incompatible` sinon, `debrideur_inconnu` si rien ne l'établit).

Il faut aussi que ce soit **le même compte**. Le bridge compare le nom de compte
de la clé de préqualification à celui que RDT annonce
(`GET /Api/Settings/Profile`) :

| Constat | Remise d'un lien virtuel |
|---|---|
| mêmes noms | oui |
| noms différents | non : `compte_debrideur_different` |
| l'un des deux illisible | non, pour l'instant : `compte_debrideur_non_verifie` |

Si RDT n'annonce pas le compte, vérifier soi-même que la clé est la sienne puis
poser `DEBRID_INSPECTION_SAME_ACCOUNT_AS_RDT=true`. La déclaration remplace la
comparaison. Non vérifié sur un vrai RDT Client.

## 5. Migrer un plugin 1.1 vers 1.2

Rien n'est obligatoire : les plugins 1.0 et 1.1 se chargent et fonctionnent sans
changement, avec les mêmes empreintes et le même cache. Pour migrer :

1. `sdk_version: "1.2"` et la capacité `debrid_inspection`.
2. Remplacer les appels au débrideur par des candidats `kind="redirector"` ;
   garder `ref` stable et sans adresse.
3. Si la recherche filtrait sur la disponibilité ou la taille, appeler
   `context.debrid.inspect` au même endroit.
4. Supprimer le client de débrideur, la lecture de la clé et les caches de liens
   obtenus. Une opération a un seul propriétaire : pas de double appel.
5. Côté installation : retirer la clé des réglages du plugin, poser les réglages
   de la partie 4. Garder l'ancienne clé si d'autres instances l'utilisent.

Un noyau sans ce service (0.5.0, et les candidates 0.7.0 antérieures) refuse un manifeste qui déclare
`debrid_inspection` (« capacités inconnues ») : le plugin n'est pas chargé à
moitié. Pour revenir en arrière, réinstaller l'ancien plugin ; les tâches déjà
remises à RDT ne sont pas rejouées.

## 6. Essayer sans rien créer

Dans le dépôt du plugin, sans réseau ni clé :

```python
from ddl_bridge.testing.debrid_contract import ScriptedInspector, check_provider, inspection

assert await check_provider(provider, SearchQuery(text="Mon titre")) == []
provider.context.debrid = ScriptedInspector(default=inspection("rate_limited"))
```

`example_inspections()` donne un constat sérialisable par état.

Sur une installation, avec la vraie clé, sans base, sans RDT et sans
déblocage :

```bash
docker compose exec ddl-bridge \
  python -m ddl_bridge inspect-check --provider ma_source --query "Titre" --season 1
```

La sortie donne les releases, les états et les tailles, aucune adresse.

## 7. Confiance, secrets, limites

* Un plugin Python est du code de confiance chargé dans le même processus : la
  façade évite qu'il manipule la clé, elle n'isole pas d'un code hostile. Garder
  `trusted` réservé au code relu.
* Les liens virtuels et les constats restent en mémoire : ni base, ni journal, ni
  console, ni NZB. Après un redémarrage, la remise redemande la page.
* Les constats sont propres à l'instance, à sa configuration, à la clé et au
  profil.
* Seul AllDebrid sait lire les pages intermédiaires.
* AllDebrid ne documente pas la durée de vie d'un lien virtuel, ni son usage par
  un autre compte : le bridge ne le présume jamais (partie 4). Utiliser le même
  compte pour cette clé, RDT Client et le Stream. Non vérifié en réel.
* Les limites de taille d'un profil s'appliquent aux tailles connues avant la
  vérification : avec le parcours A seul, régler `unknown.size` sur `keep` ou
  utiliser le parcours B.
