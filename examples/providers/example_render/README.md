# Recette SDK 1.1 (synthétique, aucune connexion à Loadix)

Copier `example_render` dans `/config/providers/` et ajouter, sur une instance
Bridge de test, une page autorisée dont on maîtrise le contenu :

```yaml
providers:
  - id: js_recipe
    type: example_render
    enabled: true
    trusted: true
    domains: [catalog.example]
    allow_render: true
    config:
      catalog_url: https://catalog.example/catalog
```

`catalog.example` est un nom fictif à remplacer. La page JSON attendue est
`{"results":[{"ref":"r","title":"Film"}]}`. Si l'endpoint fournit HTML 200,
le plugin attend un marqueur `data-catalog-app="javascript"` et le renderer
central. Le DOM doit produire `<article data-ref="r" data-title="Film">`.
Un succès HTTP sans les éléments métier n'est pas une recherche complète.
`api_json()` fournit les diagnostics de connexion et révélation : la structure
422 employée est une fixture, à adapter après contrôle des réponses réelles.
Aucun lien ni téléchargement n'est produit par ce plugin.

Solver désactivé par défaut globalement (`SOLVER_ENABLED`). `allow_render: true`
autorise l'instance à demander SES domaines à turnsolver (voir
`docs/TURNSOLVER.md`). Ce plugin attend une page dont le JavaScript est exécuté ;
turnsolver ne l'exécute aujourd'hui que derrière une vérification : sinon le
bridge répond `rendu_indisponible`.

`js-test.html` est une fixture statique (sans média, compte ou secret) pour la
commande `render-check` : servir cette page sur une origine de test autorisée
par sa propre infrastructure. Le marqueur attendu `BRIDGE_JS_READY` est créé
par JavaScript, absent littéralement du HTML brut. Aucun serveur n'est déployé
par le plugin.
