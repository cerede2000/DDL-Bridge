# Débrideur et hébergeurs de RDT Client : découverte automatique

Le bridge n'a plus besoin qu'on lui dise quel débrideur RDT Client utilise ni
quels hébergeurs il accepte. Ce relevé ne concerne que le **Download**
(Prowlarr → Sonarr/Radarr → RDT). Le Stream a sa propre configuration
(`docs/STREAM.md`).

## Deux modes

| Mode | Quand | Source |
|---|---|---|
| `native` | RDT Client expose `GET /Api/Capabilities/DirectDownloads` | RDT seul |
| `compatible` | cet endpoint répond **404** | débrideur et version lus dans `GET /Api/Settings/Profile`, hébergeurs dans les listes publiques du débrideur |

Aucune version non publiée de RDT Client n'est requise : le mode compatible
fonctionne avec la 2.0.150 officielle. L'endpoint natif vient de la PR
rogerfar/rdt-client 1097, pas encore publiée (vérifié le 30/12/2026 : PR 1097
et 1100 ouvertes, absentes de la branche principale, 2.0.150) ; le bridge l'utilisera tout seul
quand elle le sera. La clé d'API proposée par la PR 1100 n'est **pas** prise en
charge : le bridge s'authentifie avec `RDT_USERNAME` / `RDT_PASSWORD`, comme
avant.

Seul un 404 confirmé ouvre le mode compatible. Un refus d'accès, une limite, une
panne ou une réponse illisible ne valent jamais « API absente ».

Aucune clé de débrideur n'est lue dans RDT Client. La réponse de `Profile`
contient le nom du compte : seule son empreinte est gardée en mémoire, pour la
comparer à celui de la clé de préqualification
([CONTRAT-PLUGINS-DEBRID.md](CONTRAT-PLUGINS-DEBRID.md)). Ni le nom ni
l'empreinte ne sont écrits ou journalisés. En mode natif, ce profil est lu à
part ; son échec ne change rien aux capacités.

### Quel compte ?

Le code de RDT Client 2.0.150 remplit `userName` avec le nom rendu par
AllDebrid (`/v4/user`). AllDebrid ne documente pas que ce nom soit unique : la
comparaison prouve une **différence** à coup sûr, et l'identité seulement dans
la mesure où deux comptes ne partagent pas un nom.

| Constat (console) | Sens | Lien virtuel remis à RDT |
|---|---|---|
| identique (constaté) | mêmes noms, lus récemment | oui |
| identique (déclaré) | `DEBRID_INSPECTION_SAME_ACCOUNT_AS_RDT=true`, rien n'a été observé | oui |
| différent | noms différents observés ; une déclaration n'y change rien | non |
| constat périmé | lu auparavant, plus confirmé depuis | non (passager) |
| inconnu | RDT ne dit pas son compte | non (passager) |

Le nom lu sur RDT disparaît dès qu'un relevé échoue et au plus tard après deux
périodes de relevé (10 min au moins) ; celui de la clé de préqualification vaut
15 minutes, est relu cinq minutes avant son échéance et s'efface si la clé est
refusée. Les noms ne sont comparés que si le débrideur de RDT est AllDebrid.

Une différence observée reste retenue, redémarrage compris, jusqu'à
l'observation contraire. Si RDT cesse d'annoncer son nom après la correction,
elle se lève de trois façons : changer la clé de préqualification, changer
l'adresse de RDT, ou démarrer avec `RDT_DISCOVERY=off` (la déclaration vaut
alors seule).

## Débrideurs

| Débrideur | Téléchargement de liens depuis RDT | Hébergeurs lus sur |
|---|---|---|
| AllDebrid | 2.0.147 | `api.alldebrid.com/v4/hosts` |
| Real-Debrid | 2.0.147 | API publique Real-Debrid |
| Debrid-Link | 2.0.150 | API publique Debrid-Link |
| TorBox | 2.0.150 | API publique TorBox |
| Premiumize, HIGHWAY | non pris en charge | — |

La forme de la réponse de Debrid-Link n'a pas pu être vérifiée sur le service
réel (le site refuse les robots) : elle est écrite d'après sa documentation et
testée sur un double seulement.

## Diagnostics

Affichés dans la console (`/admin`, page RDT) avec le débrideur, le mode, la
date du relevé et les hébergeurs.

| État | Sens |
|---|---|
| `available` | débrideur et hébergeurs connus |
| `unsupported` | ce débrideur ne sait pas télécharger de liens : aucune remise |
| `discovery_unsupported` | débrideur connu, liste d'hébergeurs indisponible par principe |
| `not_configured`, `authentication_failed`, `access_denied` | RDT signale un compte débrideur refusé (mode natif) |
| `rdt_auth_failed` | RDT refuse l'identifiant ou le mot de passe (401) |
| `rdt_forbidden` | compte accepté mais accès interdit (403) |
| `rate_limited` | 429 : `Retry-After`, ou `retryAtUtc` en mode natif, jamais raccourci |
| `rdt_unreachable` | pas de réponse, ou statut inattendu |
| `invalid_response` | réponse illisible ou champs essentiels absents |
| `expired` | dernier relevé de plus de 6 h : il ne compte plus |
| `unknown` | débrideur inconnu du bridge : rien n'est supposé |

En cas d'échec, le dernier relevé du **même** débrideur reste utilisé (marqué
périmé), sans ce qui dépendait du compte. Un changement de débrideur ou
d'instance efface l'ancien relevé et les verdicts mis en cache.

Rafraîchissement : toutes les 300 s (`RDT_DISCOVERY_SECONDS`), une seule requête
même si plusieurs demandes l'attendent, reprise espacée de 15 s à 15 min après un
échec. L'endpoint natif absent n'est redemandé qu'une fois par heure, ou quand la
version de RDT change.

Un hébergeur que le débrideur déclare indisponible, hors quota ou refusé au
compte bloque la remise de façon **passagère**. Ces informations de compte
n'existent qu'en mode natif.

## Réglages historiques

`RDT_DEBRID_PROVIDER` et `RDT_SUPPORTED_HOSTERS` restent acceptés comme
**secours** : ils ne servent que si le relevé ne dit rien et que vous les avez
écrits vous-même. S'ils nomment un autre débrideur que celui lu sur RDT, ils sont
ignorés.

Migration, sans urgence :

1. mettre à jour le bridge en gardant vos réglages ;
2. vérifier dans la console que le débrideur et le mode sont les bons ;
3. retirer les deux variables.

`RDT_DISCOVERY=off` rend le comportement d'avant (réglages seuls). Ces deux
variables et ce mode seront retirés dans une version ultérieure, annoncée dans le
journal des versions. `RDT_DEFAULT_HOSTERS` et la liste interne des débrideurs
ne s'appliquent plus qu'au mode `off`.
