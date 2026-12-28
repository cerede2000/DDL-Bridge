# Ce qui est vérifié

Trois niveaux, à ne pas confondre :

- **contrat** : tests contre des doubles écrits d'après le code amont ;
- **conteneurs** : vraies applications en conteneurs jetables, catalogue de démo ;
- **réel** : vrais fournisseurs, vrai débrideur, installation de l'utilisateur.
  **Aucun essai réel n'a été fait.**

| Critère | Niveau | Preuve |
|---|---|---|
| Même moteur pour Stremio et Newznab | contrat, conteneurs | `test_outputs.py`, `scripts/smoke.sh` |
| Prowlarr ajoute l'indexeur et le synchronise vers Sonarr et Radarr | conteneurs | `lab/setup.py` |
| Sonarr et Radarr envoient le NZB à RDT en `addfile` | conteneurs | banc : tâches de type DDL dans RDT |
| Liens remis à RDT une seule fois, y compris après redémarrage | contrat, conteneurs | `test_rdt.py`, banc (une remise par tâche) |
| 404 initial, 401/403, envoi incertain, tâche déjà alimentée, échéance | contrat | `test_rdt.py`, `test_review.py` |
| Aucune remise sur une simple recherche | contrat | `test_outputs.py` |
| Lecture via AIOStreams 2.39.3 : HEAD 200 puis GET Range 206 | conteneurs | banc |
| Éditions d'une même référence jamais mélangées | contrat | `test_audit.py` |
| Aucune remise sur une tâche douteuse (erreur, achevée, statut inconnu…) | contrat | `test_audit.py` |
| Pagination, recherche TMDB, filtres de profil appliqués au cache | contrat | `test_audit.py` |
| Page « Lien protégé » jamais contournée ; miroir libre retenu | contrat | `test_outputs.py`, `test_resolve.py` |
| HEAD vide puis 206, faux MP4, 416, 401 à 429, boucles | contrat | `test_resolve.py` |
| SSRF, rebinding, métadonnées cloud, lectures bornées | contrat | `test_net.py`, `test_review.py` |
| Navigateur filtré par le proxy de sortie | conteneurs (manuel) | FlareSolverr 3.5.2, page JavaScript locale |
| Fournisseurs JSON, HTTP/WebDAV, Internet Archive, distant, plugin externe | contrat | `test_providers.py` |
| Le bridge ne transfère aucun média | contrat | `test_outputs.py`, sondes de 1 Kio |
| Image non root, lecture seule, démarrage sans secret | conteneurs | `scripts/smoke.sh`, CI |

## Limites restantes par intégration

**Débrideurs (AllDebrid, Real-Debrid)**
- Aucun jeton sur le banc : la chaîne s'arrête à « Queued for downloading ».
  Le téléchargement et l'import par les Arr n'ont pas été observés.

**RDT Client**
- Vérifié avec la 2.0.147 seulement ; la version déployée chez vous ne l'a pas été.
- Les liens ne partent que sur le statut exact « Waiting for links ». Une
  version qui le formulerait autrement ne recevrait rien.
- Entre la dernière lecture et l'envoi, la tâche peut encore changer : RDT
  n'offre pas d'envoi conditionnel. Il refuse de lui-même une tâche achevée ou
  déjà alimentée, pas une tâche en erreur.
- Un « Retry » manuel recrée une tâche que le bridge ne réalimente pas
  (`tache_remplacee_apres_envoi` si elle est encore suivie). Relancer le grab.

**Prowlarr, Sonarr, Radarr**
- Vérifiés avec Sintel et un épisode de Pioneer One, pas avec un pack de saison.
- Le total Newznab est une estimation haute tant que toutes les versions n'ont
  pas été vérifiées. Quand beaucoup de versions sont mortes, une page peut être
  plus courte que demandé ; la suivante reprend là où elle s'est arrêtée, mais
  un client qui s'arrête à la première page courte ne verra pas la suite avant
  la recherche suivante.
- Une page lointaine demandée sans les précédentes peut être incomplète.
- Le flux des nouveautés porte sur les 500 dernières releases connues.
- La recherche par `tmdbid` n'est annoncée qu'avec une clé TMDB.

**AIOStreams et Stremio**
- Vérifié via AIOStreams 2.39.3, pas sur un lecteur.
- Une URL directe déjà remise à un lecteur reste utilisable après un changement
  de profil : seuls les liens qui repassent par le bridge (`/play`) sont
  refiltrés.

**Fournisseurs**
- Aucun fournisseur réel essayé ; Internet Archive n'est testé que contre un
  double. Aucun adaptateur de site DDL n'est livré.
- Un nom de fichier opaque ne permet pas de vérifier l'édition : le fournisseur
  en répond seul. Un plugin ou un fournisseur distant doit filtrer ses liens sur
  l'édition entière (voir [PROVIDERS.md](PROVIDERS.md)).

**MediaFlow** : contrat seulement.

**FlareSolverr** : vérifié à la main avant ces corrections. Avec une instance
FlareSolverr existante, le filtrage réseau du profil `browser` ne s'applique pas.

**Plate-forme** : Linux amd64 uniquement.
