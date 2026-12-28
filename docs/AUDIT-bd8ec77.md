# Audit de bd8ec77 : rapport avant/après

Deux anomalies restantes, corrigées sur `fix/audit-ca8ce07` (PR 1) le
2026-12-28, sans autre changement.

| Anomalie | Avant | Après | Preuve (`tests/test_audit_bd8ec77.py`) |
|---|---|---|---|
| Expiration d'un verdict en cache | expiration raccourcie par la source, URL inchangée : l'ancien verdict restait servi, même après redémarrage | l'expiration entre dans l'empreinte du cache, borne tout verdict et est revérifiée avant de rendre un résultat en cache | `test_shortened_expiry_after_restart`, `test_shortened_expiry_replaces_the_cached_one`, `test_expired_verdict_is_never_served_from_cache`, `test_link_expiry_bounds_a_provider_verdict` |
| Lien `/play` après renouvellement d'une URL | le nom écrit dans l'adresse, non signé, pouvait choisir un autre épisode d'un pack | le fichier (nom, partie, épisode) et l'épisode demandé sont signés ; une destination qui annonce un autre épisode est refusée | `test_renewal_keeps_the_signed_episode`, `test_renewal_never_falls_back_to_another_episode`, `test_same_address_another_episode_is_refused`, `test_destination_naming_another_episode_is_refused`, `test_renewal_with_another_file_name_is_refused` |

Le renouvellement légitime reste servi : nouvelle signature d'URL, autre hôte ou
chemin, même nom de fichier (`test_legitimate_renewal_keeps_playing`).

Les tests ont été écrits d'abord : 9 échouaient sur bd8ec77, 2 garde-fous
passaient (commit ac25579). Après correction (2a0f03f) : 360 tests passent,
couverture 88 %, `ruff` et `mypy` propres.

## Effets et limites

- Les liens `/play` émis avant la mise à jour répondent 404 : relancer la
  recherche dans le lecteur.
- Les résolutions en cache sont recalculées.
- Sans `filename`, un fichier est reconnu au nom porté par son URL ; si cette
  URL n'a pas d'extension, seuls la partie et l'épisode le désignent, et les
  miroirs d'un même film ne se distinguent pas.
- Une source qui renomme le fichier en renouvelant son URL fait refuser
  l'ancien lien : une nouvelle recherche est due.
