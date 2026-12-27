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
