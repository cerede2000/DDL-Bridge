# Préqualification de métadonnées — chantier SDK 1.2

**Statut : socle expérimental à intégrer avec Claude, pas une livraison
installable ni un contrat activé.** Base moteur 0.5.0, SDK 1.1,
`a62db2cad7f3eab84ed77e26a124426ee82f263b`. Cette branche de travail
annonce le SDK 1.2 pour tester la compatibilité des symboles ; ni la version
du paquet ni une image Docker ne sont publiées.

## 1. Constats vérifiés et portée

- Le kit de migration fourni par l'utilisateur contient le plugin Recherche
  DDL 0.5.3 (commit déclaré `9dd7aa5a4fe10688668022483c9bc9e98d1410f0`).
  L'empreinte de l'archive interne et ses SHA256SUMS ont été vérifiés. Sa
  révision SDK de référence est 0.4.0/1.1 (`f00a590`), pas la 0.5.0.
  Ni l'archive privée, ni sa configuration, ni les liens du lab ne sont
  ajoutés au dépôt.
- Les deux moteurs de sources du plugin qualifient des références avant
  publication dans search ; trois sources additionnelles héritent du même
  moteur. Le plugin possède encore ses clients amont, la lecture de secrets,
  la gestion des sessions et des références éphémères. Déplacer uniquement
  la logique tardive de resolve ne peut donc pas rétablir les éditions
  éliminées en recherche.
- Le manifeste 1.1 déclare search/details/links/resolve ; des origines sont
  également déduites de la configuration. Les permissions locales d'un
  plugin ne doivent pas devenir des permissions de compte ou d'origines
  amont. L'archive est une référence d'analyse, pas du code à importer.
- La recette privée rapporte 41 occurrences, 33 références distinctes,
  32 refus et une édition qualifiée, suivie d'une unique tâche. Cela ne
  démontre ni l'import Arr ni la validation de toutes les autres éditions.
  La recette réelle est close ; aucun rejeu.
- La PR 0.6.0 #3 était encore ouverte lors de la préparation. La révision
  de départ est main, et non la branche en cours de Claude. Les changements
  sur le renderer, Stream, AUD-01 et la remise ne sont pas repris ici.

## 2. Interfaces du **prototype**, présentes dans cette branche

Imports publics :

```python
from ddl_bridge.sdk import (
    SDK_VERSION,
    DebridInspector,
    DebridSource,
    Inspection,
    InspectionFile,
    InspectionIntent,
    InspectionState,
    ProviderContext,
)
```

`ProviderContext(provider_id, config, http, logger, renderer=None, debrid=None)`
préserve ses quatre et cinq arguments positionnels existants.

`DebridInspector.inspect(source: DebridSource, *, intent: InspectionIntent)
-> Inspection` est asynchrone. `InspectionIntent` vaut `search` ou `grab`.
Le noyau détermine effectivement l'intention, le compte et le profil ; l'appelant
ne sélectionne pas un compte et ne peut pas changer l'intention d'une session.

`DebridSource` : `release_ref: str`, `origin_ref: str`,
`kind: Literal["standard", "redirector"] = "standard"`, `url: str`,
`package: str = ""`, `part: int | None = None`,
`parts_total: int | None = None`. Les parties sont bornées et cohérentes.
La classification redirector ne confère **aucun droit de résolution**.
L'URL est privée, exclue du repr et de la sérialisation Pydantic ordinaire.
Ce modèle vérifie la syntaxe HTTPS, pas la destination réseau. Ne jamais
journaliser l'objet source, ses références, ses erreurs de validation brutes,
ni le contenu des fichiers. Utiliser uniquement des erreurs normalisées
(`ValidationError.errors(include_input=False, include_context=False)` si
nécessaire, sans refléter les noms de champs arbitraires).

`InspectionFile` : `opaque_id: str`, `filename: str`,
`size: int | None`, `available: bool`. Les noms sont des basenames,
les tailles strictement positives si connues ; l'ID n'est jamais un jeton
de remise. Il est lié à une décision privée du noyau, non à une URL ou un
secret. Le résultat ne comporte ni corps distant, ni clé, ni URL ni compte.

`Inspection` : `state: InspectionState`, `files: tuple[InspectionFile, ...]`
(max. 32), `expires_at: int | None` (epoch UTC), `http_status: int | None`,
`retry_after: float | None` (secondes, 0 à 86400).
Le succès exige une échéance, au moins un fichier disponible et aucun ID
en doublon. Le résultat est immuable ; les échecs n'ont pas de fichier.

| État | Sens |
|---|---|
| ready | Métadonnées vérifiées dans la portée actuelle ; pas une permission durable |
| disabled / denied | Service non configuré / opération hors politique |
| unsupported_host / not_found | Refus de prise en charge / référence non trouvée |
| ambiguous | Fichier ou édition non déterminable |
| authentication_required / human_verification | Action officielle nécessaire ; aucune automatisation |
| rate_limited | Suspendre les appels concernés selon retry_after |
| unavailable / timeout / invalid_response | Erreur amont ou structure incohérente ; pas de résultat vide durable |
| expired | Portée ou métadonnées expirées |
| budget_exhausted | Limite de l'opération atteinte |

Un nom et une taille concordants ne suffisent pas à certifier l'identité
métier. Vérifier type, édition source, épisode, langue, qualité, parties,
et refuser les conflits. Le modèle ne met pas en œuvre cette vérification.

Manifeste proposé (nouvelle capacité rejetée par le registre 1.1) :

```yaml
sdk_version: "1.2"
id: example_inspection
name: Example inspection
version: "1.0.0"
entrypoint: provider:Example
capabilities: [search, links, debrid_inspection]
domains: [catalog.example]
```

Le manifeste seul ne donne **aucune** autorisation. Le vrai registre
laisse toujours `context.debrid is None` à ce stade. Ne pas modifier
providers.yaml ni verser de secret dans config d'un plugin pour activer
un service qui n'est pas encore raccordé. Le registre conserve la
vérification trusted et les anciennes empreintes ; les manifests 1.0 et
1.1 valides restent acceptés. Versions malformées et mineures futures
refusées (correction AUD-05 à rapprocher du travail de Claude).

### Exemple, dans un plugin de test exclusivement

```python
from ddl_bridge.sdk import DebridSource, Provider, Release, SearchOutcome


class Example(Provider):
    async def search(self, query):
        release = Release(
            ref="edition-1", name="Fixture 2025", title="Fixture", type="movie", year=2025
        )
        inspector = self.context.debrid
        if inspector is None:
            return SearchOutcome(status="partial")
        result = await inspector.inspect(
            DebridSource(
                release_ref=release.ref,
                origin_ref="mirror-1",
                url="https://catalog.example/metadata/1",
                kind="standard",
            ),
            intent="search",
        )
        if result.state != "ready" or len(result.files) != 1:
            return SearchOutcome(status="partial")
        # In a real plugin, validate the edition against the catalog first.
        item = result.files[0]
        if not item.available or item.filename != "test-video.mp4":
            return SearchOutcome(status="partial")
        release.size = item.size
        return [release]

    async def get_links(self, release):
        # No delivery capability exists in this prototype.
        return []
```

Le test du moteur réel injecte une façade fixe dans le registre synthétique,
puis ouvre une portée de recherche par InspectionBinding.use. Le raccordement
aux parcours, comptes et profils réels reste à effectuer. L'exemple ne doit pas servir
à activer un téléchargement ou une référence intermédiaire qui n'est
pas autorisée. Un plugin direct continue de retourner ses candidats
ordinaires sans utiliser cette interface.

## 3. Brique privée réellement implémentée

`integrations/debrid_inspection.py::InspectionSession` :
- demande un authorizer, un backend de métadonnées et un prédicat is_current
  fournis par le noyau ; aucun de ces trois callbacks n'est public.
- une intention, un budget, une échéance monotone et une concurrence
  bornés ; attente de file incluse dans le délai. Pas de nouvelle tentative
  automatique ; un 429 bloque les appels non commencés dans cette session.
- single-flight des requêtes identiques (édition + miroir + source +
  conditionnement) ; mémoire limitée au nombre d'appels de cette opération.
  Les 41 occurrences synthétiques / 33 références sont testées. Un résultat
  positif n'est conservé que pendant cette opération et avant son échéance.
  Les refus ne deviennent pas des résultats négatifs persistants.
- révocation, annulation du dernier demandeur ou fermeture de la session :
  annulation des tâches de fond ; annuler un demandeur ne tue pas une
  inspection partagée avec un autre. Le backend doit être coopératif.
- revalidation des DTO de sortie, résultats incohérents refusés, exception
  inattendue convertie en état sans texte amont ni log de secret.

`InspectionBinding` sépare l'interface inspect du contrôle use interne.
La façade est stable par instance, avec un ContextVar par instance ; les
requêtes concurrentes ont des sessions distinctes. Les tâches enfants qui
héritent de la portée ne peuvent plus l'utiliser après sa fermeture. La
session n'est ni réentrante ni réutilisable. Les tests couvrent ces deux
cas. Cette façade n'est pas injectée par défaut en production.

Le prédicat doit devenir faux dès un changement d'instance, de compte,
de génération de secret, de profil, d'autorisation ou d'opération. Les
callbacks et la session sont internes au noyau ; le plugin ne reçoit que
la façade du protocole. Les restrictions de concurrence et de Retry-After
ci-dessus sont **par opération**, non un quota global de compte. Prévoir
le contrôleur partagé de compte avant d'activer des services réseau.
Cette brique n'est pas un firewall ni une sandbox Python.

## 4. Points d'intégration bloquants pour Claude

| Sujet | État du noyau sur la base | Décision nécessaire |
|---|---|---|
| Contexte | Registry._build crée un ProviderContext pour toute l'instance | Raccorder InspectionBinding (façade stable, ContextVar) à une instance autorisée ; ouvrir la portée au bon compte/profil ; ne pas muter le contexte partagé par requête |
| Recherche | SearchEngine._ask borne l'appel ; provider_results est partagé | Allouer un budget de préqualification inclus dans l'appel, conserver le résultat partiel et le motif typé |
| Cache | provider_cache.provider_key ne contient pas le profil ; le filtrage arrive après | Si les constats sont dépendants du compte/profil, séparer explicitement la clé, les vols concurrents et les générations ; ne pas changer les IDs, GUID ni l'identité d'une release |
| Débrideur | configuration RDT statique sur 0.5.0 | Raccorder AUD-01 : mode natif si API disponible, mode compatible sur RDT existant ; aucune clé RDT de débrideur extraite, aucun débrideur supposé, aucun repli implicite |
| Qualification | Resolver.candidates / Resolver.qualify | Définir la représentation déclarative des références intermédiaires ; ne jamais les traiter comme lien d'hébergeur par défaut ; mêmes règles que le parcours SDK |
| Livraison | Services.links_for requalifie puis one_package_per_hoster ; DeliveryService gère la remise durable | Sélectionner un seul miroir dans le pilote, sans casser les paquets multiparties ; ne jamais envoyer une seconde fois après état incertain ; réconcilier la tâche RDT |
| Stream | Sortie Stremio indépendante de RDT | Partager uniquement un éventuel contrat de métadonnées ; aucune création de tâche RDT depuis Stream, ni clé ou politique Stream réutilisée automatiquement pour Download |
| Reload et sécurité | registre, ConfigGate, SafeHttp / HostPolicy | Révoquer les sessions avec la génération ; vérifier autorisation, origine et destination par les contrôles réellement garantis. Pas de rendu pour une vérification humaine ou un lien privé. Aucun accès non autorisé à un catalogue/service |
| Diagnostics | SearchOutcome partial, OperationSignal ou InteractionSignal | État et délai normalisés, sans secret. Étendre avec le minimum compatible pour les sous-sources partielles ; éviter que le blocage local fasse disparaître les autres groupes |
| Plugins | SDK 1.0/1.1 en production | Pas de migration forcée ; une opération = un propriétaire. L'agent plugins remplacera son code lorsqu'un contrat SDK 1.2 réellement activé et versionné sera livré |

Séparer l'inventaire des capacités hoster/RDT, la qualification optionnelle
de métadonnées pour un compte officiellement autorisé, et la remise. Ne
pas confondre présence dans la liste des hôtes et disponibilité du
compte/du fichier. Les appels officiels d'un adaptateur nécessitent une
validation préalable du contrat officiel et de la politique réseau. Aucune
automatisation de contrôle d'accès, CAPTCHA, export ou reprise de jetons
n'est introduite, ni prévue comme repli.

## 5. Recette et passage de relais

Tests synthétiques :

```bash
uv run pytest -q -n 0 tests/test_debrid_inspection.py tests/test_providers.py \
  tests/test_sdk_renderer.py tests/test_language.py
uv run ruff check .
uv run ruff format --check .
uv run mypy src
```

Le test de recherche utilise le registre réel et montre que la taille
qualifiée avant publication peut être filtrée ; les plugins legacy et
les empreintes historiques restent couverts. Les doubles n'ont pas
d'identifiant réel. Aucun vrai AD/RD/RDT, aucun Stream et aucun jeu de
liens du lab n'est exécuté.

Avant fusion : comparer au HEAD de Claude, arbitrer le chevauchement
AUD-05, finaliser le binding au profil et compte et le cache, intégrer
un adaptateur autorisé, la qualification déclarative et les diagnostics.
Vérifier ensuite les tests de livraison (miroir concurrent, reprise,
réponse perdue, catégorie, aucune nouvelle tâche après état incertain),
la séparation Stream, les refus d'autorisations et le retour arrière.
Ne publier ni SDK 1.2 comme opérationnel, ni nouveau package `:test`,
avant la validation complète et accord explicite. Aucun changement de
stockage ni de configuration n'est nécessaire pour retirer ce socle.
