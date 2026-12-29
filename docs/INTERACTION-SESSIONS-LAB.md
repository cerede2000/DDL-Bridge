# Validation humaine, reprise de session et sélection d'éditions

> Depuis la 0.5.0, le navigateur embarqué décrit dans ce document est retiré.

Branche isolée `feature/interaction-delivery`, base `c31dc19` (0.2.2).
Ce lot complète [INTERACTION-DELIVERY-LAB.md](INTERACTION-DELIVERY-LAB.md).
Il ne remplace pas les correctifs de la branche Claude : fusion/rebase et
nouvelle recette obligatoires. Aucun déploiement, push ni image publiée.

## Configuration minimale (après fusion)

Dans le bloc **existant** de chaque fournisseur, ajouter uniquement
`interaction_url` si l'exploitant connaît une page officielle statique de
connexion/validation, par exemple pour un fournisseur de test :

```yaml
providers:
  - id: demo
    type: json_catalog
    enabled: true
    domains: [example.test]
    interaction_url: https://example.test/account
    config:
      path: /config/catalogue.json
```

Ne pas remplacer les blocs de production par cet exemple. L'URL doit être
HTTPS, sans identifiants, paramètres ni fragment, et correspondre à un domaine
autorisé public. Aucune exception réseau privée. Ce réglage ne choisit pas
automatiquement une page de challenge et ne transmet aucun état navigateur.
Sans URL, le tableau de bord peut afficher une attente mais ne peut pas ouvrir
la page. Le réglage est facultatif, rechargé avec le fournisseur.

Dans `profiles.yaml`, compléter le profil existant (arr, ou default si arr
absent) et les éventuelles variantes arr-movie/arr-series :

```yaml
profiles:
  arr:
    equivalent_editions: true
```

Ne pas effacer les autres critères. Par défaut false. Uniquement les recherches
Newznab interactives, pas le flux RSS ni Stremio. Une édition distincte n'est
sélectionnée qu'avant publication selon le classement et la disponibilité.
Ce n'est pas un remplacement de l'édition que le client a déjà acceptée.
Les IDs IMDb/TMDb doivent être attestés par les deux fournisseurs, et non
déduits de la requête ; les conflits, métadonnées inconnues nécessaires,
saison/épisodes, dimensions techniques et variation excessive de taille
écartent le rapprochement. Les anciennes lignes d'index sans provenance sont
conservatrices jusqu'à une nouvelle collecte.

## Utilisation

Dans `/admin/` (authentification existante), section **Validations** :
1. Une attente peut apparaître pendant la recherche Newznab, la qualification
   avant NZB ou après grab pendant la remise. Aucun faux résultat ni tâche RDT
   n'est créé pour une attente avant NZB.
2. « Préparer la page officielle », puis « Ouvrir la page officielle » prépare une action corrélée et ouvre un onglet
   externe du navigateur de l'utilisateur. Il ne s'agit pas d'un moteur
   navigateur embarqué dans le conteneur ni d'une iframe.
3. Réaliser manuellement la vérification sur le service officiel.
4. « Vérifier et reprendre » déclenche un contrôle métier par le fournisseur.
   Fermer l'onglet n'est pas un succès. Si le fournisseur ne constate pas le
   rétablissement, l'attente revient à waiting, sans succès fictif.
5. Pour une attente avant NZB, relancer la recherche après confirmation. Le
   contrôle de cette étape ne publie ni NZB ni lien. Après grab, la reprise
   vise exclusivement la tâche RDT déjà créée et le même postUrl.
6. Passer/annuler ou laisser expirer. Un changement de génération, profil,
   instance, secrets ou échéance invalide les événements tardifs.

Si un processus s’arrête pendant un contrôle déjà consommé, celui-ci reste
non rejouable jusqu’à annulation ou expiration ; une nouvelle recherche peut
ensuite créer une nouvelle demande. Aucun replay automatique.

Une seule action active par empreinte de compte/instance du plugin. Cette
garantie concerne la demande gérée par le Bridge, pas les onglets externes
que l'utilisateur peut ouvrir librement. Deux instances distinctes n'ont pas
de cookies partagés dans le Bridge ; l'ouverture dans le navigateur habituel
ne fournit pas à elle seule une isolation garantie des profils navigateur.

## Contrat SDK

Le SDK conserve la compatibilité avec les anciens plugins. Un fournisseur
peut signaler un état typé `InteractionRequired(InteractionSignal(...))` :
stage search/login/links/resolve ; motif human_verification/session_expired/
authentication_required ; statut et expiration facultatifs. Ne pas traiter
un 403 générique ou un simple script de page comme preuve d'un challenge.

Deux hooks facultatifs :
- `resume_search(query, request: InteractionResume)`
- `resume_interaction(release, request: InteractionResume)`

Le second doit retourner les candidats déjà confirmés pour cette édition,
si le parcours métier autorisé les rend disponibles, sans répéter la
révélation. Le noyau connaît l'identifiant de la demande et son signal, pas
des cookies, mots de passe, jetons de CAPTCHA ni des URL de challenge.
Un ancien plugin hérite du comportement normal search/get_links ; ce repli
ne constitue pas une reprise spécifique à la session du navigateur.
Les appels après grab sont qualifiés dans un espace isolé ; une réponse
tardive est écartée. La confirmation avant grab vérifie le rétablissement
sans conserver un résultat à usage unique pour une publication ultérieure :
un plugin qui délivre un lien de ce type avant grab nécessitera une extension
spécifique et une recette.

Pour FS24, ZTNews, Wawacity et Loadix, les révisions effectivement installées
et leur mécanisme officiel de reprise n'ont pas été fournis à ce lot.
Ne pas conclure que la validation dans l'onglet réauthentifie le client SDK.
Fournir les fichiers source et manifestes de ces versions (sans secrets,
cookies, providers.yaml, journaux contenant des tokens ni base de données)
pour implémenter et vérifier chaque hook sur son contrat réel.

## Recette et intégration

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -q
```

Focus : `tests/test_interaction_sessions.py`, `tests/test_delivery_generation.py`,
`tests/test_pagination_stable.py`. Données synthétiques, pas de requêtes aux
catalogues externes ni téléchargements de contenu. Voir bilan de livraison.

Avant toute fusion, vérifier les migrations 0008 à 0010 contre la branche
Claude. Sauvegarder la configuration et la base à l'arrêt du bridge selon la
procédure existante ; utiliser une copie isolée pour valider la migration.
Construire seulement après fusion et exécution des tests, tag de test précis.
Privilégier un nouveau service sur une copie de données, pas de remise RDT
activée pendant l'installation. Après validation, recréer uniquement ddl-bridge.
Retour arrière : restaurer ensemble ancienne image, fichiers de configuration
et base sauvegardée ; ne pas remonter une ancienne version sur une base
migrée sans validation. Ne jamais réémettre aveuglément une remise incertaine.

## État de livraison

- Console de validation, orchestration, hooks génériques et sélection
  prépublication : présents dans le code.
- Navigateur embarqué et reprise de compte réelle des plugins installés :
  non validés/non livrés en tant que tels. Aucun solveur.
- Docker, migration de la base réelle, connexion réelle aux fournisseurs et
  RDT réel : à confirmer en lab après fusion, sans toucher à la production.

### Contrôles locaux exécutés le 29 décembre 2026

- 160 tests : interaction_sessions, delivery_generation, providers,
  profiles_advanced, pagination_stable, hot_reload et admin.
- 131 tests : search_sequence, outputs, resolve, cache_isolation, rdt,
  provider_isolation et config_security.
- Après le dernier ajustement de clôture des attentes : 43 tests
  interaction_sessions et pagination_stable, tous réussis (ce sont des
  tests déjà compris dans le premier groupe).
- Ruff check, Ruff format --check, mypy (69 fichiers) et node --check
  de app.js : réussis sur la révision finale.
- Pas de suite exhaustive sur cette révision finale, ni de Docker disponible
  dans cet environnement. Les contrôles RDT sont des doubles locaux.

## Mise à jour — navigateur embarqué

L'overlay optionnel et son interface intégrée sont maintenant implémentés.
Le document du navigateur embarqué (retiré en 0.5.0) décrivait le périmètre,
les deux images et les contrôles. Les descriptions précédentes de
l'ouverture externe restent valables pour le mode de compatibilité.
Le test Chromium réel et l'intégration spécifique des plugins restent
à confirmer.
