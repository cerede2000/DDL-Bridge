# Console d'administration

`http://<hôte>:<port>/admin/` (avec le préfixe de `PUBLIC_URL` derrière un proxy).
La clé est `ADMIN_API_KEY`, ou celle générée au premier démarrage :

```bash
docker compose exec ddl-bridge ddl-bridge keys      # « Clé de diagnostic »
```

`ADMIN_UI_ENABLED=false` retire toutes les routes `/admin`.
`ADMIN_SESSION_TTL` : durée d'une session (8 h). Un redémarrage déconnecte.

## Pages

| Page | Contenu et actions |
|---|---|
| Tableau de bord | version et commit, ancienneté, SQLite, fournisseurs, recherches, latences, cache, erreurs, intégrations, remises, rechargement |
| Fournisseurs | santé, coupe-circuit, HTTP demandé et négocié, compteurs, configuration (valeurs sensibles masquées) ; test explicite, réinitialisation du circuit |
| Recherche | même moteur que Newznab et Stremio : critères, bilan par source, classement expliqué, résultats écartés et pourquoi ; vérification facultative des liens |
| Cache | liste filtrable, statistiques, suppression d'une entrée, invalidation par fournisseur ou média, purge des expirées |
| Profils | profils effectifs, comparaison, vérification, enregistrement ou export |
| RDT Client | état, test de connexion, historique des remises, relecture de l'avancement d'une tâche |
| Maintenance | base, réglages effectifs, journal d'administration, export de diagnostic |

La console observe RDT : elle ne crée, n'alimente et ne relance aucune tâche.
Une purge ne touche que le cache des recherches, jamais les releases, les NZB
émis ni les remises.

## Diagnostic sans publication

La recherche de diagnostic et le test d'un fournisseur interrogent la source
avec le même moteur, mais n'écrivent rien de ce que les sorties lisent :

- ni index des releases, donc rien dans le flux des nouveautés, aucun GUID
  modifié et aucune édition retirée, même si la source a changé de fichier ;
- ni NZB, ni remise, ni appel d'écriture vers RDT, ni webhook ;
- ni cache persistant, ni verdict de lien, ni taille de référence.

Elle peut **lire** le cache d'une recherche déjà faite par Sonarr, Radarr ou
Stremio. Ses propres réponses restent en mémoire (100 au plus, mêmes durées) et
disparaissent au redémarrage. Une recherche opérationnelle qui suit interroge la
source et publie normalement. Ses appels sont comptés à part.

Elle appelle réellement la source : un refus d'accès ou une limite de débit
constatés suspendent la source comme pour toute recherche.

## Modifier les profils depuis la console

Le montage `/config` est en lecture seule par défaut : la console permet alors
de préparer, vérifier et exporter le fichier. Pour enregistrer directement :

1. retirer `:ro` du montage `/config` dans `compose.yml` ;
2. donner le dossier à l'utilisateur du conteneur :
   `sudo chown -R 10001 <dossier de configuration>` ;
3. `docker compose up -d ddl-bridge`.

Le conteneur peut alors aussi écrire les autres fichiers de ce dossier (dont
`providers.yaml` et les plugins) : ne le faire que si l'édition en ligne est
vraiment utile. L'ancien fichier est sauvegardé dans `/data/backups` (20
versions), le remplacement est atomique, les commentaires sont conservés. La
console refuse les alias YAML et les fichiers de plus de 128 Kio.

## Sécurité

- Session par cookie `HttpOnly`, `SameSite=Strict` ; jeton CSRF sur les
  écritures. Les scripts utilisent l'en-tête `X-Api-Key`. Pas de clé dans l'URL.
- Huit essais de clé ratés par minute et par adresse (commun avec
  `/diagnostics`). Derrière un reverse proxy, indiquer son adresse dans
  `FORWARDED_ALLOW_IPS` (jamais `*`) pour que les adresses des clients soient
  distinguées ; sinon des essais ratés peuvent vous bloquer une minute.
- En HTTP simple, la clé et le cookie circulent en clair sur le réseau :
  réserver l'accès à un réseau de confiance ou passer par HTTPS.
- Si le bridge est publié sur Internet pour Stremio, **n'exposez pas `/admin`
  ni `/diagnostics`** : bloquez ces chemins au proxy.
