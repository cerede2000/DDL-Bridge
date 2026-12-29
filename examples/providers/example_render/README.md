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

Rendu désactivé par défaut globalement. `allow_render: true` ne dispense pas de
la politique réseau : tout le trafic du navigateur passe par le filtre du
bridge, limité aux domaines de cette instance (voir `docs/FLARESOLVERR.md`).
Jamais de vérification humaine automatisée.

`js-test.html` est une fixture statique (sans média, compte ou secret) pour la
commande `render-check` : servir cette page sur une origine de test autorisée
par sa propre infrastructure. Le marqueur attendu `BRIDGE_JS_READY` est créé
par JavaScript, absent littéralement du HTML brut. Aucun serveur n'est déployé
par le plugin.
