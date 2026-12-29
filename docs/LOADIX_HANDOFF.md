# Contrat à transmettre à l'agent Loadix

Le noyau est basé sur Bridge 0.3.0 (`c3677b40daaac0d85638b88d121571ce7f7243e7`)
et expose le SDK 1.1. Ne pas utiliser une image 0.3.0 choisie uniquement par
son numéro de version : vérifier le commit effectif et la capacité.

1. Imports, signatures et erreurs : voir [PROVIDERS.md](PROVIDERS.md), section
   SDK 1.1. Le plugin doit importer uniquement depuis `ddl_bridge.sdk`.
2. Exemple exécutable : `examples/providers/example_render/provider.py`.
   JSON direct valide → zéro rendu ; HTML public avec marqueur JS métier →
   `await self.context.renderer.render(response)`, où `response` vient d'un GET
   sans cookie (`self.http.clear_cookies()` avant). Le contexte peut avoir un
   renderer absent dans un ancien constructeur autonome. Une vérification
   humaine, un refus HTTP ou un résultat incomplet n'est jamais un résultat vide.
3. Vérification avant candidat :
   `raise InteractionRequired(InteractionSignal(stage="login", reason="human_verification", http_status=422))`
   depuis `search`; même signature avec `stage="links"` depuis `get_links`.
   Conserver le 422 et le stade. Un 422 avec un autre champ donne
   `ProviderOperationError(OperationSignal(stage="login", reason="validation_failed", http_status=422))`.
   La fixture présente une structure **représentative**, à confronter à la
   structure métier exacte sur les réponses déjà collectées.
4. Session : `self.http.session_for_origin(official_origin)` une fois par
   compte/origine. Ne jamais rendre un login ou une révélation authentifiée.
   Le plugin coordonne renouvellement et expiration avec un verrou et une
   génération, respecte Retry-After, vérifie toute reprise officiellement.
   Le bridge ne conserve aucun cookie de navigateur ni jeton de vérification.
5. YAML : `id: loadix`, `type: loadix`, `enabled: true`, `trusted: true` après
   relecture, `allow_render: true` seulement si des pages publiques l'exigent.
   Le bridge filtre lui-même le trafic du navigateur vers les domaines de
   l'instance : déclarer tous ceux dont la page a besoin. Domaines et clés de
   configuration dérivent du vrai manifeste et du modèle Pydantic de Loadix (pas
   de valeurs inventées).
6. Révision : le numéro du SDK est `1.1`, le Bridge est en 0.4.0 ; l'image
   0.3.0 déployée auparavant n'inclut pas cette interface. Voir le commit de
   livraison et la commande `render-check` dans [FLARESOLVERR.md](FLARESOLVERR.md). Aucun déploiement
   ni téléchargement réel n'est réalisé par cette évolution.

## Prompt complémentaire pour l'agent qui maintient Loadix

Tu maintiens uniquement le plugin Loadix. Le noyau DDL Bridge fournit le SDK 1.1 :
pars de la révision de livraison exacte indiquée par Benjamin, inspecte ses
imports publics et l'exemple `examples/providers/example_render`. Ne republie
pas le noyau, ne déploie rien et ne modifie aucun autre plugin. Préserve les
changements concurrents. Si le SDK actif est encore 1.0, signale la divergence ;
ne rajoute jamais un appel FlareSolverr direct pour compenser.

- Cartographie catalogue, détails, connexion officielle, récupération de lien,
  expiration/reprise. Catalogue public JSON : client HTTP central, zéro rendu.
  HTML public : uniquement si un marqueur métier prouve le besoin JS, `renderer`
  disponible et autorisé. Respecter les refus, le budget et la restriction : GET
  sans cookie, en 200 HTML, sans paramètre ressemblant à un secret. Le renderer ne prend pas en charge les sessions
  privées ni les challenges ; ne pas le solliciter pour un login ou une révélation.
- Partir de la réponse observée 422 `validation_failed` + `turnstileToken`,
  vérifier le schéma exact sans exposer de valeur sensible, puis utiliser
  `InteractionRequired` avec `stage="login"` ou `stage="links"` et
  `http_status=422`. Ne pas confondre 422 sur un autre champ, 403 simple,
  401 sans session, session expirée, 429/Retry-After ou JSON invalide.
  Ne jamais retourner `[]` à la place de l'erreur. Aucun jeton/cookie de
  vérification ne doit être généré, exporté, capturé ou rejoué.
- Implémenter une session officielle seulement si le service l'autorise :
  `session_for_origin`, une session par compte/origine, expiration explicite,
  renouvellement single-flight avec verrou/double contrôle + génération,
  invalidation sur changement d'identifiants ou configuration, pause Retry-After,
  zéro boucle de reconnexion. Reprise métier uniquement après action officielle,
  jamais par réutilisation d'un état navigateur. Si aucun chemin officiellement
  autorisé ne permet la révélation, conclure opération bloquée, sans contournement.
- Fournir les fixtures et tests contrôlés du vrai registre + moteur : JSON
  direct, HTML JS autorisé, renderer indisponible/refusé/hors délai, 422 connexion
  et révélation, autres statuts, session et concurrence, cache, aucun secret,
  miroir sain et aucun doublon de remise RDT simulée. Ne pas réaliser de
  téléchargement ni utiliser de vrais identifiants pendant les tests.
- Livrable : fichiers modifiés, diff, commit exact, version SDK, résultats des
  tests, configuration minimale `providers.yaml` réellement validée contre le
  modèle du plugin, et limites. Si une contrainte du contrat nécessite un autre
  changement du noyau, la remonter séparément avec une fixture reproductible
  et ne pas la contourner.
