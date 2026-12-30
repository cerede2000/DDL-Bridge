# Revue corrective de la 0.8.0 (candidate 0.8.1)

Base auditée : `3448c6c` (0.8.0, SDK 1.2, PR 3). Référence :
[ARCHITECTURE.md](ARCHITECTURE.md). SDK `1.2` inchangé, aucune migration de base.

Trois niveaux de preuve, à ne pas confondre :

- **doubles** : faux AllDebrid, faux RDT Client, faux navigateur, faux sites ;
- **composants réels** : bridge, AIOStreams 2.39.3, MediaFlow, ffmpeg,
  FlareSolverr, Prowlarr et Arr des bancs, avec des données synthétiques ;
- **laboratoire utilisateur** : AllDebrid, RDT Client, lecteurs et plugins
  réels. **Rien n'y a été vérifié par cette revue.**

## REV-01 à REV-09

Sauf mention, les essais sont dans `tests/test_review_081.py` (doubles).

| Point | Constat | Fichier et méthode | Correction | Essai | Limite restante |
|---|---|---|---|---|---|
| REV-01 comptes | **Confirmé** : la déclaration masquait une différence observée ; un nom lu une fois autorisait sans limite de durée | `services.py` `_account_checked`, `handoff_refusal` ; `integrations/capabilities.py` `_account` ; `integrations/debrid_account.py` `identity` | cinq états ; différence prioritaire, écrite en base et recontrôlée avant l'envoi ; identités datées (15 min côté AllDebrid) ; relevé manqué, clé refusée : plus d'identité | `test_a_declaration_never_hides…`, `test_an_account_that_can_no_longer_be_read…`, `test_an_observed_difference_survives_a_restart` | le sens du `userName` de RDT est lu dans son code et sa documentation, **pas vérifié sur un vrai RDT** |
| REV-02 quotas | **Confirmé** : un appel en file partait après un 429 ; un succès ancien effaçait un refus ; `Retry-After` plafonné ; identité lue en parallèle | `debrid_account.py` `call`, `Pacer` ; `net/http.py` `pause` | porte unique par compte, état relu après l'attente ; numéros d'ordre ; délai annoncé gardé ; un seul relevé d'identité, attendu 5 s au plus | `test_a_queued_call_is_not_sent_after_a_429`, `test_an_old_success_does_not_clear…`, `test_a_long_retry_after…` | les quotas réels d'un compte partagé avec RDT ne sont pas observables |
| REV-03 contrat Stream | **Confirmé** en partie : valeurs d'en-têtes non contrôlées, réponses sans `private`, pas de réglage pour un lecteur sans `proxyHeaders`. Aucun relais média : **déjà conforme** | `resolve/stream_offer.py` `offer` ; `api/stremio.py` ; `profiles.py` | valeurs contrôlées ; `private` / `private, no-store` ; `playback_headers` | `test_an_allowed_header_name_does_not_allow_a_secret_value`, `test_a_stream_answer_is_private`, `test_an_answer_with_temporary_material_is_not_stored`, `test_an_opaque_token_in_a_referer_path…` | un jeton qui ressemble à un mot ordinaire reste indétectable ; le support de `proxyHeaders` dépend du lecteur |
| REV-04 fichier choisi = fichier remis | **Confirmé** : accès non relu après une résolution ; renouvellement acceptant un autre fichier | `api/stremio.py` `_play`, `_on_demand`, `_Play` ; `resolve/pipeline.py` `changed_file` | jeton et profil relus après les opérations asynchrones ; taille signée dans le lien ; lien sans nom non substitué | `test_a_token_revoked_during_the_resolution…`, `test_a_file_of_another_size…`, `test_an_unnamed_link_is_never_replaced…`, `test_the_announced_size…` | deux fichiers de même nom et de tailles à moins de 12 % ne se distinguent pas |
| REV-05 AllDebrid | **Confirmé** : erreur HTTP avec corps « success » acceptée ; types non vérifiés ; extension prise pour preuve | `integrations/alldebrid.py` ; `debrid_delivery.py` `sniffs_video`, `_text`, `_number` ; `resolve/media.py` | succès seulement en 200 ; codes et types stricts ; type annoncé ou premiers octets | `test_an_http_error_is_never_a_success`, `test_an_extension_alone…`, `test_an_incoherent_unlock_answer…` | comparé à la documentation officielle, pas au service réel |
| REV-06 renderer et SDK | SDK 1.0, 1.1, 1.2 : **déjà conforme** (suite de compatibilité). Vérification humaine : **confirmé** en partie (services non reconnus, aucune pause) | `resolve/renderer.py` | hôtes de vérification non chargés ; `InteractionRequired` ; pause de 10 min par source et hôte, sans compter contre le renderer | `test_a_page_that_asks_for_a_human…`, `test_other_verification_services_are_not_loaded`, `test_a_verification_seen_by_the_browser…`, `test_render_policy.py` | FlareSolverr ne sait pas recevoir « ne résous pas » : la seule garantie est de ne pas lui laisser charger le service connu |
| REV-07 AIOStreams et HLS | **Confirmé** avec les vrais composants | aucun code du Bridge | documentation ; correction à proposer à AIOStreams, **sur accord** | `lab/players/run.py` | voir le tableau plus bas |
| RDT | natif, compatible et repli explicite : **déjà conforme** ; 401, 403, 429, 500 ne sont pas « API absente » : **déjà conforme** | `integrations/capabilities.py` | délai `retryAtUtc` du mode natif respecté ; compte périmé après un relevé manqué | `test_capabilities.py`, `lab/recette_test.sh` | PR rdt-client 1097 et 1100 **non fusionnées** au 30/12/2026 |
| REV-08 robustesse | **Confirmé** : préparation différée poursuivie sans demandeur ; travaux non bornés ; liste d'hébergeurs périmée qui autorisait | `integrations/debrid_delivery.py` | abandon, 32 déblocages et 128 attentes au plus (`service_occupe`), 5 s entre deux relances, liste périmée après trois périodes | `test_an_unlock_nobody_waits_for…`, `test_unlocks_in_progress_are_bounded`, `test_an_old_hoster_list…`, `test_a_delayed_file_is_not_asked_again…` | aucune mesure de charge soutenue |
| REV-09 métadonnées | **Confirmé** : `.mkv` inventé, taille d'un pack publiée pour un épisode | `resolve/stream_offer.py` `hoster_name` ; `api/stremio.py` `_label` | inconnu reste inconnu ; taille publiée seulement pour un fichier unique | `test_a_hoster_link_without_a_name…`, `test_the_size_of_a_pack…`, `test_the_extension_follows_the_content…` | le type annoncé par la source est cru quand aucun octet n'est lu |

Identités durables de release et GUID Newznab : inchangés (empreinte figée par
`tests/test_providers.py`).

## Revue indépendante de la candidate

Lecture seule, par un second agent, sur `ca4e5a3`. Treize défauts, certains dans
les corrections ci-dessus ; tous corrigés (`011cf7b`), avec un essai chacun.

| # | Défaut | Correction | Essai |
|---|---|---|---|
| 1 | Compte lu pendant un relevé dont la liste d'hébergeurs échouait : perdu | il est gardé | `test_an_account_read_before_a_list_failure_is_kept` |
| 2 | Mode natif sans découverte des hébergeurs : compte jamais lu | lu aussi | `test_native_mode_without_hoster_discovery…` |
| 3 | Différence de compte oubliée au redémarrage | écrite en base | `test_an_observed_difference_survives_a_restart` |
| 4 | Différence apparue entre le choix et l'envoi | recontrôlée avant l'envoi | `test_the_account_is_checked_again_just_before…` |
| 5 | Lien sans nom remplacé par un autre ; taille annoncée non liée à la remise | taille signée, pas de substitution | `test_an_unnamed_link…`, `test_the_announced_size…` |
| 6 | Deux miroirs de tailles différentes : l'un refusé à tort | mémoire de taille par lien | `test_two_mirrors_of_different_sizes…` |
| 7 | Vérification humaine vue par le navigateur imputée au renderer | imputée à la source | `test_a_verification_seen_by_the_browser…` |
| 8 | Pause courte écrasant une longue ; demande en file émise après le refus | pause maximale, relue après la file | `test_a_shorter_pause…`, `test_a_queued_request_is_not_sent…` |
| 9 | Jeton opaque accepté dans le chemin d'un `Referer` | refusé | `test_an_opaque_token_in_a_referer_path…` |
| 10 | Lien mort replanifiant le relevé du compte ; autre adresse valide oubliée | ni l'un ni l'autre | `test_a_dead_link…`, `test_only_the_probed_address…` |
| 11 | Préparation différée redemandée sans attendre | 5 s au moins | `test_a_delayed_file_is_not_asked_again…` |
| 12 | Jeton révoqué pendant la recherche qui obtenait la réponse | relu avant de répondre | `test_a_token_revoked_during_the_search…` |
| 13 | Identité du compte attendue sans limite | 5 s | `test_the_identity_is_not_waited_for_forever` |

## Contre-revue des corrections

Seconde lecture seule, sur `011cf7b`. Aucun défaut critique, ni fuite de
secret, ni SSRF, ni double remise. Huit défauts, corrigés ensuite.

| # | Défaut | Correction | Essai |
|---|---|---|---|
| 1 | Comparaison avec le nom d'un autre débrideur, écrite en base ; différence impossible à lever sans découverte | AllDebrid seulement ; abandonnée si la découverte est coupée | `test_another_debrid_account_name…`, `test_without_discovery…` |
| 2 | Titre à tirets d'un `Referer` pris pour un jeton | mots jugés un par un | `test_a_hyphenated_title…` |
| 3 | Adresse neuve effacée par la sonde d'une ancienne (correction présente, pas branchée) | branchée aux deux endroits | `test_a_revoked_address_forgets_only_itself` |
| 4 | Liste HLS sans nom toujours refusée après renouvellement | acceptée si elle est seule | `test_a_renewed_playlist…` |
| 5 | Confirmation humaine perdue dans les 10 minutes de pause | la confirmation lève la pause | `test_a_confirmed_verification…` |
| 6 | Écart de 5 s compté depuis la question, pas la réponse | depuis la réponse | `test_a_delayed_file_waits_from_the_answer…` |
| 7 | Identité expirant pendant une vérification : fausse alerte | relue 5 min avant l'échéance | `test_an_identity_is_read_again…` |
| 8 | Compatibilité des anciens liens annoncée trop large | documentée | — |

## Lecteurs : composants réels (`lab/players/run.py`)

Lecture et saut par ffmpeg, médias synthétiques. ✓ : lu et saut réussi.

| Source | Bridge seul | AIOStreams | AIOStreams, proxy intégré | AIOStreams, MediaFlow |
|---|---|---|---|---|
| HTTP direct, HTTP à en-tête | ✓ | ✓ | ✓ | ✓ |
| HLS à segments absolus | ✓ | ✓ | ✓ | ✓ |
| HLS à segments relatifs | ✓ | ✓ | **échec** | **échec** |
| HLS à en-tête | ✓ | ✓ | **échec** | **échec** |
| Adresse temporaire `/play`, redirection, HEAD | ✓ | ✓ | ✓ | ✓ |

Composant responsable de l'échec : AIOStreams, qui fait passer toutes les
adresses par sa route `/proxy/stream`, sans réécriture des listes ; la route HLS
de MediaFlow appelée directement les lit. Texte d'un signalement à proposer en
amont : [STREAM.md](STREAM.md). Le bridge n'a lu que des sondes de 1 Kio.

Non essayé : un lecteur réel (Stremio, téléviseur), le 4K, un débit réel.

## AUD-01 à AUD-11

Défauts d'origine : [AUDIT-a15601d.md](AUDIT-a15601d.md).

| Point | Touché par la 0.8.1 | Essais | État |
|---|---|---|---|
| AUD-01 découverte RDT | oui : lecture et âge du compte | `test_capabilities.py`, `lab/recette_test.sh` | tenu (double) |
| AUD-02 réponses de RDT | envoi recontrôlé ; lecture des réponses inchangée | `test_rdt_contract.py` | tenu |
| AUD-03 politique du renderer | oui : hôtes de vérification, pause | `test_render_policy.py` | tenu |
| AUD-04 publication | non | `test_publication.py` | tenu ; faux registre |
| AUD-05 à AUD-07 SDK, sessions, identité | non | `test_audit_core.py` | tenu |
| AUD-08, AUD-09 reconnexions, mémoire de remise | non | `test_rdt_contract.py` | tenu |
| AUD-10 recette en CI | non | `ci.yml`, `publish.yml` | tenu |
| AUD-11 option retirée | non | `test_audit_core.py` | tenu |

## Contrats modifiés dans les essais existants

Deux attentes `Cache-Control` passent à `private, …`
(`test_provider_isolation.py`, `test_scheduling.py`) : la réponse ne vaut que
pour un jeton et un profil. Le faux AllDebrid rend des identifiants de
préparation entiers, comme la documentation officielle. Aucun essai supprimé ni
ignoré.

## Résultats

30/12/2026, image locale construite sur `b2b5028`. Les commits suivants ne
changent que la documentation.

Image publiée ensuite, avec l'accord du mainteneur : `sha-565bd31`
(`sha256:d47ed4985dd0be07ec9958da560fdbb82f2f6f11a0ac37815fce56d41a5fb2e6`), construite et
essayée par `publish.yml` (tests, FlareSolverr, recette, Stream, mise à jour,
retour arrière depuis `a62db2c`), puis relue sans authentification. Ni `test`
ni `latest` déplacés.

| Contrôle | Nature | Résultat |
|---|---|---|
| Suite `pytest` avec couverture | doubles | 1399 réussis, 1 ignoré, 91 % |
| Dont : compatibilité SDK 1.0/1.1/1.2, absence de transport de média | doubles | compris dans la suite |
| Ruff, format, Mypy, `node --check`, ShellCheck, `uv lock --check` | statique | sans erreur |
| `docker compose config` sur chaque fichier Compose | statique | valides |
| Construction de l'image et essai de démarrage (`scripts/image.sh`) | composants réels | réussi |
| `lab/stream_test.sh` | image réelle, faux AllDebrid | OK |
| `lab/recette_test.sh` (recette complète) | vrai FlareSolverr, faux sites et faux RDT | OK |
| `lab/flaresolverr_test.sh` | vrai FlareSolverr, sans Internet | OK |
| `lab/compose_test.sh 3448c6c` (mise à jour) | Docker réel, depuis la 0.8.0 | OK |
| `lab/rollback_test.sh 3448c6c` (retour arrière) | Docker réel | OK |
| `lab/setup.py headers` | AIOStreams 2.39.3 réel | en-tête transmis dans les trois cas |
| `lab/players/run.py` | AIOStreams, MediaFlow, ffmpeg réels | tableau ci-dessus : quatre échecs, attendus |

Non rejoué : `lab/run_lab.sh` (Prowlarr, Sonarr, Radarr et RDT Client réels) ;
la sortie Newznab et la pagination n'ont pas changé et sont couvertes par la
suite.

## Limites qui restent

- Aucun essai sur les services de l'utilisateur.
- La comparaison du compte repose sur le `userName` annoncé par RDT.
- FlareSolverr garde sa propre logique : seule la liste des services connus
  empêche qu'il en charge un.
- Le proxy d'AIOStreams 2.39.3 casse le HLS à segments relatifs.
- Aucune mesure de charge ni de 4K.
