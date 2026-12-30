# Bilan de la 0.8.0 (recentrage : indexeur seul)

Référence : [ARCHITECTURE.md](ARCHITECTURE.md). Base de comparaison : `3179c23`
(0.7.0). Tout est simulé : données synthétiques, faux AllDebrid, faux RDT.

## AUD-01 à AUD-11 après le recentrage

Les défauts d'origine et leurs corrections sont décrits dans
[AUDIT-a15601d.md](AUDIT-a15601d.md). Ici : ce que la 0.8.0 a touché, et
l'essai qui couvre chaque point.

| Point | Touché par la 0.8.0 | Essais | État |
|---|---|---|---|
| AUD-01 découverte RDT | oui : empreinte du compte en plus | `test_capabilities.py`, `lab/recette_test.sh` | tenu (double) |
| AUD-02 réponses de RDT | non (`rdt.py` inchangé) | `test_rdt_contract.py` | tenu |
| AUD-03 politique du renderer | non (code inchangé) | `test_render_policy.py` | tenu ; relu partiellement par la revue |
| AUD-04 publication | noms d'étapes seulement | `test_publication.py` | tenu ; faux registre |
| AUD-05 versions du SDK | non | `test_audit_core.py` | tenu |
| AUD-06 session dérivée | non | `test_audit_core.py` | tenu |
| AUD-07 identité des hébergeurs | non | `test_audit_core.py` | tenu |
| AUD-08 reconnexions RDT | non | `test_rdt_contract.py` | tenu |
| AUD-09 mémoire de remise | non | `test_rdt_contract.py` | tenu |
| AUD-10 recette en CI | noms d'étapes seulement | `ci.yml`, `publish.yml` | tenu |
| AUD-11 option retirée | non | `test_audit_core.py` | tenu |

## Revue indépendante de la 0.8.0

Lecture seule, par un second agent. Aucune voie de transport trouvée. Douze
défauts, chacun reproduit par un essai qui échouait avant correction
(`test_review_080.py`, sauf le nettoyage).

| # | Défaut | Correction |
|---|---|---|
| 1 | En-têtes ajoutés par `resolve()` perdus | ils suivent le verdict ; sans eux, la source est refusée avec motif |
| 2 | Un refus du compte Stream bloquait la préqualification Download | refus par usage, sauf ceux qui visent la clé |
| 3 | Lien virtuel remis à RDT sans savoir si le compte était le même | compte constaté ou déclaré (D101) |
| 4 | Autre épisode proposé dans une release multi-épisodes | nom de fichier contrôlé aussi |
| 5 | Versions illisibles occupant les places de la réponse | écartées avant le décompte |
| 6 | `User-Agent` gardé après redirection mais non annoncé | annoncé |
| 7 | Adresses signées écrites dans la base | en mémoire seulement |
| 8 | Jeton et nom sous `/play/` au journal | masqués ; plus de bout d'adresse comme nom de fichier |
| 9 | Adresse de débrideur révoquée redirigée | sondée, puis débloquée une fois |
| 10 | Demandes passées avant la première découverte | elles l'attendent ; `no-store` sur refus passager |
| 11 | `/play` en 404 sans motif | `X-DDL-Stream-Error` |
| 12 | Restes : lecteur progressif, compte non fermé, documentation | retirés ou corrigés |

## Transport retiré

Relais `/play`, cache disque des vidéos, limiteur de débit, intégration
MediaFlow, lecteur progressif du client HTTP, outil Mac de mesure 4K. Réglages
ignorés et signalés : `STREAM_CACHE_*`, `MEDIAFLOW_URL`,
`MEDIAFLOW_API_PASSWORD`. Preuve : `test_no_transport.py`, `lab/stream_test.sh`.

## Limites qui restent

- Aucun essai réel : lecteur, AIOStreams de l'utilisateur, AllDebrid, RDT Client,
  plugins.
- La comparaison du compte s'appuie sur le `userName` annoncé par RDT ; non
  vérifiée sur un vrai RDT Client.
- Le proxy intégré d'AIOStreams 2.39.3 casse le HLS à segments relatifs
  ([STREAM.md](STREAM.md)) ; MediaFlow non essayé.
- PR rdt-client 1097 et 1100 : état non revérifié ; le Bridge n'en dépend pas.
- Une adresse temporaire directe révoquée avant son échéance reste redirigée
  jusqu'à la fin du verdict en cache.
