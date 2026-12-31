# Décisions

| # | Date | Décision | Raison |
|---|------|----------|--------|
| D1 | 2026-12-27 | Code Python neuf ; seules les tables et heuristiques pures de WACustom (MIT) sont adaptées. | Les services WACustom dépendent des débrideurs et d'une configuration globale. |
| D2 | 2026-12-27 | Aucun adaptateur Wawacity/Zone-Téléchargement/Darki livré. Contrats étudiés seulement. | Le cahier des charges n'exige que JSON, HTTP/WebDAV, Internet Archive et un exemple externe ; le droit d'accès à ces sites n'est pas établi. |
| D3 | 2026-12-27 | Prowlarr, Sonarr, Radarr (GPL-3.0) et AIOStreams (AGPL-3.0) : contrats lus, aucun code copié. | Licences copyleft. |
| D4 | 2026-12-27 | L'URL du NZB servie par le bridge doit être joignable par Sonarr/Radarr, pas seulement par Prowlarr. | Pour un indexeur Usenet, Prowlarr répond toujours par une redirection 301 vers l'URL d'origine (`NewznabController.GetDownload`). |
| D5 | 2026-12-27 | Seuls les liens d'hébergeurs déclarés pris en charge (`RDT_SUPPORTED_HOSTERS`) alimentent Newznab. Le HTTP direct (IA, WebDAV) reste réservé à la lecture. | RDT débride des liens d'hébergeurs ; il ne télécharge pas une URL arbitraire. |
| D6 | 2026-12-27 | Le navigateur optionnel n'a pas d'accès extérieur : il passe par un proxy filtrant du bridge (`egress-proxy`). | Appliquer la liste de domaines aux sous-ressources, pas seulement à la page demandée. **Modifiée par D129** : le filtrage réseau du navigateur est la responsabilité de turnsolver (réseau Docker interne) ; le bridge ne filtre plus son trafic. |
| D7 | 2026-12-27 | Un seul conditionnement par hébergeur est remis à RDT. | RDT télécharge tous les liens de l'hébergeur retenu ; les autres hébergeurs servent de miroirs. |
| D8 | 2026-12-27 | rdt-client : 401 et 403 déclenchent une reconnexion. | La 2.0.147 réelle répond 403 sans session. |
| D9 | 2026-12-27 | Le cahier des charges n'est pas dans le dépôt public. | Il décrit l'installation de l'utilisateur. |
| D10 | 2026-12-28 | L'identité d'une édition couvre tous ses champs d'édition, pas la seule référence ; les cas ambigus sont refusés. | Audit P0-01. |
| D11 | 2026-12-28 | Liens remis seulement sur le statut « Waiting for links » et une réponse complète, relue avant l'envoi. | Audit P0-02 : mieux vaut ne rien envoyer qu'alimenter une tâche douteuse. |
| D12 | 2026-12-28 | Budget Newznab compté en vérifications nouvelles, proportionné à la page demandée. | Audit P1-02 : un budget fixe tronquait les pages. |
| D13 | 2026-12-28 | Licence : tous droits réservés (choix de l'utilisateur). | Peut être ouverte plus tard, l'inverse n'est pas possible. |
| D14 | 2026-12-28 | La taille vue en premier fait foi ; l'URL n'entre pas dans l'identité d'un fichier. | Audit P1-04 : les liens temporaires et les miroirs changent, le fichier non. |
| D15 | 2026-12-28 | Seuls des emplacements sans ambiguïté sont comparés ; dans le doute entre deux miroirs, aucune conclusion. | Relecture : sinon packs et miroirs sains étaient retirés. |
| D16 | 2026-12-28 | Un titre différent n'est refusé que si le nom porte au moins un indice de release. | Audit P1-03, sans refuser les noms opaques. |
| D17 | 2026-12-28 | Un lien `/play` porte la référence de son jeton et cesse avec lui. | Une révocation doit fermer les accès déjà émis par le bridge. |
| D18 | 2026-12-28 | Après un envoi sans réponse, la tâche est seulement relue pendant au moins 30 s. | Un renvoi immédiat pouvait doubler les liens. |
| D19 | 2026-12-29 | HTTP/2 strictement en opt-in par instance du SDK ; sondes et services annexes inchangés. | ALPN, garde réseau et limite par domaine conservés ; aucun repli sur refus HTTP. |
| D20 | 2026-12-29 | Le cache de recherche est tenu par fournisseur et contient les releases conformes à la question, avant tout profil. | Une question, un appel ; une source en échec est seule rappelée ; changer un profil n'invalide rien. |
| D21 | 2026-12-29 | La table `search_cache` est conservée ; `provider_cache` s'ajoute (migration 0006). | Retour arrière vers l'image précédente sans restaurer la base. |
| D22 | 2026-12-29 | Coupe-circuit en mémoire, trois états. Refus d'accès : suspension au premier constat ; vide : jamais un échec. | Ne pas marteler une source ni faire bloquer un compte. |
| D23 | 2026-12-29 | Une liste vide alors qu'aucun échange HTTP n'a abouti est une erreur, pas un résultat vide. | Un plugin peut avaler une erreur. |
| D24 | 2026-12-29 | Les réglages du coupe-circuit sont globaux (environnement), pas par instance. | Un champ d'instance changerait l'empreinte et retirerait toutes les références à la mise à jour. |
| D25 | 2026-12-29 | Les détails ajoutés au parseur (formats HDR et audio, canaux, sous-titres, édition, basse qualité) n'entrent ni dans les champs historiques ni dans l'identité d'une édition. | GUID, NZB et tâches RDT inchangés à la mise à jour ; corpus figé en test. |
| D26 | 2026-12-29 | Tout nouveau filtre est opt-in ; une information absente n'écarte que si le profil le demande (résolution et langue : comme avant). | Aucune disparition de résultats à la mise à jour. |
| D27 | 2026-12-29 | Variantes par type par convention de nom (`<profil>-movie`, `<profil>-series`). | Les identifiants de profil portés par les jetons et les liens signés ne changent pas. |
| D28 | 2026-12-29 | Classement : liste ordonnée de critères (idée de `ranking.py` de Ranger), départagée par l'ordre historique. | Déterministe, stable entre les pages, sans doubler les Custom Formats. |
| D29 | 2026-12-29 | Console dans l'application existante, HTML/CSS/JS sans dépendance, activée par défaut. | Aucun service de plus ; la demande est d'administrer le bridge. `ADMIN_UI_ENABLED=false` la retire. |
| D30 | 2026-12-29 | Sessions en mémoire ; pas de Basic sur la console. | Déconnexion réelle ; le navigateur ne renvoie pas d'identifiants de lui-même. |
| D31 | 2026-12-29 | La console écrit `profiles.yaml` en texte, seulement si le montage l'accepte ; jamais `providers.yaml`. | YAML reste la référence, commentaires gardés, pas de contournement de la lecture seule. |
| D32 | 2026-12-29 | Les corps de requête sont reçus entiers et bornés avant le verrou de configuration. | Relecture : un envoi lent anonyme bloquait tout au rechargement suivant. |
| D33 | 2026-12-29 | Version 0.2.0 ; le commit de l'image est annoncé par `/version`. | Savoir ce qui tourne. |
| D34 | 2026-12-29 | Les limites d'un profil ne comptent que les versions remettables ; une saison compte par épisode ; le flux des nouveautés n'est pas limité. | Une version morte ne doit pas masquer une version disponible, ni une limite masquer des épisodes. |
| D35 | 2026-12-29 | Diagnostic : même moteur, aucune écriture, réponses en mémoire ; il informe le coupe-circuit. | Pas de publication indirecte vers les Arr, sans second moteur ni migration ; les appels à la source sont réels. |
| D36 | 2026-12-29 | Réinitialisation automatique : l'attente `Retry-After` reste. | Respecter la limite annoncée ; le bouton manuel passe outre. |
| D37 | 2026-12-29 | `PROFILES_DIR` facultatif, prioritaire dès que le fichier existe ; aucun lien sortant du dossier. | Écriture sans toucher aux fournisseurs ni aux plugins ; aucun profil perdu en activant la variable. |
| D38 | 2026-12-29 | Retour arrière : image par digest et `profiles.yaml` sauvegardé ; base jamais restaurée sans option. | Ne pas perdre les remises créées depuis la sauvegarde. |
| D39 | 2026-12-29 | Image essayée avant publication et avant `:test` ; plus de `latest`. | Le tag de référence ne désigne qu'une image validée. |
| D40 | 2026-12-29 | Une source qui consomme seule tout le délai de vérification compte comme un échec. | Sans cela ses versions, classées devant, masquent les autres à chaque demande. |
| D41 | 2026-12-29 | Vérification : une source attendue par d'autres a une part du délai (1/2 ou 1/3, 9/10 si les autres n'ont plus que du connu) pour ses versions sans résultat ; au-delà, écartée de la demande, et pause après trois dépassements. Remplace D40. | Isoler une source à toutes les étapes sans allonger le délai ni paralléliser la qualification. |
| D42 | 2026-12-29 | Une source en pause sert encore ses verdicts en cache. | Ne pas perdre ce qui est déjà vérifié. |
| D43 | 2026-12-29 | Les objets `Stored` sont copiés à l'entrée et à la sortie des réponses gardées ou partagées. | `superseded` est marqué en place pendant une vérification. |
| D44 | 2026-12-29 | Scripts : réécriture de la seule valeur `image:` par position YAML, comparaison de `docker compose config`, retour automatique si non sain. | Fichier personnalisé avec secrets et autres services : rien d'autre ne doit bouger. |
| D45 | 2026-12-29 | Page Newznab sans progression : suite notée à titre provisoire ; total toujours non gonflé. | Ne rien faire sauter sans annoncer de total artificiel. |
| D46 | 2026-12-29 | Une remise (`/nzb`, `/play`) ignore la pause pour échecs. | Un appel borné, demandé par l'utilisateur ; un refus 410 ferait écarter la release. |
| D47 | 2026-12-29 | `update.sh` : tout arrêt avant le constat « sain » lance le retour ; HUP ignoré. | Onglet Cockpit fermé ou Ctrl-C ne doivent pas laisser une version non vérifiée. |
| D48 | 2026-12-29 | Vérification : une file par fournisseur, 2 à la fois au plus, 16 par demande, délai commun. Remplace D40 et D41. Détail ci-dessous. | Aucune part fixe du délai ne tient pour un nombre quelconque de sources. |
| D49 | 2026-12-29 | Pagination : page annoncée de 50 (100 accepté) ; la reprise retient les versions rendues et mortes, plus une position ; une page coupée reste courte, faite de versions vérifiées. Détail ci-dessous. | Sonarr et Radarr s'arrêtent à la première page courte. |
| D50 | 2026-12-29 | Une recherche relancée remplace la suite notée ; entre demandes qui se chevauchent, la moins avancée reste. | Un client à pas fixe recevait deux fois les mêmes versions et perdait la fin. |

## D48 — partage du délai de vérification

Approches étudiées.

| | Principe | Ce qu'elle garantit pour une source saine derrière k bloquées | Verdict |
|---|---|---|---|
| A | Découper le temps restant entre les sources en attente | Une part d'environ délai/N, qui fond quand N grandit et coupe aussi des sources lentes mais valides | Déplace le seuil |
| B | Ordonnancement séquentiel équitable, avec préemption | Même part ; chaque préemption perd l'appel en cours | Plus de code, même limite |
| C | Une file par fournisseur, en parallèle | Tout le délai, quel que soit k | Cœur retenu |
| D | C, verdicts connus d'abord, appels identiques mis en commun | Comme C, et le connu ne coûte rien | **Retenue** |

Le parallélisme reste borné : par demande, 16 vérifications à la fois, dont une
place propre à chaque fournisseur et, s'il en reste, une seconde ; les quotas
réseau par domaine sont inchangés. L'ordre rendu suit le classement, jamais
l'ordre des réponses.

Garanties, avec N sources ayant du travail et B le délai moins sa marge :

1. N ≤ 16 : chaque source garde sa place du début à la fin. Sa première
   vérification plus courte que B aboutit, quel que soit le nombre de sources
   bloquées.
2. Les k versions suivantes d'une source aboutissent tant que la somme de leurs
   durées tient dans B (la moitié avec sa seconde place), hors plafond.
3. N > 16 : les places tournent, un tour valant B divisé par le nombre de vagues ;
   chaque source reçoit un tour entier, et une vérification plus courte que ce
   tour aboutit.
4. La vérification finit en B, plus 0,25 s au plus pour un appel qui tarde à
   s'interrompre ; il finit alors à part.
5. Le plafond (`MAX_QUALIFY` plus la page, 30 groupes pour Stremio) vaut **par
   fournisseur** : aucun ne consomme celui d'un autre, et la rapidité de l'un ne
   décide pas des versions examinées chez l'autre. La réponse, elle, reste bornée.

Le plafond par fournisseur peut coûter, au pire, N fois plus de vérifications
qu'un plafond commun quand presque tout est mort chez plusieurs sources ; dès que
la page est pleine, plus rien n'est lancé.

Une réponse partielle reste inévitable : quand une source a besoin de plus que B,
ou de plus de versions qu'elle ne peut en vérifier en B ; quand toutes les places
d'un même fournisseur restent bloquées (l'isolation est entre fournisseurs, pas
à l'intérieur) ; quand des sources partagent un domaine ou le moteur de rendu
saturés ; quand un plugin bloque la boucle d'événements.

Pause : au plus un dépassement compté par source et par demande, seulement si
elle n'a donné aucun verdict nouveau et qu'une de ses vérifications a tourné au
moins la moitié du délai, attente du quota réseau déduite, y compris celle d'un
appel rejoint ou interrompu dans la file. Un délai de fournisseur dépassé surtout
à attendre le quota n'est pas un échec. Au-delà de 16 sources, un tour est plus
court que cette moitié : une source muette n'y est pas mise en pause.

Une vérification interrompue parce qu'elle ne servait plus n'est pas un
dépassement. Le temps passé à attendre derrière ses propres requêtes reste celui
de la source.

Un refus peut-être passager (débit limité, réseau, délai, 502, 504) écarte la
version sans la noter morte et le total n'est pas dit exact. Le verdict reste en
cache 60 s : une page demandée dans cet intervalle le relit sans rappeler la
source, et la version n'est réexaminée qu'ensuite.

La charge totale vaut demandes simultanées × 16 au pire, bornée en pratique par
les quotas par domaine.

## D49 — pagination

Contraintes réelles lues dans le code amont (`docs/upstream.md`). Approches :

| | Principe | Décision |
|---|---|---|
| A | Vue figée paginable | Partielle : la reprise retient des identifiants, sans figer la liste, qui peut recevoir de nouvelles publications |
| B | Découpler recherche et vérification | Déjà le cas pour la recherche ; les verdicts en cache servent les pages suivantes |
| C | Remplir la page avant de répondre | **Oui**, dans le délai, avec la vérification parallèle |
| D | Caches de vérification | Oui : un verdict connu ne coûte ni appel ni délai |
| E | Réponse partielle explicite | Oui pour les clients qui lisent les en-têtes ; Sonarr et Radarr les ignorent |
| F | Poursuivre après la réponse | Non : aucune page suivante n'est demandée après une page courte, et cela ajoute des tâches sans demandeur |

Page annoncée à 50 : chaque page doit réunir deux fois moins de versions dans son
délai, et le plafond des 1000 résultats reste atteignable (20 pages). Contrepartie :
deux fois plus de demandes, espacées de 2 s par Sonarr et Radarr.

Compléter une page coupée avec des versions non vérifiées a été proposé puis
**refusé** (carte de décision du 2026-12-29). Limite qui en découle : quand le
délai coupe la première page, Sonarr et Radarr n'en demandent pas d'autre, et un
client à pas fixe arrêté au total peut manquer la fin. La recherche suivante
repart des verdicts acquis.

## D51 à D58 — FlareSolverr et langues (0.4.0)

| | Décision | Raison |
|---|---|---|
| D51 | Les domaines rendables sont ceux de chaque fournisseur `allow_render` ; `FLARESOLVERR_ALLOWED_HOSTS` ne fait que restreindre. Contrat changé : vide n'interdit plus tout. | Demande : ne rien redéclarer. Un essai de l'ancien contrat a été remplacé (`test_resolve.py`). **Modifiée par D129** : `allow_render` reste la déclaration d'intention du plugin ; `FLARESOLVERR_ALLOWED_HOSTS` disparaît ; le rendu passe par turnsolver via le SDK. |
| D52 | Un seul service de rendu dans le cœur ; les plugins passent par `context.renderer` (SDK 1.1). | Sessions, limites et contrôle des domaines ne se dupliquent pas. **Modifiée par D129** : le service de rendu unique est turnsolver ; `context.renderer` évolue en `context.solver` (SDK 2.0). |
| D53 | Résultat d'un défi résolu par FlareSolverr jeté ; 401, 403, 429 et vérification humaine jamais renvoyés au navigateur ; aucun cookie transmis. | Aucun contournement d'un contrôle d'accès (invariant 6). **Annulée par D129** (intégration turnsolver). |
| D54 | Les titres localisés s'ajoutent à la requête ; l'identité d'une édition et l'empreinte d'instance n'incluent pas la langue. | Changer de langue ne doit créer ni GUID ni tâche RDT. |
| D55 | Replis seulement après un résultat vide et sain, quatre titres au plus, et seulement pour les fournisseurs qui les déclarent (`search_titles`). | Pas de requêtes systématiques ni d'insistance sur un refus ; les plugins 1.0 reçoivent la même chose qu'avant. |
| D56 | Cinemeta reste en anglais : aucune traduction sans clé TMDB. | Vérifié : les paramètres de langue sont ignorés ; ne pas annoncer ce qui n'existe pas. |
| D57 | Le classement par qualité reste le défaut ; `default_ranking: neutral` le retire. | « Profils facultatifs » sans changer l'ordre vu aujourd'hui par les installations. |
| D58 | `allow_render` et `search_titles` séparent les caches mais ne retirent pas les références ; `config:sources` reste comparable par la 0.3.0. | La revue : suivre la recette aurait renouvelé tous les GUID du fournisseur. |

## D59 à D63 — Consolidation du SDK 1.1 (0.4.0)

| | Décision | Raison |
|---|---|---|
| D59 | Les plugins reçoivent les noms et signatures écrits par Codex (`capability`, `render(source)`, `ProviderOperationError`, `session_for_origin`), portés par le service de rendu de la 0.4.0 ; l'interface `RenderStatus`/`render(url)`, jamais publiée en version, disparaît. | Un seul contrat à transmettre aux mainteneurs de plugins. |
| D60 | `FLARESOLVERR_EGRESS_VERIFIED` retiré : le bridge donne à chaque `request.get` son proxy filtrant, un port neuf par rendu, et jette un résultat dont la page, à l'arrivée comme au départ, n'y est pas passée. | Une déclaration n'est pas une preuve ; le trafic observé en est une, et le FlareSolverr partagé n'est pas reconfiguré. **Modifiée par D129** (historique) : le proxy filtrant du bridge est retiré au profit de turnsolver. |
| D61 | Les limites restantes (boucle locale et `169.254` écrites telles quelles, UDP de WebRTC) sont documentées, pas masquées : FlareSolverr ne permet pas de les fermer. | Chromium ne les envoie à aucun proxy. |
| D62 | `FLARESOLVERR_ALLOWED_HOSTS` reste facultative et les paramètres d'URL ordinaires restent admis ; seuls ceux qui ressemblent à un secret sont refusés. Deux essais du contrat de départ sont remplacés (`test_sdk_renderer.py`). | Le filtre borne chaque instance ; exiger une liste globale incluse dans chaque instance rendait deux sources incompatibles. **Modifiée par D129** : la variable `FLARESOLVERR_ALLOWED_HOSTS` est supprimée ; turnsolver gère ses propres restrictions. Les paramètres d'URL qui ressemblent à un secret restent refusés. |
| D63 | Seule une réponse 200, HTML, complète et obtenue sans cookie est rendue (règle de Codex). | Le navigateur n'a pas la session : il afficherait autre chose que ce que le plugin a lu. **Modifiée par D129** : turnsolver peut renvoyer des réponses avec cookies (sessions) ; la règle « sans cookie » ne s'applique plus au solver. |
| D64 | Après la revue de sécurité du rendu filtré : port fermé avec chaque rendu, adresse étrangère écartée avant de compter, anonymat exigé sur toute la chaîne de redirections, page qui ne finit pas non imputée au service. Essais : `test_render_isolation.py`. | Un navigateur distant peut survivre à la réponse attendue ; un port réutilisé lui aurait donné les droits du rendu suivant. **Modifiée par D129** : turnsolver gère sa propre isolation réseau et le cycle de vie du navigateur. |
| D65 | 0.5.0 : navigateur manuel, son relais et l'ancien proxy du profil `browser` retirés. `interaction_browser_hosts` reste accepté. Essais en parallèle ; la couverture reste exigée en CI, plus à la publication. | Demande de l'utilisateur : retirer ce qui ne sert plus et raccourcir build et essais, sans supprimer d'essai utile. |
| D66 | 0.6.0 : le rendu peut être limité à des pages désignées par l'instance, sans changer le SDK. Sans ce réglage, comportement et empreintes inchangés. | La politique d'éligibilité appartient à l'installation, pas au plugin ; aucun plugin à republier. **Modifiée par D129** : la déclaration d'éligibilité par instance est conservée ; c'est le SDK qui transmet à turnsolver. |
| D67 | Seuls les widgets Turnstile à clé d'essai officielle sont tolérés, sur option de l'instance et sur des pages désignées. Aucun défi réel n'est confié au navigateur, résolu ni rejoué. | La demande « faire valider les Turnstile » est lue comme une recette avec les clés de test ; automatiser un défi réel contournerait un contrôle d'accès (invariant 6). **Annulée par D129** (intégration turnsolver). |
| D68 | La recette passe par un fournisseur d'exemple et cinq faux sites sur un réseau coupé d'Internet, avec un double de RDT. | Le plugin réel est hors périmètre (demande de l'utilisateur) ; aucune tâche réelle ne doit être créée. |

## D69 à D77 — capacités RDT, Stream et cache (0.7.0)

| # | Décision | Raison |
|---|---|---|
| D69 | Seul un 404 sur l'endpoint de capacités ouvre le mode compatible ; un refus, un 429 ou une panne gardent leur propre diagnostic. | Une erreur n'est pas la preuve que l'API n'existe pas. |
| D70 | Les réglages `RDT_DEBRID_PROVIDER` et `RDT_SUPPORTED_HOSTERS` restent en secours, seulement s'ils sont écrits et ne contredisent pas le débrideur lu. | Migration sans casse ; un défaut du bridge ne vaut pas « AllDebrid ». |
| D71 | La clé d'API RDT de la PR 1100 n'est pas prise en charge. | Non publiée ; la session existante suffit. |
| D72 | **Historique, annulée par D86.** L'ancienne décision : **l'invariant 5 (« le bridge ne transfère aucun média ») est levé pour la lecture seulement**, sur demande explicite de l'utilisateur, et seulement avec `STREAM_CACHE_ENABLED=true`. Toujours aucun téléchargement pour la bibliothèque, ni transcodage. | Un cache local impose que les octets passent par le bridge. `CLAUDE.md` n'est pas modifié par la session. |
| D73 | **Historique, ajustée par D88.** Le Stream a sa propre clé AllDebrid et ne parle jamais à RDT Client. | Séparation demandée entre lecture et téléchargement. |
| D74 | Aucun déblocage pendant la recherche, ni sur `HEAD`. | Pas de résolution massive ; les quotas ne sont consommés que par une lecture. |
| D75 | **Historique, annulée par D86.** Un bloc n'est sur disque que complet ; au moindre doute sur l'identité d'un fichier, son cache est jeté. | Ne jamais mélanger les octets de deux fichiers. |
| D76 | **Historique pour le cache, remplacée par D86/D89.** Une source qui ignore les plages est rendue au lecteur par redirection, sans cache. | Ne pas télécharger tout un remux pour atteindre une position. |
| D77 | Une source qui répond sans aucun lien est comptée « aucun_lien ». | La distinguer d'un compte expiré ou d'une vérification humaine. |

## D78 à D85 — préqualification des débrideurs (0.7.0, SDK 1.2)

| # | Décision | Raison |
|---|---|---|
| D78 | Un seul SDK 1.2 : le socle `b02c25c` et les capacités `stream`/`download` sont réunis. La version `X.Y` ou `X.Y.Z` est acceptée ; l'essai du socle qui refusait « 1.2.0 » a été retiré. | La règle AUD-05 déjà livrée accepte les deux formes. |
| D79 | La préqualification a son compte et sa clé, distincts du Stream et de RDT Client ; désactivée par défaut, puis autorisée par instance et domaines. | Un plugin ne doit pas obtenir un compte par son seul manifeste. |
| D80 | Une page intermédiaire est un `Candidate(kind="redirector")` que le noyau lit ; le même service sert à `context.debrid`. | Un seul mécanisme pour les deux parcours. |
| D81 | RDT reçoit le lien virtuel du débrideur, seulement s'il utilise AllDebrid. Jamais de déblocage par le bridge à la remise, jamais de repli Real-Debrid. | Un seul débridage, fait par RDT. |
| D82 | Liens virtuels et constats en mémoire seulement ; les verdicts qui en portent un ne sont pas écrits dans `resolutions`. | Ce sont des adresses privées et éphémères. |
| D83 | « Impossible à vérifier » (débit, compte, panne, réponse illisible) rend un bilan partiel et un verdict passager ; « ne sert pas » (hébergeur, fichier absent ou ambigu) est retenu. | Une panne n'est pas un résultat vide. |
| D84 | La taille du fichier vérifié est publiée à Sonarr/Radarr quand la source n'en annonce pas. | Elle fait partie du choix d'une édition. |
| D85 | Les clés de cache ne changent que pour les instances qui ont la préqualification ; elles séparent alors clé et profil. | Mise à jour sans purge ni changement d'identité. |

## D86 à D93 — architecture de référence (30/12/2026)

**Décision approuvée du mainteneur, appliquée en 0.8.0.** Voir
[ARCHITECTURE.md](ARCHITECTURE.md). Les décisions historiques restent
consultables ; elles ne priment pas sur la cible.

| # | Décision | Raison |
|---|---|---|
| D86 | Rétablir l'invariant 5 sans exception. Annuler D72, D75 et la partie cache de D76. Aucun relais média, cache vidéo, préchargement ou proxy vidéo activable. | DDL Bridge est un indexeur et fournisseur de liens ; le transport est extérieur. |
| D87 | Un moteur, un SDK, un registre ; capacités Stream/Download indépendantes par source puis qualification par lien. Les sorties restent séparées. | Aucun doublon de plugin ni de chaîne de recherche. |
| D88 | Mutualiser les adaptateurs de débrideurs, quotas et validations dans le noyau ; D73/D79 conservent l'isolation des comptes et intentions, pas l'obligation de clients dédiés. RDT garde son traitement final compatible, Stream ne crée aucune tâche RDT. | Les fonctions génériques appartiennent au moteur, sans mélange des secrets. |
| D89 | Le profil privé AIOStreams remet une URL compatible et des en-têtes de lecture autorisés selon le contrat du destinataire ; aucune génération MediaFlow dans Bridge. Une redirection sans octet média n'est acceptable que si compatible et nécessaire. | AIOStreams décide du proxy ; ne pas relayer ni divulguer de secrets. |
| D90 | D85 est maintenue et étendue : métadonnées neutres partageables, décisions spécifiques à l'usage/compte/profil/politique cloisonnées, y compris les vols concurrents. | Pas de contamination entre Download et Stream, ni de rupture de GUID. |
| D91 | D69–D71 et D81–D83 restent applicables : capacités RDT natives si présentes, sinon mode compatible ; ni clé RDT de débrideur extraite, ni repli implicite ; remise idempotente et résultats partiels. | Compatibilité avec les versions RDT existantes. |
| D92 | Conserver la compatibilité SDK 1.0/1.1/1.2 et les interfaces centralisées renderer et préqualification. Aucun plugin réel modifié dans ce chantier. | Le contrat est stabilisé avant migration par leurs agents. |
| D93 | Déprécier/retirer les anciens réglages et parcours de transport sans action destructive ni réactivation implicite ; les anciennes images/commits restent points de retour. | Migration maîtrisée et validation explicite avant fusion, publication ou déploiement. |

## D94 à D100 — application du recentrage (0.8.0)

| # | Décision | Raison |
|---|---|---|
| D94 | Les anciens réglages de transport sont ignorés et nommés (journal, `check`, console), pas refusés. | Un Compose existant doit continuer de démarrer après la mise à jour. |
| D95 | En-têtes remis au lecteur : `User-Agent`, `Referer` (sans paramètres), `Origin`, `Accept`, `Accept-Language`. Tout autre rend la source indisponible. | Ne jamais divulguer un secret ni remettre un lien qui échouerait en silence. |
| D96 | `/play` seulement pour une adresse à obtenir à l'ouverture (hébergeur, adresse temporaire sans en-tête) : une 302 `no-store`, jamais un octet de média. | Pas de déblocage en masse ; une redirection ne garantit pas que des en-têtes suivent, donc avec en-têtes l'adresse est remise telle quelle. |
| D97 | Un compte AllDebrid par clé, partagé entre Stream et préqualification ; un lien virtuel d'une autre clé n'est pas proposé. | Un seul client et des limites communes, sans présumer qu'une référence vaut ailleurs. |
| D98 | Le flux des nouveautés n'interroge que les sources `download`. | Il n'alimente que Newznab. |
| D99 | Version 0.8.0, SDK 1.2 inchangé. | Le contrat des plugins ne change pas ; le comportement de la sortie Stream, si. |
| D100 | La documentation déconseille le proxy d'AIOStreams pour DDL Bridge. Aucun contournement dans le bridge. | Avec la 2.39.3, il casse le HLS à segments relatifs ; une correction relève d'AIOStreams. |

## D101 à D105 — revue indépendante de la 0.8.0

| # | Décision | Raison |
|---|---|---|
| D101 | Un lien virtuel n'est remis à RDT que si le compte de RDT est constaté identique, ou déclaré par `DEBRID_INSPECTION_SAME_ACCOUNT_AS_RDT`. | Comparer le seul nom du débrideur présumait le compte. Une installation dont RDT n'annonce pas son compte doit le déclarer une fois. |
| D102 | `compte_non_premium` et `serveur_refuse` ne bloquent que l'usage qui les a reçus. | Un refus au déblocage ne dit rien de la préqualification, et inversement. |
| D103 | Adresses à paramètres et en-têtes de lecture : en mémoire seulement. Une adresse temporaire sans paramètres reste en cache jusqu'à son échéance, comme avant. | Ils valent souvent un jeton ; la base et ses sauvegardes n'en ont pas besoin. |
| D104 | Une version sans aucun fichier lisible ne compte pas dans les limites de la réponse Stream. | Des archives bien classées masquaient la seule version lisible. |
| D105 | Une adresse de débrideur reprise est sondée d'un octet, puis débloquée de nouveau si elle est révoquée. | Éviter de rediriger vers un lien mort sans débloquer à chaque demande. |

## D106 à D117 — revue corrective de la 0.8.0 (0.8.1)

| # | Décision | Raison |
|---|---|---|
| D106 | Cinq états du compte (constaté, déclaré, différent, périmé, inconnu) ; seuls les deux premiers autorisent une nouvelle remise. | Une déclaration ou un ancien constat masquait un écart. |
| D107 | Une différence constatée (entre comptes AllDebrid) est écrite en base, liée à la clé et à l'adresse de RDT, recontrôlée juste avant l'envoi, et abandonnée si la découverte est coupée. | Elle disparaissait au redémarrage, et pouvait apparaître entre le choix et l'envoi. |
| D108 | Tous les appels AllDebrid passent par le compte : file, délai, refus et `Retry-After` relus après l'attente ; un succès ancien n'efface pas un refus plus récent ; un délai annoncé n'est jamais raccourci. | Une demande en file partait après le refus. |
| D109 | Une erreur HTTP n'est jamais un succès ; types et codes vérifiés strictement ; une vidéo se reconnaît au type annoncé ou aux premiers octets (1 Kio), pas à l'extension. | Des réponses incohérentes étaient acceptées. |
| D110 | En-têtes remis : valeurs contrôlées (jetons opaques et segments aléatoires refusés) ; `playback_headers` par profil. | Un nom autorisé pouvait porter un secret, et tous les lecteurs n'appliquent pas `proxyHeaders`. |
| D111 | Réponses Stream `private` ; `no-store` avec en-têtes, paramètres ou résultat partiel. **Évolution d'un contrat testé** : deux essais de `Cache-Control` mis à jour avec la raison. | Une réponse par profil n'a rien à faire dans un cache partagé. |
| D112 | Aucun conteneur ni nom inventé : inconnu reste inconnu. | Un `.mkv` déduit du nom de release mentait au lecteur. |
| D113 | La taille annoncée est signée dans le lien `/play` ; une adresse renouvelée sans nom n'est acceptée que si elle est seule à correspondre et de même taille (HLS, sans taille : seule à correspondre) ; jamais pour un hébergeur. Les anciens liens restent lisibles, sauf un lien direct sans nom renouvelé. | Le fichier choisi devait être le fichier remis. |
| D114 | Un service de vérification humaine n'est pas chargé ; la source est laissée dix minutes. | Ne jamais traiter un CAPTCHA, et ne pas insister. **Annulée par D129** (intégration turnsolver). |
| D115 | Travaux sans demandeur abandonnés, préparations et attentes bornées, liste d'hébergeurs périmée sans effet. | Robustesse. |
| D116 | HLS à segments relatifs à travers un proxy d'AIOStreams : responsabilité d'AIOStreams ; aucune compensation dans le Bridge, correction à proposer en amont sur accord. | Constaté avec les vrais composants ([STREAM.md](STREAM.md)). |
| D117 | Version 0.8.1, SDK 1.2 inchangé, aucune migration ; aucune image sans accord. | Version corrective ; rien de publié n'est réécrit. |

## D118 à D128 — noyau 0.9.0 (réutilisation de DDLArr, SDK, parallélisation)

| # | Décision | Raison |
|---|---|---|
| D118 | Titres : TMDB, puis Wikidata, puis Cinemeta, chacune isolée ; une source moins fiable ne fait que compléter ; un identifiant contradictoire écarte sa réponse. | La panne de TMDB empêchait le repli. |
| D119 | Réponse amputée par une panne gardée 5 min ; rien trouvé : rien de gardé. Wikidata par identifiant seulement, ambiguïté refusée, langue sans région (`fr`). | Une panne n'est pas une absence durable ; rien n'est inventé. |
| D120 | `tmdbid` reste annoncé seulement avec une clé TMDB. | La couverture TMDB de Wikidata est partielle : les Arr préféreraient `tmdbid` à `imdbid`. |
| D121 | SDK 1.3 : fonctions de nommage publiées, `release_from_name` déplacée (l'ancien import reste). **Évolution de contrats testés** : la mineure refusée par les essais passe de 1.3 à 1.4, et la démonstration annonce 1.3. | Les plugins ne doivent pas les recopier. |
| D122 | Titres comparés par `title_key` (égalité seule) ; l'identité d'édition garde `normalize_title`. Pas de ressemblance approximative. | « LArnacoeur » était refusé ; Levenshtein accepte d'autres œuvres ; les GUID ne changent pas. |
| D123 | `year` est lu mais non annoncé ; l'année de l'identifiant prime. | Ni Prowlarr ni les Arr ne le transmettent. |
| D124 | `SEARCH_BUDGET_SECONDS` est l'échéance commune ; chaque source a le minimum de son délai et de ce budget ; une exception ne touche que sa source. | Une exception hors de l'appel faisait échouer toute la recherche. |
| D125 | Appels identiques partagés (recherche, résolution, métadonnées) ; un demandeur qui part ne relance rien ; les liens portent la configuration qui les a produits. | Doubles appels à la source et liens d'une configuration rechargée. |
| D126 | Pas de nouvelle interface de résolution : la façade SDK 1.2 (`Candidate`, `context.debrid`) suffit. | Une seule chaîne de résolution. |
| D127 | Anime, ebooks, magazines, bandes dessinées, autres débrideurs Stream : étude en roadmap seulement. | Demande. |
| D128 | Version 0.9.0, aucune migration de base ; le cache de métadonnées change de format ; aucune image sans accord. | |

## D129 — turnsolver (0.10.0)

| # | Décision | Raison |
|---|---|---|
| D129 | (31/12/2026) FlareSolverr remplacé par turnsolver (cerede2000/turnsolver). Le moteur gère une façade vers turnsolver : rendu `/v1`, résolution dl-protect `/resolve`, jetons Turnstile et point de passage générique pour tout endpoint d'addon. Les plugins accèdent à ces fonctions par `context.solver` (SDK 2.0), jamais directement. L'ancien invariant 6 (aucune automatisation de CAPTCHA) est supprimé ; le nouvel invariant 6 impose le passage par le solver. Les variables `FLARESOLVERR_*` sont retirées et remplacées par `SOLVER_*`. Annule D53, D67, D114. Modifie D6, D51, D52, D60, D62, D63, D64, D66. | turnsolver est un service interne maîtrisé, avec un système d'addons extensible. Le bridge n'a plus besoin de gérer le navigateur ni le filtrage réseau. |
| D130 | (31/12/2026) Seul un écran de vérification (page d'attente, ou 403/503 à défi) est confié au solver quel que soit son statut. Un widget posé dans une page servie en 200 reste une vérification humaine, sans appel ; le plugin peut demander un jeton (`turnstile_token`). | turnsolver 0.2 ne traite que les écrans de vérification : lui envoyer un widget n'aboutit jamais et mettrait l'hôte à l'écart dix minutes. À revoir si turnsolver gagne le rendu forcé. |
| D131 | Un rendu non exécuté (`Challenge not detected!`) d'une page sans vérification est un échec `javascript_non_execute`, jamais une page. La pause de 10 min après une vérification non passée et l'exigence d'un GET anonyme pour une page ordinaire restent. | turnsolver ignore `forceBrowser` et `waitInSeconds` : ne pas annoncer « aucun résultat » pour une page non exécutée ; ne pas marteler une source. |
| D132 | Le bridge ne contrôle que l'adresse demandée et l'adresse finale ; le trafic du navigateur n'est filtré par personne. Seul `FLARESOLVERR_ENABLED` est encore lu. | Choix du mainteneur (D129), risque documenté dans `TURNSOLVER.md`. L'adresse de FlareSolverr n'est pas celle de turnsolver. |

## D133 — recherche rapide, cache non gelé (0.10.x)

| # | Décision | Raison |
|---|---|---|
| D133 | (31/12/2026) La recherche `/api` (Newznab/Prowlarr) plafonne son budget de qualification à `SEARCH_QUALIFY_BUDGET_CAP = 20 s` : `min(qualify_budget_seconds, 20)`. La remise `/nzb`, le diagnostic §3 et le Stream gardent `qualify_budget_seconds`. La qualification au débrideur reste SYNCHRONE à la recherche (filtrage des hébergeurs morts/non pris en charge, raisons persistées) : la **qualification paresseuse** (ne résoudre qu'au grab) a été écartée car elle invaliderait la recette (`test_references_are_deduplicated_and_every_failure_has_a_reason` : `set(search) == USABLE`). | La recherche partageait `qualify_budget_seconds`, qu'une installation relève à 60 s par variable d'environnement (utile à la remise/§3) ; Prowlarr abandonne vers 1 min. Le paresseux aurait rendu des releases non vérifiées et supprimé les raisons d'exclusion : critère d'acceptation convenu. |
| D133b | (31/12/2026) Un verdict de résolution imputable à NOTRE propre délai/budget d'inspection (`delai_depasse`, `erreur_inspection` ; `budget_exhausted`/`timeout`/`expired` du débrideur y sont déjà ramenés) n'est PLUS écrit en base (`UNRETAINED`, sur le modèle de `Crowded`). La remise `/nzb` et §3 qualifient avec `fresh=True`. | Une recherche écourtée persistait ces échecs (ttl 60 s) comme des liens morts ; les grabs relisaient ce faux « mort » et échouaient 60 s durant. `Crowded` ne gelait déjà rien et « récupérait seul ». `fresh` garantit un lien vivant à la remise (la pause de circuit est contournée au grab par design). |
