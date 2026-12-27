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
| Liens remis à RDT une seule fois, y compris après redémarrage | contrat, conteneurs | `test_rdt.py`, banc (« links added ») |
| 404 initial, 401/403, envoi incertain, tâche déjà alimentée, échéance | contrat | `test_rdt.py`, `test_review.py` |
| Aucune remise sur une simple recherche | contrat | `test_outputs.py` |
| Lecture via AIOStreams 2.39.3 | conteneurs | banc |
| Page « Lien protégé » jamais contournée ; miroir libre retenu | contrat | `test_outputs.py`, `test_resolve.py` |
| HEAD vide puis 206, faux MP4, 416, 401 à 429, boucles | contrat | `test_resolve.py` |
| SSRF, rebinding, métadonnées cloud, lectures bornées | contrat | `test_net.py`, `test_review.py` |
| Navigateur filtré par le proxy de sortie | conteneurs (manuel) | FlareSolverr 3.5.2, page JavaScript locale |
| Fournisseurs JSON, HTTP/WebDAV, Internet Archive, distant, plugin externe | contrat | `test_providers.py` |
| Le bridge ne transfère aucun média | contrat | `test_outputs.py`, sondes de 1 Kio |
| Image non root, lecture seule, démarrage sans secret | conteneurs | `scripts/smoke.sh`, CI |

## Limites

- **Débrideur** : aucun jeton AllDebrid ou Real-Debrid sur le banc. La chaîne
  s'arrête à « links added, queued for downloading » ; le téléchargement et
  l'import par les Arr n'ont pas été observés.
- **Votre RDT** : la version déployée chez vous n'a pas été vérifiée.
- **Fournisseurs réels** : Internet Archive n'est testé que contre un double.
  Aucun adaptateur de site DDL n'est livré.
- **Stremio** : vérifié au niveau du protocole et via AIOStreams, pas sur un
  lecteur.
- **MediaFlow** : contrat seulement.
- **Profil `browser` avec une instance FlareSolverr existante** : le filtrage
  réseau ne s'y applique pas.
- **Retry manuel dans RDT** : la tâche recréée n'est pas réalimentée (voir
  [EXPLOITATION.md](EXPLOITATION.md)).
- Linux amd64 uniquement.
