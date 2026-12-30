# Revue de la candidate 0.9.0

Base : 0.8.1 publiée (`565bd31`, SDK 1.2). Candidate : 0.9.0, SDK 1.3.
Preuves : **doubles** (faux services, données synthétiques) et **composants
réels** des bancs. Rien n'a été vérifié sur le laboratoire de l'utilisateur.

## Constats de la demande (REUSE-01 à 06, résolution, parallélisation)

| Point | Constat sur la 0.8.1 | Preuve dans le code | Correction | Essai | Limite restante |
|---|---|---|---|---|---|
| REUSE-01 Wikidata | absent | `metadata/resolver.py` : TMDB et Cinemeta seuls | `metadata/wikidata.py`, fusion par fiabilité | `test_metadata.py` | réel : neuf requêtes, voir plus bas |
| REUSE-02 repli des métadonnées | **confirmé** : TMDB et Cinemeta dans un même `try` | `MetadataResolver.resolve` | une isolation par source, budget commun, appels partagés | `test_a_failing_tmdb_does_not_prevent_the_others` | |
| REUSE-03 fonctions communes | en partie : elles existaient, non publiées ; les exemples importaient des modules internes | `examples/providers/*` | SDK 1.3 (`sdk/naming.py`) | `test_sdk_surface.py` | plugins réels à migrer par leurs agents |
| REUSE-04 titres | en partie : « LArnacoeur », « Spiderman », « Rocky 2 » refusés | `search/matching.py` | `title_key`, égalité seule | `test_title_corpus.py` | un article omis (« Matrix ») dépend d'un alias |
| REUSE-05 `year` | **confirmé** : non lu | `api/newznab.py` `build_query` | lu, non annoncé | `test_newznab_year.py` | ni Prowlarr ni les Arr ne le transmettent ([upstream.md](upstream.md)) |
| REUSE-06 essais | adaptés | | | `test_ddlarr_cases.py` | |
| Résolution centralisée | **déjà conforme** : la façade SDK 1.2 suffit ; pas de double `resolve()` partagé | `resolve/pipeline.py` | appels identiques partagés | `test_parallel.py` | |
| Exception d'une source | **confirmé** hors de l'appel (secret illisible, cache) : toute la recherche échouait | `search/engine.py` `search` | isolation par source | `test_one_raises_one_is_late_one_answers` | |
| Échéance commune | **confirmé** : seulement un délai par source | `engine.py` `_ask` | `_collect`, `_limited` | `test_the_deadline_holds…`, `test_the_common_deadline…` | |
| Délai par source borné par le budget | **confirmé**, et conservé (compatibilité) | `engine.py` | documenté (`EXPLOITATION.md`, « Délais ») | | |
| Équité de la vérification | **déjà conforme** | `resolve/schedule.py` | aucune | `test_scheduling.py` | |
| Variantes de titre | **déjà conforme** (quatre au plus, arrêt au refus) | `engine.py` `_with_fallbacks` | aucune | `test_language.py` | |
| RDT PR 1097 et 1100 | non fusionnées au 30/12/2026 (`main` 2.0.150) ; aucune dépendance | | aucune | `lab/recette_test.sh` | |

## AUD-01 à AUD-11 et REV-01 à REV-09

Le détail est dans [AUDIT-0.8.1.md](AUDIT-0.8.1.md). La 0.9.0 ne modifie ni la
remise RDT, ni le débrideur, ni le renderer, ni le contrat Stream ; leurs essais
(`test_review_081.py`, `test_audit_core.py`, `test_capabilities.py`,
`test_rdt_contract.py`, `test_render_policy.py`, `test_publication.py`) font
partie de la suite complète exécutée sur la candidate : **tenus** (doubles).

## Revue indépendante de la candidate

Lecture seule par un second agent, sur la candidate avant correction. Aucun P1.
Six défauts, tous introduits par la candidate, tous confirmés dans le code et
corrigés.

| # | Gravité | Défaut | Correction | Essai de non-régression |
|---|---|---|---|---|
| 1 | P2 | `Resolver.known()` comparait l'ancien repère : les verdicts connus d'une source en pause n'étaient plus servis | même repère qu'à l'écriture | `test_links_just_obtained_count_as_known`, `test_scheduling.py` |
| 2 | P2 | une source débordant l'échéance commune n'était jamais jugée : circuit jamais ouvert | bornée et jugée avant l'échéance, sans attendre qu'elle rende la main | `test_the_deadline_holds…` |
| 3 | P2 | `year` absent de la clé de pagination | ajouté | `test_each_year_has_its_own_page_cursors` |
| 4 | P3 | un identifiant contradictoire d'une source complémentaire ne l'écartait pas | refus avant fusion | `test_a_source_naming_another_work_is_ignored` |
| 5 | P3 | une résolution partagée usait le budget de consultations d'une autre vérification | partage limité à la même vérification pour les sources préqualifiées | essais de préqualification existants |
| 6 | P3 | une recherche jointe ne comptait ni succès ni échec de cache | comme avant | `test_a_joined_search_counts_like_a_cached_one` |

La suite complète a ensuite relevé un septième défaut, également introduit par la
candidate : le premier demandeur d'une recherche partagée pouvait marquer les
objets avant que les autres les aient copiés. Chacun reçoit désormais sa copie
(`test_joiners_of_a_diagnostic_get_their_own_objects`, essai existant).

La revue signalait aussi qu'une année Wikidata (première sortie, festivals
compris) pouvait différer de celle des releases : quand Wikidata connaît
plusieurs années, Cinemeta tranche désormais
(`test_several_release_years_are_settled_by_cinemeta`).

## Validation finale

Sur le code de `616faaa`, le 2026-12-30, avec des doubles et des données
synthétiques. Le correctif d'alias ci-dessous, postérieur, a été vérifié par les
essais des zones touchées (143), Ruff, Mypy, l'image et son smoke test ; la
suite complète n'a pas été relancée ici.

| Contrôle | Résultat |
|---|---|
| `uv lock --check`, `uv sync --frozen` | OK |
| Ruff (check et format), Mypy, `node --check`, ShellCheck | OK |
| Suite complète avec couverture | 1500 réussis, 1 ignoré, 91 % |
| Fichiers Compose (`config -q` ou exécution du banc) | OK |
| Image locale et smoke test | OK |
| Recettes Stream, simulée et FlareSolverr | OK |
| Mise à jour (`compose_test.sh 565bd31`) et retour arrière (`rollback_test.sh 565bd31`) | OK |
| En-têtes de lecture via AIOStreams, lecteurs | OK ; le HLS à chemins relatifs ou à en-tête reste illisible à travers les proxys d'AIOStreams (limite connue, [STREAM.md](STREAM.md)) |
| Banc Prowlarr, Sonarr, Radarr, RDT Client | OK |

Verdict : **prêt pour la recette**. Pas encore prêt pour la fusion : la PR 3
(0.8.1) attend d'abord.

Image publiée ensuite avec l'accord du mainteneur, depuis `8e66c25` :
`sha-8e66c25` (`sha256:9c857f1ec1d1e332048e1409d87feea402145aee43ee0fbf33285a4322da3c8a`), `publish.yml` run 52820877494 (tests, recettes, mise à
jour et retour arrière rejoués, image relue depuis le registre).

## Wikidata réel (2026-12-30)

Neuf identifiants publics (films, série, IMDb et TMDB, un inexistant), requête
du Bridge envoyée par `curl` avec `ddl-bridge/0.9.0` puis lue par
`wikidata.interpret` : la sortie du conteneur passe par un proxy que `SafeHttp`
n'utilise pas, le trajet HTTP du Bridge lui-même n'est donc essayé qu'avec un
double.

- Neuf réponses 200, forme conforme ; titres français corrects (*Les Évadés*,
  *Le Voyage de Chihiro*, *Le Retour du roi*) ; l'identifiant inexistant ne
  donne rien.
- Huit réponses en 0,1 à 2,4 s ; une première requête à 6,1 s, au-delà des 5 s
  accordées à une source (0,1 à 0,3 s ensuite). Dans ce cas la recherche
  continue avec les autres sources et la réponse partielle n'est gardée que
  5 min.
- Défaut relevé et corrigé : des alias ne différant que par les accents
  prenaient plusieurs des quatre places
  (`test_aliases_that_differ_only_by_accents_take_one_place`).

## Limites

- TMDB, Cinemeta, AllDebrid et RDT réels non joints par les essais ; Wikidata
  réel seulement comme ci-dessus.
- Un article omis ou une traduction absente des sources de titres n'est pas
  deviné.
- Un plugin qui avale l'annulation garde sa tâche jusqu'à ce qu'elle finisse ;
  la recherche, elle, n'attend pas.
