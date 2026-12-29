# Décisions

| # | Date | Décision | Raison |
|---|------|----------|--------|
| D1 | 2026-12-27 | Code Python neuf ; seules les tables et heuristiques pures de WACustom (MIT) sont adaptées. | Les services WACustom dépendent des débrideurs et d'une configuration globale. |
| D2 | 2026-12-27 | Aucun adaptateur Wawacity/Zone-Téléchargement/Darki livré. Contrats étudiés seulement. | Le cahier des charges n'exige que JSON, HTTP/WebDAV, Internet Archive et un exemple externe ; le droit d'accès à ces sites n'est pas établi. |
| D3 | 2026-12-27 | Prowlarr, Sonarr, Radarr (GPL-3.0) et AIOStreams (AGPL-3.0) : contrats lus, aucun code copié. | Licences copyleft. |
| D4 | 2026-12-27 | L'URL du NZB servie par le bridge doit être joignable par Sonarr/Radarr, pas seulement par Prowlarr. | Pour un indexeur Usenet, Prowlarr répond toujours par une redirection 301 vers l'URL d'origine (`NewznabController.GetDownload`). |
| D5 | 2026-12-27 | Seuls les liens d'hébergeurs déclarés pris en charge (`RDT_SUPPORTED_HOSTERS`) alimentent Newznab. Le HTTP direct (IA, WebDAV) reste réservé à la lecture. | RDT débride des liens d'hébergeurs ; il ne télécharge pas une URL arbitraire. |
| D6 | 2026-12-27 | Le navigateur optionnel n'a pas d'accès extérieur : il passe par un proxy filtrant du bridge (`egress-proxy`). | Appliquer la liste de domaines aux sous-ressources, pas seulement à la page demandée. |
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
