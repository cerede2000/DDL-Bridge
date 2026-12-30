# Feuille de route

## Lot 1 — tranche verticale
Contrats SDK, analyse de releases, client HTTP sûr, cache SQLite, moteur de
recherche, fournisseur JSON, sorties Stremio et Newznab, serveur de média
synthétique. Critère : le même titre trouvé par le manifeste et par Newznab.

## Lot 2 — chaîne Arr
NZB de liaison, identité `x-ddl-post`, remise à RDT (login, attente, DdlLinks),
états persistants et reprises. Critère : remise unique après `addfile`.

## Lot 3 — extensions et exploitation
Fournisseurs HTTP/WebDAV, Internet Archive, HTTP isolé, exemple externe,
BrowserRenderer/FlareSolverr, diagnostics, Docker, CI, documentation.

## Banc réel
Prowlarr, Sonarr, Radarr, RDT Client et AIOStreams jetables en conteneurs.

## Audits externes
ca8ce07 puis 00f212e : corrections et rapports `AUDIT-*.md`.

## Évolution 2026-12-29
Cache par fournisseur, coupe-circuit, métriques ; parseur, profils et
classement ; console d'administration.

Version 0.4.0 : FlareSolverr externe et langue des titres (D51 à D58).

Version 0.2.3 : vérification parallèle par fournisseur et pagination compatible
avec Prowlarr, Sonarr et Radarr (D48 à D50).

Version 0.2.2 : stabilisation après l'audit de la 0.2.1 ([CHANGELOG.md](../CHANGELOG.md)).

Version 0.2.1 : correctifs de l'audit ([AUDIT-POST-0.2.0.md](AUDIT-POST-0.2.0.md)).

## Reporté
- Adapter les plugins externes au SDK 1.1 (titres par langue, rendu).
- Traduire sans clé TMDB (aucune source officielle gratuite retenue).
- Poursuivre la vérification après la réponse (pré-remplir les caches).
- Isolation entre versions d'un même fournisseur.
- Numérotation absolue des anime.
- Refonte des sorties Stremio / AIOStreams.
- Nouveaux systèmes de téléchargement.
- Nouveaux fournisseurs externes.

## Étudié pour plus tard (2026-12-30, non développé)

| Sujet | Constat | Préalable |
|---|---|---|
| Catégorie anime (5070) | Sonarr la demande par `cat` ; les plugins ne déclarent pas ce genre | un champ de genre dans `Release`, sans changer l'identité |
| Numérotation absolue | les releases portent « 1085 » au lieu de SxxEyy ; il faut une table de correspondance par œuvre | une source de correspondance autorisée ; ne rien deviner |
| Ebooks, magazines, bandes dessinées | catégories 7000 ; ni Sonarr ni Radarr ne les consomment | un client destinataire identifié et de nouveaux types de média |
| Autres débrideurs pour le Stream | les fonctions d'AllDebrid (pages intermédiaires, informations avant déblocage) ne sont pas présumées ailleurs | étude de chaque API officielle |

## Hors V1
Grabs manuels depuis Prowlarr, torrents, adaptateurs de sites DDL dont le droit
d'accès n'est pas établi (voir `upstream.md`).
